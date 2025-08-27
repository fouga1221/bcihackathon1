"""
welch_psd.py
Welch法でチャネルごとのPSDを推定する。
"""

from __future__ import annotations

from typing import Tuple

import numpy as np
from scipy.signal import welch


def compute_welch_psd(
    data: np.ndarray,
    fs: float,
    nperseg: int,
    noverlap: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    data: shape=(ch, samples)
    戻り値: (freqs[Fn], psd[ch, Fn])
    """
    ch, _ = data.shape
    f, Pxx = welch(data, fs=fs, nperseg=nperseg, noverlap=noverlap, axis=1, detrend="constant")
    # welch は shape=(ch, Fn) を返す（axis=1指定）
    return f, Pxx
