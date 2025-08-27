"""
decision_logic.py
1.5s窓/0.25s hop のWelch→SNR推定を行い、EMA・ヒステリシスで安定化して winner を決定する。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np

from .preprocess import apply_bandpass, apply_notch_optional, reref_average
from .welch_psd import compute_welch_psd
from .snr_detector import snr_map_for_freqs


@dataclass
class Winner:
    freq: float
    confidence: float
    snr_db: float


class SSVEPDecisionEngine:
    """
    - バッファに (ch, samples) を追記し、1.5sごとにWelch→SNR
    - EMAで平滑化、SNR>=6dB & top-2差>=1.5dB を 0.3s 維持で確定
    """

    def __init__(
        self,
        fs: float,
        all_freqs: Iterable[float],
        ch_names: List[str],
        ema_alpha: float = 0.25,
        win_sec: float = 1.5,
        hop_sec: float = 0.25,
        snr_thr_db: float = 6.0,
        top2_delta_db: float = 1.5,
        hold_sec: float = 0.3,
        line_hz: Optional[float] = None,
    ) -> None:
        self.fs = float(fs)
        self.all_freqs = [float(f) for f in all_freqs]
        self.active_freqs = list(self.all_freqs)  # 初期は全て
        self.ch_names = list(ch_names)

        self.ema_alpha = float(ema_alpha)
        self.win_samples = int(round(win_sec * self.fs))
        self.hop_samples = int(round(hop_sec * self.fs))
        self.snr_thr_db = float(snr_thr_db)
        self.top2_delta_db = float(top2_delta_db)
        self.hold_sec = float(hold_sec)
        self.line_hz = line_hz

        self._buf = np.zeros((len(self.ch_names), 0), dtype=np.float32)
        self._last_eval_pos = 0
        self._ema: Dict[float, float] = {f: 0.0 for f in self.all_freqs}
        self._candidate: Optional[float] = None
        self._cand_since: Optional[float] = None
        self._weights = np.ones((len(self.ch_names),), dtype=np.float32)  # キャリブ後に更新

    # --- public API ---

    def set_active_freqs(self, freqs: Iterable[float]) -> None:
        """アクティブな周波数候補を設定。空なら何も検出しない。"""
        self.active_freqs = [float(f) for f in freqs]

    # 互換：getterを追加（run_sim_decision から参照される）
    def get_active_freqs(self) -> List[float]:
        """現在アクティブな周波数候補のコピーを返す。"""
        return list(self.active_freqs)

    # さらに互換：誤って呼ばれがちな名称に対応（エイリアス）
    def get_active_frequencies(self) -> List[float]:
        return self.get_active_freqs()

    def set_channel_weights(self, weights: np.ndarray) -> None:
        if weights.shape[0] == len(self.ch_names):
            self._weights = weights.astype(np.float32)

    def update(self, frame_ts: float, data: np.ndarray) -> Optional[Winner]:
        """
        フレームを追加して、必要に応じて評価を行い、winnerを返す。
        data: shape=(ch, samples)
        """
        if data.ndim != 2:
            raise ValueError("data must be 2D array of shape (ch, samples)")
        if data.shape[0] != len(self.ch_names):
            raise ValueError(f"data channels ({data.shape[0]}) != len(ch_names) ({len(self.ch_names)})")

        # バッファ追記
        self._buf = np.concatenate([self._buf, data], axis=1)

        decided: Optional[Winner] = None
        # 十分溜まったら hop ごとに評価（1回/呼び出し）
        while (self._buf.shape[1] - self._last_eval_pos) >= self.hop_samples and self._buf.shape[1] >= self.win_samples:
            start = self._buf.shape[1] - self.win_samples
            seg = self._buf[:, start : start + self.win_samples]

            # 前処理
            segp = apply_bandpass(seg, self.fs, 6.0, 30.0)
            segp = apply_notch_optional(segp, self.fs, self.line_hz)
            segp = reref_average(segp)

            # Welch
            nperseg = int(self.fs * 1.0)  # 1.0s
            noverlap = int(nperseg * 0.5)
            freqs_vec, psd = compute_welch_psd(segp, self.fs, nperseg, noverlap)

            # アクティブ候補が空なら評価スキップ
            if not self.active_freqs:
                self._candidate = None
                self._cand_since = None
                self._last_eval_pos = self._buf.shape[1]
                break

            # SNRマップ（アクティブ周波数に限定）
            snr_map = snr_map_for_freqs(freqs_vec, psd, self.active_freqs, self._weights)

            # EMA平滑
            for f, v in snr_map.items():
                self._ema[f] = self.ema_alpha * v + (1.0 - self.ema_alpha) * self._ema.get(f, 0.0)

            # top判定（単一候補でも動作）
            active_items = sorted(((f, self._ema[f]) for f in self.active_freqs), key=lambda x: x[1], reverse=True)
            if len(active_items) >= 1:
                top_f, top_v = active_items[0]
                # 候補が1つしかない場合は「2位」を極小として扱う（=差分条件を満たす）
                sec_v = active_items[1][1] if len(active_items) >= 2 else -1e9

                # 閾値を満たすか
                if (top_v >= self.snr_thr_db) and ((top_v - sec_v) >= self.top2_delta_db):
                    now = time.monotonic()
                    if self._candidate != top_f:
                        self._candidate = top_f
                        self._cand_since = now
                    elif self._cand_since is not None and (now - self._cand_since) >= self.hold_sec:
                        # 確定
                        decided = Winner(freq=top_f, confidence=self._confidence(top_v, sec_v), snr_db=top_v)
                        # リセット（連続選択を抑えるため少しだけクールダウンさせても良い）
                        self._candidate = None
                        self._cand_since = None
                        # 一度確定したら、次の hop までbreak
                        break
                else:
                    # 条件未達なら候補をクリア
                    self._candidate = None
                    self._cand_since = None

            self._last_eval_pos = self._buf.shape[1]  # 現在位置まで評価済み
        return decided

    # --- helpers ---

    @staticmethod
    def _confidence(top_v: float, sec_v: float) -> float:
        # SNR閾値からの余裕とtop-2差を0..1に圧縮する簡易関数
        margin = max(0.0, top_v - 6.0) / 6.0  # 6dB上限を仮
        sep = max(0.0, top_v - sec_v) / 6.0
        return float(max(0.0, min(1.0, 0.5 * margin + 0.5 * sep)))
