"""
run_decision.py
Unicorn → DecisionEngine → WS クライアントの実行エントリ。
- Overlay からの active_frequencies を受け、SNR評価→winner/cancel を送る。
- 仕様の公開API／内部APIを厳守（新規フィールドは追加しない）。
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import time
from collections import deque
from typing import Deque, List, Optional

import numpy as np
from numpy.typing import NDArray

from decision.adapter_unicorn import UnicornAdapter, UnicornConfig
from decision.decision_logic import SSVEPDecisionEngine, Winner
from decision.device_adapter_base import EEGFrame
from decision.preprocess import detect_blinks_simple
from decision.ws_client import DecisionWSClient


ALL_FREQS: List[float] = [10.0, 12.0, 15.0, 20.0, 7.5, 6.0]


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Decision service (Unicorn → SSVEP → WS client)")
    p.add_argument("--ws", default="ws://127.0.0.1:9414/v1", help="Overlay WS URL")
    p.add_argument("--frames", type=int, default=8, help="Unicorn frames_per_read (default: 8)")
    p.add_argument("--testsignal", action="store_true", help="Use Unicorn test signal")
    p.add_argument("--line", type=float, default=0.0, help="Line frequency for notch (0=off)")
    return p.parse_args()


class _BlinkDetector:
    """
    ごく簡易なダブル瞬き検出。
    - detect_blinks_simple で閾値超えサンプルがあれば「瞬き」と見なし、その時刻を記録。
    - 直近 0.6 s に 2回以上あればキャンセル発火。
    """

    def __init__(self, fs: float, window_sec: float = 0.6) -> None:
        self.fs = float(fs)
        self._win = float(window_sec)
        self._events: Deque[float] = deque(maxlen=8)

    def update_and_check(self, ts: float, data: NDArray[np.float32]) -> bool:
        flags = detect_blinks_simple(data, self.fs)  # shape=(samples,)
        if np.any(flags):
            self._events.append(ts)
        # 時間窓内の件数
        now = ts
        while self._events and (now - self._events[0]) > self._win:
            self._events.popleft()
        return len(self._events) >= 2


async def _run_acquisition_loop(
    adapter: UnicornAdapter,
    ws: DecisionWSClient,
    line_hz: Optional[float],
) -> None:
    """
    Unicorn からのフレームを処理し、必要に応じて winner/cancel を送信する。
    """
    engine: Optional[SSVEPDecisionEngine] = None
    active_freqs: List[float] = list(ALL_FREQS)
    blink: Optional[_BlinkDetector] = None

    # Overlay からの active_frequencies を反映
    async def on_active(freqs: List[float]) -> None:
        nonlocal active_freqs, engine
        active_freqs = [float(f) for f in freqs] if freqs else list(ALL_FREQS)
        if engine:
            engine.set_active_freqs(active_freqs)

    ws.on_active_freqs = on_active  # 受信時に呼ばれる

    adapter.start()
    try:
        for frame in adapter.read():
            # 初回にエンジン確立
            if engine is None:
                engine = SSVEPDecisionEngine(
                    fs=frame.fs,
                    all_freqs=ALL_FREQS,
                    ch_names=frame.ch_names,
                    ema_alpha=0.25,
                    win_sec=1.5,
                    hop_sec=0.25,
                    snr_thr_db=6.0,
                    top2_delta_db=1.5,
                    hold_sec=0.3,
                    line_hz=(None if (line_hz or 0.0) <= 0.0 else float(line_hz)),
                )
                engine.set_active_freqs(active_freqs)
                blink = _BlinkDetector(fs=frame.fs)

            # キャンセル（ダブル瞬き）
            if blink is not None and blink.update_and_check(frame.ts, frame.data):
                await ws.send_cancel("double-blink")
                # 直後の誤爆を避ける簡易クールダウン
                await asyncio.sleep(0.25)

            # SSVEP 決定
            decided: Optional[Winner] = engine.update(frame.ts, frame.data)
            if decided is not None:
                await ws.send_winner(decided.freq, decided.confidence, decided.snr_db)

            await asyncio.sleep(0)  # 他タスクへ譲る
    finally:
        adapter.stop()


async def main_async() -> None:
    args = _parse_args()

    # WS クライアント接続
    ws = DecisionWSClient(url=args.ws)
    await ws.connect()

    # Unicorn アダプタ
    cfg = UnicornConfig(serial=None, frames_per_read=max(1, int(args.frames)), testsignal=bool(args.testsignal))
    adapter = UnicornAdapter(cfg)

    await _run_acquisition_loop(adapter, ws, (args.line if args.line > 0 else None))


def main() -> None:
    # Ctrl+C をきちんと止める
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
