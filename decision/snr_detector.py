"""
snr_detector.py
指定周波数の狭帯域パワー vs 周辺帯域パワー比で SNR(dB) を算出する。
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

import numpy as np


def _band_power(freqs: np.ndarray, psd: np.ndarray, f_low: float, f_high: float) -> np.ndarray:
    """psd shape=(ch, Fn)。指定帯域の平均パワーをチャネルごとに返す。"""
    idx = (freqs >= f_low) & (freqs <= f_high)
    if not np.any(idx):
        return np.zeros(psd.shape[0], dtype=np.float32)
    band = psd[:, idx]
    return band.mean(axis=1).astype(np.float32)


def snr_db_for_f0(
    freqs: np.ndarray,
    psd: np.ndarray,
    f0: float,
    target_bw: float = 0.5,
    sideband_lo: float = 1.0,
    sideband_hi: float = 2.0,
) -> np.ndarray:
    """
    各チャネルのSNR(dB)を返す。
    target_bw: f0±target_bw を目標帯域
    sideband_[lo,hi]: f0±[lo..hi] を側帯域として平均
    """
    p_tgt = _band_power(freqs, psd, f0 - target_bw, f0 + target_bw)
    # 側帯域を左右に複数バンド取って平均
    p_sb1 = _band_power(freqs, psd, f0 - sideband_hi, f0 - sideband_lo)
    p_sb2 = _band_power(freqs, psd, f0 + sideband_lo, f0 + sideband_hi)
    p_sb = np.maximum((p_sb1 + p_sb2) * 0.5, 1e-12)
    snr_db = 10.0 * np.log10(np.maximum(p_tgt, 1e-12) / p_sb)
    return snr_db.astype(np.float32)


def aggregate_snr_by_weights(snr_db_ch: np.ndarray, weights: np.ndarray) -> float:
    """
    チャネルごとのSNR(dB)を重み付け平均で集約（線形領域で平均→dB化しても良いが簡素化）。
    ここではdB値をそのまま重み平均する近似を採用。
    """
    w = weights / (np.sum(weights) + 1e-9)
    return float(np.sum(snr_db_ch * w))


def snr_map_for_freqs(
    freqs_vec: np.ndarray,
    psd: np.ndarray,
    targets: Iterable[float],
    weights: np.ndarray,
) -> Dict[float, float]:
    """各候補周波数に対する集約SNR(dB)を dict で返す。"""
    out: Dict[float, float] = {}
    for f0 in targets:
        snr_db_ch = snr_db_for_f0(freqs_vec, psd, f0)
        out[float(f0)] = aggregate_snr_by_weights(snr_db_ch, weights)
    return out
