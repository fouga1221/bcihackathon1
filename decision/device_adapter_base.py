"""
device_adapter_base.py
EEGデバイス読み出しの抽象クラスとフレーム表現。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, List
import numpy as np


@dataclass
class EEGFrame:
    """
    1回のデバイス読み出し分のEEGデータ。
    data: shape = (n_channels, n_samples), dtype=float32
    ts  : 取得開始の単調時刻（秒）
    fs  : サンプリング周波数（Hz）
    ch_names: チャンネル名（例: ["Ch1", "Ch2", ...]）
    """
    ts: float
    data: np.ndarray
    fs: float
    ch_names: List[str]


class EEGDeviceAdapter:
    """デバイスごとのラッパはこの抽象に準拠する。"""

    def start(self) -> None:
        raise NotImplementedError

    def read(self) -> Iterator[EEGFrame]:
        """ブロッキングでフレームを順次yieldする。"""
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError
