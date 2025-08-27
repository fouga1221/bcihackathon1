# overlay/ws_server.py
"""
ws_server.py
Overlay の WebSocket サーバ。
- 公開APIのみ受け付ける: register_app / set_targets / clear_targets / set_mode
- Overlay→外部アプリ送信: decision / cancel / heartbeat
- Overlay→DecisionSvc 送信: active_frequencies
- DecisionSvc→Overlay 受信: winner / cancel

拡張（Winnerプレビュー機能）:
- decision 受信後のフローを変更：
  1) Overlay のフリックを止め、winner のみ静的表示（preview）を開始
  2) クリック予定位置へカーソルを移動（許可領域が外れていれば一時的に拡張）
  3) PREVIEW_HOLD_SEC だけ静止表示
  4) クリック注入 → プレビュー終了 → ターゲットをクリア（active_frequencies=[] 通知）
  ※ WebSocket スキーマは変更しない。preview 制御は OverlayWindow の public シグナル経由でUIスレッドへ委譲。

websockets のバージョン差に対応するため、接続ハンドラは (ws) のみ受け取り、
リクエストパスは `ws.path` または `ws.request.path` から取得して照合する。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Callable, Tuple, List

import websockets
from websockets.server import WebSocketServerProtocol

from proto.validation import (
    validate_set_targets,
    validate_clear_targets,
    validate_set_mode,
)
from proto.messages import SetTargets
from overlay.overlay_window import OverlayWindow

# クリック注入（OSごとの実装を安全に選択。失敗時は No-Op ラッパへフォールバック）
from click.injector_base import (
    create_platform_injector,
    ClickBounds,
    ClickInjector,
)

# ====== Winner プレビュー挙動の調整用定数 ======
# プレビュー表示してからクリックまでの待機秒数
PREVIEW_HOLD_SEC: float = 0.8
# 許可領域を中心点ベースで拡張する際の安全マージン(px, 物理)
PREVIEW_BOUNDS_MARGIN: int = 24


def _union_targets_rect(targets: List[dict]) -> Optional[Tuple[int, int, int, int]]:
    """
    targets から外接矩形 (x,y,w,h) を計算（rect/rounded/circle/polygon 対応）。
    物理ピクセル前提。空や不正形状はスキップ。
    """
    min_x, min_y, max_x, max_y = 10**9, 10**9, -10**9, -10**9
    found = False

    for t in targets or []:
        shape = str(t.get("shape", "")).lower()

        if shape in ("rect", "rounded"):
            r = t.get("rect") or {}
            x = int(round(float(r.get("x", 0))))
            y = int(round(float(r.get("y", 0))))
            w = int(round(float(r.get("w", 0))))
            h = int(round(float(r.get("h", 0))))
            if w <= 0 or h <= 0:
                continue
            x2, y2 = x + w, y + h

        elif shape == "circle":
            c = t.get("circle") or {}
            cx = int(round(float(c.get("cx", 0))))
            cy = int(round(float(c.get("cy", 0))))
            r  = int(round(float(c.get("r", 0))))
            if r <= 0:
                continue
            x, y, x2, y2 = cx - r, cy - r, cx + r, cy + r

        elif shape == "polygon":
            pts = t.get("polygon") or []
            if not pts:
                continue
            xs = [int(round(float(p.get("x", 0)))) for p in pts]
            ys = [int(round(float(p.get("y", 0)))) for p in pts]
            x, y, x2, y2 = min(xs), min(ys), max(xs), max(ys)

        else:
            continue

        found = True
        if x < min_x: min_x = x
        if y < min_y: min_y = y
        if x2 > max_x: max_x = x2
        if y2 > max_y: max_y = y2

    if not found:
        return None
    return min_x, min_y, max_x - min_x, max_y - min_y


@dataclass
class ClientInfo:
    ws: WebSocketServerProtocol
    app_name: str = "unknown"
    pid: int = 0
    last_pong: float = 0.0


class OverlayWSServer:
    def __init__(
        self,
        overlay: OverlayWindow,
        host: str = "127.0.0.1",
        port: int = 9414,
        path: str = "/v1",
        on_active_freqs: Optional[Callable[[list[float]], "asyncio.Future[Any]"] | Callable[[list[float]], Any]] = None,
    ) -> None:
        self._overlay = overlay
        self._host = host
        self._port = int(port)
        self._path = path
        self._srv: Optional[websockets.server.Serve] = None
        self._server_task: Optional[asyncio.Task] = None
        self._clients: Dict[WebSocketServerProtocol, ClientInfo] = {}
        self._hb_task: Optional[asyncio.Task] = None
        self._on_active_freqs = on_active_freqs
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # クリック注入（OS毎の実装をラップした安全版）
        self._injector: ClickInjector = create_platform_injector()
        self._inject_bounds: Optional[ClickBounds] = None

        # Qt側のシグナルを受け取って asyncio 側に橋渡し
        self._overlay.decisionRaised.connect(self._on_decision_signal)
        self._overlay.activeFrequenciesChanged.connect(self._on_active_freqs_signal)

    async def start(self) -> None:
        self._srv = await websockets.serve(self._handler, self._host, self._port, ping_interval=None)
        self._server_task = asyncio.create_task(self._srv.wait_closed())  # type: ignore[arg-type]
        self._hb_task = asyncio.create_task(self._heartbeat_loop())
        self._loop = asyncio.get_running_loop()
        print(f"[WS] listening on ws://{self._host}:{self._port}{self._path}")

    async def stop(self) -> None:
        if self._hb_task:
            self._hb_task.cancel()
            with contextlib.suppress(Exception):
                await self._hb_task
            self._hb_task = None
        if self._srv:
            self._srv.close()  # type: ignore[union-attr]
            with contextlib.suppress(Exception):
                await self._srv.wait_closed()  # type: ignore[union-attr]
            self._srv = None
        if self._server_task:
            with contextlib.suppress(Exception):
                await self._server_task
            self._server_task = None

    async def _handler(self, ws: WebSocketServerProtocol) -> None:
        """
        websockets>=12 では (ws) 引数のみ。パスは ws.path または ws.request.path に入る。
        """
        # --- 互換的にパスを取得 ---
        try:
            req_path = getattr(ws, "path", None)
            if not req_path:
                req = getattr(ws, "request", None)
                req_path = getattr(req, "path", "/") if req is not None else "/"
        except Exception:
            req_path = "/"
        # -------------------------

        if self._path and req_path != self._path:
            print(f"[WS] reject path: {req_path} (expect {self._path})")
            await ws.close(code=1008, reason="invalid path")
            return

        ci = ClientInfo(ws=ws, last_pong=time.monotonic())
        self._clients[ws] = ci
        print(f"[WS] connected: {ws.remote_address} {req_path}")
        try:
            async for raw in ws:
                try:
                    await self._on_message(ci, raw)
                except Exception as e:
                    print(f"[WS] message error: {e!r}")
                    continue
        except websockets.ConnectionClosed:
            pass
        finally:
            self._clients.pop(ws, None)
            print(f"[WS] disconnected: {ws.remote_address}")

    async def _on_message(self, ci: ClientInfo, raw: str) -> None:
        try:
            obj = json.loads(raw)
        except Exception:
            print("[WS] invalid json ignored")
            return

        typ = obj.get("type")

        if typ == "register_app":
            ci.app_name = str(obj.get("app_name", "unknown"))
            ci.pid = int(obj.get("pid", 0) or 0)
            print(f"[WS] register_app: {ci.app_name} (pid={ci.pid})")
            return

        if typ == "set_targets":
            msg, errs = validate_set_targets(obj)
            if errs or not msg:
                print(f"[WS] set_targets validation error: {errs}")
                return

            # Overlay へ（UIスレッドでの更新）。msg は dataclass の場合があるので dict 化して渡す。
            payload = json.loads(json.dumps(msg, default=lambda o: o.__dict__))
            self._overlay.post_set_targets(payload)

            # クリック許可領域：targets の外接矩形（union）＋安全マージン（物理ピクセルのスクリーン座標）
            try:
                union = _union_targets_rect(payload.get("targets") or [])
                if union is None:
                    # 最終手段として window.bounds を使用（ズレる可能性あり）
                    wb = payload.get("window", {}).get("bounds") or {}
                    x, y = int(wb.get("x", 0)), int(wb.get("y", 0))
                    w, h = int(wb.get("w", 0)), int(wb.get("h", 0))
                    print(f"[Click] union failed -> fallback to window.bounds=({x},{y},{w},{h})")
                else:
                    x, y, w, h = union
                    print(f"[Click] union(targets)=({x},{y},{w},{h})")

                margin = PREVIEW_BOUNDS_MARGIN
                bx, by = x - margin, y - margin
                bw, bh = w + margin * 2, h + margin * 2

                self._inject_bounds = ClickBounds(bx, by, bw, bh)
                # injector 実装によっては set_bounds がない場合もあるため try
                try:
                    self._injector.set_bounds(self._inject_bounds)
                except Exception:
                    pass
                print(f"[Click] bounds set to {self._inject_bounds} (union+{margin}px)")
            except Exception as e:
                print(f"[Click] failed to set bounds: {e!r}")
                self._inject_bounds = None
                # bounds 未設定でも inj 側は実行可能（wrapper が内側でチェック）

            return

        if typ == "clear_targets":
            _msg, errs = validate_clear_targets(obj)
            if errs:
                print(f"[WS] clear_targets validation error: {errs}")
                return
            # GUIスレッドへ依頼（active_frequencies=[] は Overlay 側の signal で通知）
            self._overlay.post_clear_targets()
            # クリック許可領域は解除（安全側）
            try:
                self._inject_bounds = None
                self._injector.set_bounds(None)
            except Exception:
                pass
            return

        if typ == "set_mode":
            _msg, errs = validate_set_mode(obj)
            if errs:
                print(f"[WS] set_mode validation error: {errs}")
                return
            print(f"[WS] set_mode: {obj.get('mode')}")
            return

        if typ == "winner":
            # DecisionSvc → Overlay: winner 通知（シム/実機どちらでも来る）
            freq = float(obj.get("freq", 0.0))
            conf = float(obj.get("confidence", 0.0))
            snr_db = float(obj.get("snr_db", 0.0))
            # UI スレッドに処理を委譲（Overlay が decisionRaised を発火し、こちらで broadcast）
            self._overlay.post_winner(freq, conf, snr_db)
            return

        if typ == "cancel":
            # Decision/EOG 検知などからのキャンセル
            reason = str(obj.get("reason", "double-blink"))
            await self.broadcast_cancel(reason)
            return

        print(f"[WS] unknown type ignored: {typ}")

    # ---- Qt -> asyncio 橋渡し ----
    def _on_decision_signal(self, target_id: str, freq: float, confidence: float, rt_ms: int) -> None:
        """
        GUIスレッドから呼ばれる。
        1) 外部アプリへ decision をブロードキャスト
        2) プレビュー開始（フリック停止＆winnerのみ静的表示）
        3) クリック予定中心へカーソル移動（必要なら bounds を一時拡張）
        4) PREVIEW_HOLD_SEC 後にクリック → プレビュー解除 → ターゲットクリア
        """
        if self._loop is None:
            return

        # 1) broadcast decision（非同期側へ）
        asyncio.run_coroutine_threadsafe(
            self.broadcast_decision(target_id, freq, confidence, rt_ms),
            self._loop,
        )

        # クリック先（画面グローバル座標）を解決
        center: Optional[Tuple[int, int]] = None
        try:
            center = self._overlay.get_target_center_xy(target_id)
        except Exception:
            center = None

        # 2) プレビュー開始（UIスレッドへ）
        try:
            self._overlay.post_start_preview(target_id)
        except Exception:
            pass

        # 3) カーソル移動（GUIスレッドから直呼びでOK）
        if center is not None:
            x, y = int(center[0]), int(center[1])

            # 許可領域チェック：外れていたら中心点を内包するように一時拡張
            try:
                bounds = getattr(self, "_inject_bounds", None)
                if bounds is not None:
                    in_bounds = (bounds.x <= x < bounds.x + bounds.w) and (bounds.y <= y < bounds.y + bounds.h)
                    if not in_bounds:
                        margin = PREVIEW_BOUNDS_MARGIN
                        nx1 = min(bounds.x, x - margin)
                        ny1 = min(bounds.y, y - margin)
                        nx2 = max(bounds.x + bounds.w, x + margin)
                        ny2 = max(bounds.y + bounds.h, y + margin)
                        self._inject_bounds = ClickBounds(nx1, ny1, nx2 - nx1, ny2 - ny1)
                        try:
                            self._injector.set_bounds(self._inject_bounds)
                        except Exception:
                            pass
                        print(f"[Click] bounds expanded to include center=({x},{y}): {self._inject_bounds}")
            except Exception as e:
                print(f"[Click] bounds check/expand failed (ignored): {e!r}")

            try:
                # move だけ先に実施（視覚的にカーソルが Winner を指す）
                mv_ok = getattr(self._injector, "move", lambda *_: True)(x, y)  # type: ignore[misc]
                print(f"[Click] move {'ok' if mv_ok else 'failed'} to ({x},{y}) for preview target_id={target_id}")
            except Exception as e:
                print(f"[Click] move failed at ({x},{y}) for target_id={target_id}: {e!r}")

            # 4) PREVIEW_HOLD_SEC 後のクリック～クリーンアップを asyncio 側にデファー
            asyncio.run_coroutine_threadsafe(
                self._preview_then_click_and_clear(target_id, x, y),
                self._loop,
            )
        else:
            # center 不明でもプレビュー→短い待機→クリアだけは行う
            asyncio.run_coroutine_threadsafe(
                self._preview_then_click_and_clear(target_id, None, None),
                self._loop,
            )

    async def _preview_then_click_and_clear(self, target_id: str, x: Optional[int], y: Optional[int]) -> None:
        """preview → 待機 → クリック → preview終了 → clear_targets → 許可領域解除 の一連処理。"""
        try:
            await asyncio.sleep(max(0.0, float(PREVIEW_HOLD_SEC)))

            # クリック（位置が分かる場合のみ）
            if x is not None and y is not None:
                try:
                    ok = False
                    if hasattr(self._injector, "move_and_click"):
                        ok = bool(getattr(self._injector, "move_and_click")(x, y))  # type: ignore[misc]
                    else:
                        mv_ok = getattr(self._injector, "move", lambda *_: True)(x, y)  # type: ignore[misc]
                        ck_ok = getattr(self._injector, "click", lambda *_: False)(x, y)  # type: ignore[misc]
                        ok = bool(mv_ok and ck_ok)
                    print(f"[Click] {'injected' if ok else 'failed'} at ({x},{y}) for target_id={target_id}")
                except Exception as e:
                    print(f"[Click] failed at ({x},{y}) for target_id={target_id}: {e!r}")

            # プレビュー終了（UIスレッドへ）
            try:
                self._overlay.post_end_preview()
            except Exception:
                pass

            # ターゲットをクリア（UIスレッドへ依頼：active_frequencies=[] 通知 & 描画停止）
            try:
                self._overlay.post_clear_targets()
            finally:
                # 許可領域リセット（安全側）
                with contextlib.suppress(Exception):
                    self._inject_bounds = None
                    self._injector.set_bounds(None)

        except asyncio.CancelledError:
            return
        except Exception as e:
            print(f"[WS] preview_then_click_and_clear error: {e!r}")

    def _on_active_freqs_signal(self, freqs: list[float]) -> None:
        """GUIスレッドから呼ばれる。asyncio 側に active_frequencies を投げる"""
        if self._loop is None:
            return
        # 1) Decision へ配信
        asyncio.run_coroutine_threadsafe(self._broadcast_active_frequencies(freqs), self._loop)
        # ログ（確認用）
        try:
            print(f"[WS] active_frequencies broadcast: {freqs}")
        except Exception:
            pass
        # 2) 単プロセス運用のフック（任意）
        if self._on_active_freqs:
            try:
                res = self._on_active_freqs(freqs)
                if asyncio.iscoroutine(res):
                    asyncio.run_coroutine_threadsafe(res, self._loop)
            except Exception:
                pass

    async def _broadcast_active_frequencies(self, freqs: list[float]) -> None:
        if not self._clients:
            return
        payload = {"type": "active_frequencies", "freqs": [float(f) for f in freqs]}
        await self._broadcast_json(payload)

    async def broadcast_decision(self, target_id: str, freq: float, confidence: float, rt_ms: int) -> None:
        payload = {
            "type": "decision",
            "target_id": str(target_id),
            "freq": float(freq),
            "confidence": float(confidence),
            "rt_ms": int(rt_ms),
        }
        await self._broadcast_json(payload)

    async def broadcast_cancel(self, reason: str) -> None:
        payload = {"type": "cancel", "reason": str(reason)}
        await self._broadcast_json(payload)

    async def _broadcast_json(self, payload: Dict[str, Any]) -> None:
        msg = json.dumps(payload)
        tasks = [self._safe_send(ci.ws, msg) for ci in list(self._clients.values())]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _safe_send(self, ws: WebSocketServerProtocol, msg: str) -> None:
        try:
            await ws.send(msg)
        except Exception as e:
            print(f"[WS] send failed: {e!r}")

    async def _heartbeat_loop(self) -> None:
        try:
            while True:
                if self._clients:
                    ts = int(time.time())
                    msg = json.dumps({"type": "heartbeat", "ts": ts})
                    await asyncio.gather(
                        *(self._safe_send(ci.ws, msg) for ci in list(self._clients.values())),
                        return_exceptions=True,
                    )
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pass
