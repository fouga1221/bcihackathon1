"""
send_dummy_targets.py
Overlay の WS サーバに対して、登録・ターゲット提示・クリアを行う送信ツール。
設計仕様の公開APIのみを使用（新規フィールドは追加しない）。

主な機能:
- register_app を送信
- set_targets を送信（矩形/角丸/円/多角形のサンプル）
- optional: frequencies（指定があれば 6種以内に限定）
- clear_targets を送信

実行例:
    # 3つの矩形ボタン（OK/Skip/Back）を送信
    python -m tools.send_dummy_targets --demo basic3

    # クリアのみ送信
    python -m tools.send_dummy_targets --clear
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
from typing import Any, Dict, List, Optional

import websockets
from websockets.exceptions import ConnectionClosed


# FREQS_FIXED: List[float] = [10.0, 12.0, 15.0, 20.0, 7.5, 6.0]
FREQS_FIXED: List[float] = [3.0, 5.0, 7.0, 11.0, 13.0, 17.0]


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Send demo targets to SSVEP Overlay WS server")
    p.add_argument("--url", default="ws://127.0.0.1:9414/v1", help="Overlay WS URL")
    p.add_argument("--app", default="DemoApp", help="register_app.app_name")
    p.add_argument("--pid", type=int, default=os.getpid(), help="register_app.pid")
    p.add_argument("--monitor", type=int, default=0, help="window.monitor")
    p.add_argument("--scale", type=float, default=1.0, help="window.scale")
    p.add_argument("--bounds", nargs=4, type=int, metavar=("X", "Y", "W", "H"),
                   default=[0, 0, 1920, 1080], help="window.bounds x y w h")
    p.add_argument("--demo", choices=["basic3", "rounded3", "circle3", "mix4"], default="basic3",
                   help="predefined target set")
    p.add_argument("--freqs", nargs="*", type=float, default=None,
                   help="frequencies to use (subset of {10,12,15,20,7.5,6})")
    p.add_argument("--clear", action="store_true", help="send clear_targets and exit")
    p.add_argument("--mode", choices=["live", "sim"], default=None, help="optional set_mode after register")
    p.add_argument("--hold", type=float, default=10.0, help="seconds to keep connection open")
    return p.parse_args()


def _build_targets(kind: str) -> List[Dict[str, Any]]:
    if kind == "basic3":
        return [
            {"id": "btn_ok", "shape": "rect", "rect": {"x": 860, "y": 900, "w": 200, "h": 64}},
            {"id": "btn_skip", "shape": "rect", "rect": {"x": 1080, "y": 900, "w": 200, "h": 64}},
            {"id": "btn_back", "shape": "rect", "rect": {"x": 640, "y": 900, "w": 200, "h": 64}},
        ]
    if kind == "rounded3":
        return [
            {"id": "btn_ok", "shape": "rounded", "rect": {"x": 860, "y": 900, "w": 200, "h": 64}, "radius": 12},
            {"id": "btn_skip", "shape": "rounded", "rect": {"x": 1080, "y": 900, "w": 200, "h": 64}, "radius": 12},
            {"id": "btn_back", "shape": "rounded", "rect": {"x": 640, "y": 900, "w": 200, "h": 64}, "radius": 12},
        ]
    if kind == "circle3":
        return [
            {"id": "btn_play", "shape": "circle", "circle": {"cx": 900, "cy": 920, "r": 36}},
            {"id": "btn_pause", "shape": "circle", "circle": {"cx": 1000, "cy": 920, "r": 36}},
            {"id": "btn_stop", "shape": "circle", "circle": {"cx": 1100, "cy": 920, "r": 36}},
        ]
    # mix4
    return [
        {"id": "btn_poly", "shape": "polygon",
         "polygon": [{"x": 120, "y": 120}, {"x": 220, "y": 140}, {"x": 210, "y": 220}]},
        {"id": "btn_ok", "shape": "rect", "rect": {"x": 860, "y": 900, "w": 200, "h": 64}},
        {"id": "btn_call", "shape": "circle", "circle": {"cx": 1600, "cy": 960, "r": 40}},
        {"id": "btn_skip", "shape": "rounded", "rect": {"x": 1080, "y": 900, "w": 200, "h": 64}, "radius": 12},
    ]


def _sanitize_freqs(freqs: Optional[List[float]], nmax: int) -> Optional[List[float]]:
    if not freqs:
        return None
    allowed = set(round(f, 3) for f in FREQS_FIXED)
    out: List[float] = []
    for f in freqs:
        fr = round(float(f), 3)
        if fr in allowed:
            out.append(fr)
    if not out:
        return None
    return out[:nmax]


async def _send(ws_url: str, payloads: List[Dict[str, Any]], hold_sec: float) -> None:
    try:
        async with websockets.connect(ws_url, ping_interval=None) as ws:
            for obj in payloads:
                await ws.send(json.dumps(obj))

            t_end = time.monotonic() + max(0.0, float(hold_sec))
            while time.monotonic() < t_end:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    try:
                        data = json.loads(msg)
                    except Exception:
                        continue
                    typ = data.get("type")
                    if typ in ("heartbeat", "decision", "cancel"):
                        print(f"<- {typ}: {data}")
                except asyncio.TimeoutError:
                    continue
    except ConnectionClosed as e:
        # ここに来る典型が: received 1011 (internal error)
        print(f"[WARN] WS closed by server: code={e.code} reason={e.reason}")
        print("       Overlay 側のログ（コンソール）に例外が出ていないか確認してください。")


def main() -> None:
    args = _parse_args()

    bounds = {"x": int(args.bounds[0]), "y": int(args.bounds[1]),
              "w": int(args.bounds[2]), "h": int(args.bounds[3])}
    targets = _build_targets(args.demo)
    freqs = _sanitize_freqs(args.freqs, nmax=6)

    payloads: List[Dict[str, Any]] = [
        {"type": "register_app", "app_name": str(args.app), "pid": int(args.pid)}
    ]

    if args.mode:
        payloads.append({"type": "set_mode", "mode": str(args.mode)})

    if args.clear:
        payloads.append({"type": "clear_targets"})
    else:
        msg: Dict[str, Any] = {
            "type": "set_targets",
            "window": {"monitor": int(args.monitor), "scale": float(args.scale), "bounds": bounds},
            "targets": targets,
        }
        if freqs:
            msg["frequencies"] = freqs
        payloads.append(msg)

    asyncio.run(_send(args.url, payloads, float(args.hold)))


if __name__ == "__main__":
    main()
