"""
run_sim_decision.py
合成EEGで DecisionEngine の動作を確認し、Overlay と内部WSで往復するエントリ。
- 実機デバイスが無くても end-to-end のデモが可能。
- 公開API・内部APIのスキーマは実機時と同一（active_frequencies / winner）。
- 追加: --random を指定すると、各 dwell ごとに「狙う周波数」をアクティブ集合からランダム選択
  （--fixed 指定時は無効）
"""

from __future__ import annotations

import argparse
import asyncio
import math
import random
import time
from typing import List, Optional

import numpy as np
from numpy.typing import NDArray

from decision.decision_logic import SSVEPDecisionEngine, Winner
from decision.device_adapter_base import EEGFrame
from decision.ws_client import DecisionWSClient


ALL_FREQS: List[float] = [3, 5, 7, 12, 15, 17]


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Decision simulator (synthetic EEG → WS client)")
    p.add_argument("--ws", default="ws://127.0.0.1:9414/v1", help="Overlay WS URL")
    p.add_argument("--fs", type=float, default=250.0, help="Sampling rate Hz (default: 250)")
    p.add_argument("--channels", type=int, default=3, help="Number of channels (default: 3)")
    # SNRを出しやすい既定値に上げる（amp↑、noise↓）
    p.add_argument("--amp", type=float, default=10.0, help="Signal amplitude (relative)")
    p.add_argument("--noise", type=float, default=1.5, help="Noise std (relative)")
    p.add_argument("--hop", type=float, default=0.25, help="Chunk hop sec (default: 0.25)")
    # デモ用：一定秒数ごとに“注視”周波数を切替
    p.add_argument("--dwell", type=float, default=3.0, help="Seconds to dwell on the same target freq")
    p.add_argument("--fixed", type=float, default=None, help="Fixed target frequency (skip switching)")
    p.add_argument("--random", action="store_true",
                   help="Randomize target selection among active frequencies at each dwell "
                        "(ignored if --fixed is set)")
    p.add_argument("--seed", type=int, default=0, help="Random seed")
    return p.parse_args()


def _synth_chunk(
    fs: float,
    ch: int,
    n: int,
    f0: float,
    amp: float,
    noise: float,
    t0: float,
    ch_phase: np.ndarray,
) -> NDArray[np.float32]:
    """
    f0 成分 + 1/f ノイズ風 + 白色雑音。shape=(ch, n)
    - 位相はチャネル毎にずらす（空間の独立性っぽさを出す）
    - hopを跨いでも時間連続（t0を積み上げ）
    """
    t = (np.arange(n, dtype=np.float32) / fs) + np.float32(t0)
    # 正弦（チャネルごとに位相差）
    sig = np.empty((ch, n), dtype=np.float32)
    w = np.float32(2.0 * math.pi * f0)
    for i in range(ch):
        sig[i, :] = amp * np.sin(w * t + np.float32(ch_phase[i]))

    # 簡易 1/f ノイズ（ホワイト→周波数領域で1/f重み→逆FFT）
    white = np.random.randn(ch, n).astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    freqs[freqs == 0] = 1.0
    spec = np.fft.rfft(white, axis=1)
    spec /= freqs  # 1/f
    colored = np.fft.irfft(spec, n=n, axis=1).astype(np.float32)

    data = sig + noise * (0.7 * white + 0.3 * colored)
    return data


async def main_async() -> None:
    args = _parse_args()

    fs = float(args.fs)
    ch = int(args.channels)
    hop = float(args.hop)
    amp = float(args.amp)
    noise = float(args.noise)

    random.seed(args.seed)
    np.random.seed(args.seed)

    # --- Decision エンジン ---
    engine = SSVEPDecisionEngine(
        fs=fs,
        all_freqs=ALL_FREQS,
        ch_names=[f"Ch{i+1}" for i in range(ch)],
        ema_alpha=0.25,
        win_sec=1.5,
        hop_sec=0.25,
        snr_thr_db=6.0,
        top2_delta_db=1.5,
        hold_sec=0.3,
        line_hz=None,
    )
    # 初期は無効（Overlay から active_frequencies を受け取るまで検出停止）
    engine.set_active_freqs([])

    # --- WS クライアント ---
    ws = DecisionWSClient(url=args.ws)

    active_freqs: List[float] = []
    current_f0: Optional[float] = None
    last_switch = time.monotonic()

    def _choose_next_freq(af: List[float], cur: Optional[float]) -> float:
        """--fixed なしの切替時に次の f0 を選ぶ。--random 指定時はランダム、無指定ならラウンドロビン。"""
        if not af:
            raise ValueError("active frequencies empty")
        if args.random:
            # 現在と異なるものを優先（1個しかない場合はそれ）
            candidates = [f for f in af if cur is None or abs(f - cur) > 1e-9]
            if not candidates:
                candidates = af
            return float(random.choice(candidates))
        # ラウンドロビン
        if cur is None:
            return float(af[0])
        try:
            idx = (af.index(cur) + 1) % len(af)  # type: ignore[arg-type]
        except ValueError:
            idx = 0
        return float(af[idx])

    async def on_active(freqs: List[float]) -> None:
        """Overlayから active_frequencies を受け取ったときの処理"""
        nonlocal active_freqs, current_f0, last_switch
        active_freqs = [float(f) for f in (freqs or [])]
        if not active_freqs:
            current_f0 = None
            engine.set_active_freqs([])  # 何も狙わない
            print("[Sim] active_freqs: []")
            return

        engine.set_active_freqs(active_freqs)
        # 初期“注視”周波数
        if args.fixed is not None:
            current_f0 = float(args.fixed)
        else:
            current_f0 = _choose_next_freq(active_freqs, None)
        last_switch = time.monotonic()
        mode = "random" if args.random and args.fixed is None else ("fixed" if args.fixed is not None else "round-robin")
        print(f"[Sim] active_freqs: {active_freqs} / current={current_f0} ({mode})")

    # ws_client 側がこのコールバック名を呼ぶ前提
    ws.on_active_freqs = on_active  # type: ignore[attr-defined]

    await ws.connect()
    print("[Sim] connected. waiting for active_frequencies...")

    # 合成EEG生成用の状態
    n = max(1, int(hop * fs))
    t0 = 0.0
    ch_phase = np.random.rand(ch).astype(np.float32) * (2.0 * math.pi)

    try:
        while True:
            await asyncio.sleep(hop)

            # “注視”ターゲットが無ければ待つ
            af = engine.get_active_frequencies()
            if not af:
                continue

            # current_f0 未設定なら初期選択
            if current_f0 is None:
                if args.fixed is not None:
                    current_f0 = float(args.fixed)
                else:
                    current_f0 = _choose_next_freq(af, None)
                last_switch = time.monotonic()

            # dwell 経過で次の周波数に切替（--fixed 指定時は切替しない）
            if args.fixed is None and (time.monotonic() - last_switch) >= float(args.dwell):
                current_f0 = _choose_next_freq(af, current_f0)
                last_switch = time.monotonic()
                print(f"[Sim] switch target -> {current_f0} Hz")

            # フレーム合成
            now = time.monotonic()
            data = _synth_chunk(fs, ch, n, float(current_f0), amp, noise, t0, ch_phase)
            t0 += n / fs  # 時間を前進させて連続性を維持

            frame = EEGFrame(ts=now, data=data, fs=fs, ch_names=[f"Ch{i+1}" for i in range(ch)])

            decided: Optional[Winner] = engine.update(frame.ts, frame.data)
            if decided is not None:
                print(f"[Sim] winner: f={decided.freq:.2f}Hz, conf={decided.confidence:.2f}, snr={decided.snr_db:.2f}dB")
                await ws.send_winner(decided.freq, decided.confidence, decided.snr_db)
    except asyncio.CancelledError:
        pass


def main() -> None:
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
