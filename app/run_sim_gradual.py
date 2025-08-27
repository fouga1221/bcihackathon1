"""
run_sim_gradual.py
合成EEGで DecisionEngine の動作を確認し、Overlay と内部WSで往復するデモ。
ポイント:
- アクティブなターゲット周波数 f0 の成分振幅が「徐々に増える」ように時間依存エンベロープを適用
- 各“注視”開始から決定までの遅延が 2〜15 秒（デフォルト）になるように **ゲート**を設ける
  （DecisionEngine がそれ以前に winner を返しても、ゲート時間に到達するまで送信を保留）
- run_sim_decision の挙動を踏襲（--fixed/--random/--dwell/ノイズ等）

使い方例:
  python run_sim_gradual.py --random --latency-min 2.0 --latency-max 15.0 --noise 2.0

※ Overlay 側から active_frequencies が届くまで待機します
"""

from __future__ import annotations

import argparse
import asyncio
import math
import random
import time
from typing import List, Optional, Tuple

import numpy as np
from numpy.typing import NDArray

from decision.decision_logic import SSVEPDecisionEngine, Winner
from decision.device_adapter_base import EEGFrame
from decision.ws_client import DecisionWSClient

# 実験に使う全候補周波数（DecisionEngine の all_freqs に渡す）
ALL_FREQS: List[float] = [3, 5, 7, 12, 15, 17]


# ========= 引数 =========

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Decision simulator (gradual SSVEP → WS client)")
    p.add_argument("--ws", default="ws://127.0.0.1:9414/v1", help="Overlay WS URL")
    p.add_argument("--fs", type=float, default=250.0, help="Sampling rate Hz (default: 250)")
    p.add_argument("--channels", type=int, default=3, help="Number of channels (default: 3)")
    p.add_argument("--hop", type=float, default=0.25, help="Chunk hop sec (default: 0.25)")
    # 信号/ノイズ
    p.add_argument("--amp-max", type=float, default=10.0, help="Target sinus max amplitude once saturated")
    p.add_argument("--amp-base", type=float, default=0.5, help="Initial amplitude at the start of focus epoch")
    p.add_argument("--noise", type=float, default=2.0, help="Noise std (relative)")
    # 遅延（注視開始→winner送信までの目標遅延）
    p.add_argument("--latency-min", type=float, default=2.0, help="Min decision delay seconds")
    p.add_argument("--latency-max", type=float, default=15.0, help="Max decision delay seconds")
    # ターゲット切替
    p.add_argument("--dwell", type=float, default=6.0, help="Seconds to dwell on the same target freq")
    p.add_argument("--fixed", type=float, default=None, help="Fixed target frequency (skip switching)")
    p.add_argument("--random", action="store_true",
                   help="Randomize target selection among active freqs at each dwell (ignored if --fixed)")
    p.add_argument("--seed", type=int, default=0, help="Random seed")
    # DecisionEngine パラメータ（必要に応じて調整）
    p.add_argument("--win", type=float, default=1.5, help="Decision window length (sec)")
    p.add_argument("--hop-decision", type=float, default=0.25, help="Decision hop (sec)")
    p.add_argument("--snr-thr", type=float, default=6.0, help="SNR threshold (dB)")
    p.add_argument("--top2-delta", type=float, default=1.5, help="Top2 delta (dB)")
    p.add_argument("--hold", type=float, default=0.3, help="Hold duration after decision (sec)")
    return p.parse_args()


# ========= 合成EEG =========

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
    f0 正弦 + （ホワイト + 簡易1/f）ノイズ。
    返り値 shape=(ch, n)
    """
    t = (np.arange(n, dtype=np.float32) / fs) + np.float32(t0)
    sig = np.empty((ch, n), dtype=np.float32)
    w = np.float32(2.0 * math.pi * f0)
    for i in range(ch):
        sig[i, :] = amp * np.sin(w * t + np.float32(ch_phase[i]))

    # ノイズ
    white = np.random.randn(ch, n).astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    freqs[freqs == 0] = 1.0
    spec = np.fft.rfft(white, axis=1)
    spec /= freqs  # 1/f
    colored = np.fft.irfft(spec, n=n, axis=1).astype(np.float32)

    data = sig + noise * (0.7 * white + 0.3 * colored)
    return data


def _ramp_envelope(t_since: float, t_goal: float, amp_base: float, amp_max: float) -> float:
    """
    注視開始からの経過 t_since と目標遅延 t_goal から、0→amp_max に滑らかに上がるエンベロープを算出。
    - t_since < t_goal: 余弦イーズイン 0→1
    - t_since >= t_goal: 1 （飽和）
    """
    t_since = max(0.0, float(t_since))
    t_goal = max(0.05, float(t_goal))
    if t_since >= t_goal:
        return float(amp_max)
    x = t_since / t_goal  # 0..1
    ease = 0.5 * (1.0 - math.cos(math.pi * x))  # 0..1
    return float(amp_base + (amp_max - amp_base) * ease)


# ========= メイン =========

async def main_async() -> None:
    args = _parse_args()

    fs = float(args.fs)
    ch = int(args.channels)
    hop = float(args.hop)

    amp_max = float(args.amp_max)
    amp_base = float(args.amp_base)
    noise = float(args.noise)

    random.seed(args.seed)
    np.random.seed(args.seed)

    # --- Decision エンジン ---
    engine = SSVEPDecisionEngine(
        fs=fs,
        all_freqs=ALL_FREQS,
        ch_names=[f"Ch{i+1}" for i in range(ch)],
        ema_alpha=0.25,
        win_sec=float(args.win),
        hop_sec=float(args.hop_decision),
        snr_thr_db=float(args.snr_thr),
        top2_delta_db=float(args.top2_delta),
        hold_sec=float(args.hold),
        line_hz=None,
    )
    engine.set_active_freqs([])

    # --- WS クライアント ---
    ws = DecisionWSClient(url=args.ws)

    # シミュレーション状態
    active_freqs: List[float] = []
    current_f0: Optional[float] = None
    last_switch = time.monotonic()

    # 遅延ゲート
    since_focus: float = 0.0
    gate_goal_sec: float = 5.0  # 2〜15秒から後でサンプリング
    decided_buffer: Optional[Winner] = None  # ゲート解除まで保持

    def _sample_goal_delay() -> float:
        lo = max(0.1, float(args.latency_min))
        hi = max(lo, float(args.latency_max))
        return random.uniform(lo, hi)

    def _choose_next_freq(af: List[float], cur: Optional[float]) -> float:
        if not af:
            raise ValueError("active frequencies empty")
        if args.fixed is not None:
            return float(args.fixed)
        if args.random:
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
        """Overlay から active_frequencies を受け取るたびに“注視エポック”を開始/更新。"""
        nonlocal active_freqs, current_f0, last_switch, since_focus, gate_goal_sec, decided_buffer
        active_freqs = [float(f) for f in (freqs or [])]
        if not active_freqs:
            current_f0 = None
            engine.set_active_freqs([])
            print("[GradSim] active_freqs: []")
            return

        engine.set_active_freqs(active_freqs)
        current_f0 = _choose_next_freq(active_freqs, None)
        last_switch = time.monotonic()

        # エポックの初期化
        since_focus = 0.0
        gate_goal_sec = _sample_goal_delay()
        decided_buffer = None

        mode = "random" if args.random and args.fixed is None else ("fixed" if args.fixed is not None else "round-robin")
        print(f"[GradSim] active={active_freqs} / current={current_f0} ({mode}), gate={gate_goal_sec:.2f}s")

    # ws_client 側がこのコールバック名を呼ぶ前提
    ws.on_active_freqs = on_active  # type: ignore[attr-defined]

    await ws.connect()
    print("[GradSim] connected. waiting for active_frequencies...")

    # 合成EEG生成用の状態
    n = max(1, int(hop * fs))
    t0 = 0.0
    ch_phase = np.random.rand(ch).astype(np.float32) * (2.0 * math.pi)

    try:
        while True:
            await asyncio.sleep(hop)

            # アクティブが無ければ待つ
            af = engine.get_active_frequencies()
            if not af:
                continue

            # current_f0 未設定なら初期選択＆ゲート初期化
            if current_f0 is None:
                current_f0 = _choose_next_freq(af, None)
                last_switch = time.monotonic()
                since_focus = 0.0
                gate_goal_sec = _sample_goal_delay()
                decided_buffer = None
                print(f"[GradSim] init current={current_f0}, gate={gate_goal_sec:.2f}s")

            # dwell 経過でターゲット切替（--fixed の場合は切替しない）
            if args.fixed is None and (time.monotonic() - last_switch) >= float(args.dwell):
                current_f0 = _choose_next_freq(af, current_f0)
                last_switch = time.monotonic()
                since_focus = 0.0
                gate_goal_sec = _sample_goal_delay()
                decided_buffer = None
                print(f"[GradSim] switch -> {current_f0} Hz, gate={gate_goal_sec:.2f}s")

            # 現在のエンベロープ（“徐々に増える”）
            amp_now = _ramp_envelope(since_focus, gate_goal_sec, amp_base, amp_max)

            # フレーム合成
            now = time.monotonic()
            data = _synth_chunk(fs, ch, n, float(current_f0), amp_now, noise, t0, ch_phase)
            t0 += n / fs
            since_focus = time.monotonic() - last_switch

            # Decision 更新
            decided: Optional[Winner] = engine.update(now, data)
            # 早すぎる決定はバッファに保持（または上書き）し、ゲート解放まで送らない
            if decided is not None:
                decided_buffer = decided

            # ゲート条件: 目標遅延を過ぎており、かつ最新の決定が存在
            if decided_buffer is not None and since_focus >= gate_goal_sec:
                d = decided_buffer
                print(
                    f"[GradSim] gated winner send: f={d.freq:.2f}Hz, "
                    f"conf={d.confidence:.2f}, snr={d.snr_db:.2f}dB, "
                    f"delay={since_focus:.2f}s (goal={gate_goal_sec:.2f}s)"
                )
                await ws.send_winner(d.freq, d.confidence, d.snr_db)
                # 送信後はホールドに入る想定。次の切替まで特に何もしない（engine.hold_secに依存）。
                decided_buffer = None

    except asyncio.CancelledError:
        pass


def main() -> None:
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
