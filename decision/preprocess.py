"""
preprocess.py
前処理ユーティリティ: バンドパス/ノッチ/再参照 と簡易EOGブリンク検出。
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from scipy.signal import butter, sosfiltfilt, iirnotch


def bandpass_sos(low: float, high: float, fs: float, order: int = 4):
    nyq = 0.5 * fs
    lowc, highc = low / nyq, high / nyq
    return butter(order, [lowc, highc], btype="bandpass", output="sos")


def notch_sos(freq: float, fs: float, q: float = 30.0):
    w0 = freq / (fs * 0.5)  # 正規化周波数(0..1)
    b, a = iirnotch(w0, q)
    # iirnotchはbaなので、sos相当へ単純変換せず、そのままfiltfiltする代替を避けるため
    # ここでは sosfiltfilt を使う都合、butter相当の帯域除去を事前に設定することも可能だが
    # 実装簡素化のため、ここではbaを返して上位でfiltfilt相当を1回だけ行う案もあり。
    # 今回は notch はオプション扱いにし、bandpass後に別途baでfiltfiltするのを避けるため、
    # notchは未使用でもよい。必要なら baフィルタ関数を別途用意する。
    return b, a


def apply_bandpass(data: np.ndarray, fs: float, low: float = 6.0, high: float = 30.0) -> np.ndarray:
    """data shape = (ch, samples)"""
    sos = bandpass_sos(low, high, fs, order=4)
    return sosfiltfilt(sos, data, axis=1)


def apply_notch_optional(data: np.ndarray, fs: float, line_hz: Optional[float]) -> np.ndarray:
    """50/60Hzノッチを必要なときだけ適用。"""
    if line_hz is None:
        return data
    # scipyのfiltfilt(ba)で適用
    b, a = iirnotch(line_hz / (fs / 2.0), 30.0)
    from scipy.signal import filtfilt

    return filtfilt(b, a, data, axis=1)


def reref_average(data: np.ndarray) -> np.ndarray:
    """平均再参照。"""
    avg = data.mean(axis=0, keepdims=True)
    return data - avg


def detect_blinks_simple(data: np.ndarray, fs: float, thresh_std: float = 6.0) -> np.ndarray:
    """
    簡易ブリンク検出（前額チャネルがある場合に高振幅でフラグ）。
    返り値: shape=(samples,), True/False のブール配列（閾値超え近傍）。
    """
    # 全チャネルの絶対値を集約し、標準偏差閾値で弾く簡易版
    x = np.abs(data).mean(axis=0)
    s = x.std()
    if s <= 1e-9:
        return np.zeros_like(x, dtype=bool)
    return x > (thresh_std * s)
