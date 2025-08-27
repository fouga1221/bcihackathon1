"""
stimulus_renderer.py
SSVEP用のフリッカ描画ステートを管理する小さなエンジン。
60Hz想定の整数フレーム周期で各周波数のON/OFFを決める。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List


DISPLAY_REFRESH_HZ = 60.0  # 60Hz想定（設計固定）


@dataclass(frozen=True)
class FlickerSpec:
    """1刺激の仕様（整数フレーム周期・デューティ比）"""
    freq_hz: float
    frames_per_cycle: int
    on_frames: int  # デューティ比に応じたONフレーム数（概ね50%）


def _frames_per_cycle(freq_hz: float, refresh_hz: float = DISPLAY_REFRESH_HZ) -> int:
    # 整数フレーム必須。丸め誤差は避けたいので最も近い整数に丸める。
    # この設計では {10,12,15,20,7.5,6}Hz で 60Hz に対し綺麗に割り切れる。
    return max(1, round(refresh_hz / freq_hz))


def _on_frames_for_duty(frames_per_cycle: int, duty_ratio: float = 0.5) -> int:
    # 少し眩しさを抑えるなら 0.4〜0.5 程度が良い
    on_frames = max(1, int(round(frames_per_cycle * duty_ratio)))
    return min(on_frames, frames_per_cycle - 1)


class FlickerEngine:
    """
    60Hzのフレームカウンタを入力に、周波数ごとのON/OFFを返す。
    GUI側は frame_index をインクリメントしながら paint で状態を参照する。
    """

    def __init__(self, freqs_hz: Iterable[float], duty_ratio: float = 0.5) -> None:
        self._specs: Dict[float, FlickerSpec] = {}
        self._duty_ratio = duty_ratio
        self.set_frequencies(list(freqs_hz))

    def set_frequencies(self, freqs_hz: List[float]) -> None:
        self._specs = {}
        for f in freqs_hz:
            fpc = _frames_per_cycle(f)
            self._specs[f] = FlickerSpec(freq_hz=f, frames_per_cycle=fpc, on_frames=_on_frames_for_duty(fpc, self._duty_ratio))

    def active_frequencies(self) -> List[float]:
        return list(self._specs.keys())

    def is_on(self, freq_hz: float, frame_index: int) -> bool:
        spec = self._specs.get(freq_hz)
        if not spec:
            return False
        phase = frame_index % spec.frames_per_cycle
        return phase < spec.on_frames
