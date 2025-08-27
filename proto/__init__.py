"""
proto パッケージ

WSメッセージ（register_app / set_targets / clear_targets / set_mode /
decision / cancel / heartbeat）および
decision<->overlay の active_frequencies / winner を型安全に扱うための
データクラスと軽量バリデータを提供する。
"""

from .messages import (
    RegisterApp,
    SetTargets,
    ClearTargets,
    SetMode,
    Decision,
    Cancel,
    Heartbeat,
    ActiveFrequencies,
    Winner,
)
from .validation import (
    parse_message,
    validate_register_app,
    validate_set_targets,
    validate_clear_targets,
    validate_set_mode,
    validate_decision,
    validate_cancel,
    validate_heartbeat,
    validate_active_frequencies,
    validate_winner,
)

__all__ = [
    # dataclasses
    "RegisterApp",
    "SetTargets",
    "ClearTargets",
    "SetMode",
    "Decision",
    "Cancel",
    "Heartbeat",
    "ActiveFrequencies",
    "Winner",
    # validators / parser
    "parse_message",
    "validate_register_app",
    "validate_set_targets",
    "validate_clear_targets",
    "validate_set_mode",
    "validate_decision",
    "validate_cancel",
    "validate_heartbeat",
    "validate_active_frequencies",
    "validate_winner",
]
