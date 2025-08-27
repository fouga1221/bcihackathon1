"""
messages.py
WSメッセージのデータクラス定義（設計仕様に準拠）。
新規フィールドは追加しない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Literal, Optional


# === 外部アプリ -> Overlay ===


@dataclass(frozen=True)
class RegisterApp:
    type: Literal["register_app"]
    app_name: str
    pid: int


@dataclass(frozen=True)
class _Rect:
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class _Circle:
    cx: int
    cy: int
    r: int


@dataclass(frozen=True)
class _Point:
    x: int
    y: int


TargetShape = Literal["rect", "rounded", "circle", "polygon"]


@dataclass(frozen=True)
class Target:
    id: str
    shape: TargetShape
    rect: Optional[_Rect] = None
    radius: Optional[int] = None
    circle: Optional[_Circle] = None
    polygon: Optional[List[_Point]] = None


@dataclass(frozen=True)
class _WindowBounds:
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class _Window:
    monitor: int
    scale: float
    bounds: _WindowBounds


@dataclass(frozen=True)
class SetTargets:
    type: Literal["set_targets"]
    window: _Window
    targets: List[Target]
    # 設計書の例に出てくる任意フィールド
    frequencies: Optional[List[float]] = None
    theme: Optional[Dict[str, object]] = None


@dataclass(frozen=True)
class ClearTargets:
    type: Literal["clear_targets"]


@dataclass(frozen=True)
class SetMode:
    type: Literal["set_mode"]
    mode: Literal["live", "sim"]


# === Overlay -> 外部アプリ ===


@dataclass(frozen=True)
class Decision:
    type: Literal["decision"]
    target_id: str
    freq: float
    confidence: float
    rt_ms: int


@dataclass(frozen=True)
class Cancel:
    type: Literal["cancel"]
    reason: str


@dataclass(frozen=True)
class Heartbeat:
    type: Literal["heartbeat"]
    ts: int  # epoch seconds


# === Overlay <-> DecisionSvc ===


@dataclass(frozen=True)
class ActiveFrequencies:
    type: Literal["active_frequencies"]
    freqs: List[float]


@dataclass(frozen=True)
class Winner:
    type: Literal["winner"]
    freq: float
    confidence: float
    snr_db: float
