"""
calibration.py
簡易キャリブレーション：周波数別に注視区間を記録し、チャネル重みを推定する。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

import numpy as np

from .welch_psd import compute_welch_psd
from .snr_detector import snr_db_for_f0


@dataclass
class CalibResult:
    channel_weights: np.ndarray  # shape=(ch,)
    per_freq_gain: Dict[float, float]  # 周波数別スケーリング（必要に応じて）


@dataclass
class Calibrator:
    fs: float
    ch_names: List[str]
    _store: Dict[float, List[np.ndarray]] = field(default_factory=dict)

    def add_epoch(self, f0: float, data_epoch: np.ndarray) -> None:
        """
        周波数f0を注視したときのデータ（shape=(ch, samples)）を蓄積。
        """
        self._store.setdefault(float(f0), []).append(data_epoch.astype(np.float32, copy=True))

    def solve(self) -> CalibResult:
        """
        各周波数でのチャネルSNRを見て、OCC優位チャネルに重みが乗るような重みベクトルを推定。
        ここでは単純に、全周波数の平均SNR[dB]をチャネルごとに算出し、softmax的に正規化して重みとする。
        """
        if not self._store:
            w = np.ones((len(self.ch_names),), dtype=np.float32)
            return CalibResult(channel_weights=w, per_freq_gain={})

        ch = len(self.ch_names)
        snr_sum = np.zeros((ch,), dtype=np.float32)
        count = 0
        for f0, epochs in self._store.items():
            for ep in epochs:
                # Welch
                nperseg = int(self.fs * 1.0)
                noverlap = int(nperseg * 0.5)
                freqs, psd = compute_welch_psd(ep, self.fs, nperseg, noverlap)
                snr_db_ch = snr_db_for_f0(freqs, psd, float(f0))
                snr_sum += snr_db_ch
                count += 1
        snr_mean = snr_sum / max(1, count)

        # softmax風重み（数値安定のためオフセット）
        x = snr_mean - np.max(snr_mean)
        w = np.exp(x)
        w = w / (w.sum() + 1e-9)
        return CalibResult(channel_weights=w.astype(np.float32), per_freq_gain={})
