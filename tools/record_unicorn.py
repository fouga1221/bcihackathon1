"""
record_unicorn.py
Unicorn から取得した EEG をファイル保存するユーティリティ。

- 形式: .npz（推奨）または .csv
- .npz: data(float32, shape=(ch, samples)), fs(float), ch_names(list[str]), t0(monotonic)
- .csv: 1行目ヘッダ "t_rel_s,Ch1,Ch2,...", 以降サンプルごと
  * サンプル間隔は 1/fs。t_rel_s はフレーム先頭 ts + サンプルオフセット基準

実行例:
    python -m tools.record_unicorn --out run1.npz --seconds 15
    python -m tools.record_unicorn --out run2.csv --format csv --seconds 10
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import time
from typing import List, Optional, Tuple

import numpy as np

from decision.adapter_unicorn import UnicornAdapter, UnicornConfig


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Record EEG from g.tec Unicorn to file")
    p.add_argument("--serial", default=None, help="Device serial (default: first available)")
    p.add_argument("--frames", type=int, default=8, help="frames_per_read (recommended: 8-16)")
    p.add_argument("--seconds", type=float, default=15.0, help="record seconds")
    p.add_argument("--out", required=True, help="output file (.npz or .csv)")
    p.add_argument("--format", choices=["npz", "csv"], default=None, help="override by format")
    p.add_argument("--testsignal", action="store_true", help="use Unicorn test signal")
    return p.parse_args()


def _fmt_from_path(path: str, override: Optional[str]) -> str:
    if override:
        return override
    _, ext = os.path.splitext(path.lower())
    if ext == ".csv":
        return "csv"
    return "npz"


def _write_npz(path: str, fs: float, ch_names: List[str], t0: float, data_concat: np.ndarray) -> None:
    # data_concat: shape=(ch, total_samples)
    np.savez(
        path,
        data=data_concat.astype(np.float32, copy=False),
        fs=float(fs),
        ch_names=np.array(ch_names, dtype=object),
        t0=float(t0),
    )


def _write_csv(path: str, fs: float, ch_names: List[str], t0: float, data_concat: np.ndarray) -> None:
    # data_concat: shape=(ch, total_samples)
    total = int(data_concat.shape[1])
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        header = ["t_rel_s"] + ch_names
        writer.writerow(header)
        inv_fs = 1.0 / fs
        for i in range(total):
            t_rel = i * inv_fs
            row = [f"{t_rel:.6f}"] + [f"{data_concat[c, i]:.6f}" for c in range(len(ch_names))]
            writer.writerow(row)


def main() -> None:
    args = _parse_args()
    fmt = _fmt_from_path(args.out, args.format)

    cfg = UnicornConfig(
        serial=(None if not args.serial else str(args.serial)),
        frames_per_read=max(1, int(args.frames)),
        testsignal=bool(args.testsignal),
    )
    adapter = UnicornAdapter(cfg)

    print("=== Unicorn Recorder ===")
    print(f"out={args.out} format={fmt} seconds={args.seconds} frames_per_read={cfg.frames_per_read}")
    print(f"serial={cfg.serial or '(auto)'} testsignal={cfg.testsignal}")

    adapter.start()
    buf = None  # type: ignore[assignment]
    fs = None  # type: ignore[assignment]
    ch_names: List[str] = []
    t0 = time.monotonic()

    try:
        t_end = t0 + float(args.seconds)
        for frame in adapter.read():
            if fs is None:
                fs = float(frame.fs)
                ch_names = list(frame.ch_names)
                buf = frame.data.astype(np.float32, copy=True)
                t0 = float(frame.ts)
            else:
                # concat over time axis
                buf = np.concatenate([buf, frame.data.astype(np.float32, copy=False)], axis=1)  # type: ignore[union-attr]
            if time.monotonic() >= t_end:
                break

        if fs is None or buf is None:
            print("No data acquired.")
            return

        # write
        if fmt == "csv":
            _write_csv(args.out, fs, ch_names, t0, buf)
        else:
            _write_npz(args.out, fs, ch_names, t0, buf)
        print(f"Saved: {args.out}  (shape={buf.shape}, fs={fs:g}Hz)")
    finally:
        adapter.stop()
        print("Disconnected.")


if __name__ == "__main__":
    main()
