"""
quick_check_unicorn.py
Unicorn の単体動作チェック用ツール。

- Unicorn の接続/取得が正しく行えるかを確認する
- フレーム形状 (ch, frames) / fs / チャンネル名 を数回表示する
- 設計仕様の固定前提（fs/型/shape）に沿う

実行例:
    python -m tools.quick_check_unicorn --frames 8 --seconds 3
"""

from __future__ import annotations

import argparse
import time
from typing import Optional

import numpy as np

from decision.adapter_unicorn import UnicornAdapter, UnicornConfig


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Quick check for g.tec Unicorn acquisition")
    p.add_argument("--serial", default=None, help="Device serial (default: first available)")
    p.add_argument("--frames", type=int, default=8, help="frames_per_read (recommended: 8-16)")
    p.add_argument("--seconds", type=float, default=3.0, help="acquisition seconds to print")
    p.add_argument("--testsignal", action="store_true", help="use Unicorn test signal")
    return p.parse_args()


def main() -> None:
    args = _parse_args()

    cfg = UnicornConfig(
        serial=(None if not args.serial else str(args.serial)),
        frames_per_read=max(1, int(args.frames)),
        testsignal=bool(args.testsignal),
    )
    adapter = UnicornAdapter(cfg)

    print("=== Unicorn Quick Check ===")
    print(f"serial={cfg.serial or '(auto)'} frames_per_read={cfg.frames_per_read} testsignal={cfg.testsignal}")

    adapter.start()
    try:
        t_end = time.monotonic() + float(args.seconds)
        printed_header = False
        n_frames = 0
        for frame in adapter.read():
            if not printed_header:
                print(f"Sampling Rate: {frame.fs:g} Hz")
                print(f"Channels({len(frame.ch_names)}): {', '.join(frame.ch_names)}")
                printed_header = True
            arr = frame.data  # shape=(ch, frames)
            assert isinstance(arr, np.ndarray) and arr.ndim == 2
            print(f"[{n_frames:04d}] ts={frame.ts:.3f} shape={arr.shape} dtype={arr.dtype}")
            n_frames += 1
            if time.monotonic() >= t_end:
                break
        print("OK: acquisition loop finished.")
    finally:
        adapter.stop()
        print("Disconnected.")


if __name__ == "__main__":
    main()
