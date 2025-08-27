"""
validation.py
各メッセージの軽量バリデーションと JSON からのパース。
外部依存（jsonschema等）は使わず、仕様に沿った型・必須キーのみを確認する。
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple, Union

from .messages import (
    ActiveFrequencies,
    Cancel,
    ClearTargets,
    Decision,
    Heartbeat,
    RegisterApp,
    SetMode,
    SetTargets,
    Target,
    Winner,
    _Circle,
    _Point,
    _Rect,
    _Window,
    _WindowBounds,
)


# === 小さなユーティリティ ===


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _get(d: Dict[str, Any], key: str, typ: str) -> Tuple[bool, Optional[Any], Optional[str]]:
    if key not in d:
        return False, None, f"Missing key: {key}"
    v = d[key]
    if typ == "int" and not _is_int(v):
        return False, None, f"'{key}' must be int"
    if typ == "num" and not _is_num(v):
        return False, None, f"'{key}' must be number"
    if typ == "str" and not isinstance(v, str):
        return False, None, f"'{key}' must be string"
    if typ == "dict" and not isinstance(v, dict):
        return False, None, f"'{key}' must be object"
    if typ == "list" and not isinstance(v, list):
        return False, None, f"'{key}' must be array"
    return True, v, None


# === バリデータ実装 ===


def validate_register_app(obj: Dict[str, Any]) -> Tuple[Optional[RegisterApp], List[str]]:
    errs: List[str] = []
    if obj.get("type") != "register_app":
        errs.append("type must be 'register_app'")
        return None, errs
    ok, app, e = _get(obj, "app_name", "str")
    if not ok:
        errs.append(e or "")
    ok, pid, e = _get(obj, "pid", "int")
    if not ok:
        errs.append(e or "")
    if errs:
        return None, errs
    return RegisterApp(type="register_app", app_name=str(app), pid=int(pid)), []


def _validate_rect(o: Dict[str, Any]) -> Tuple[Optional[_Rect], List[str]]:
    errs: List[str] = []
    ok, x, e = _get(o, "x", "int")
    if not ok:
        errs.append(e or "")
    ok, y, e = _get(o, "y", "int")
    if not ok:
        errs.append(e or "")
    ok, w, e = _get(o, "w", "int")
    if not ok:
        errs.append(e or "")
    ok, h, e = _get(o, "h", "int")
    if not ok:
        errs.append(e or "")
    if errs:
        return None, errs
    return _Rect(int(x), int(y), int(w), int(h)), []


def _validate_circle(o: Dict[str, Any]) -> Tuple[Optional[_Circle], List[str]]:
    errs: List[str] = []
    ok, cx, e = _get(o, "cx", "int")
    if not ok:
        errs.append(e or "")
    ok, cy, e = _get(o, "cy", "int")
    if not ok:
        errs.append(e or "")
    ok, r, e = _get(o, "r", "int")
    if not ok:
        errs.append(e or "")
    if errs:
        return None, errs
    return _Circle(int(cx), int(cy), int(r)), []


def _validate_point(o: Dict[str, Any]) -> Tuple[Optional[_Point], List[str]]:
    errs: List[str] = []
    ok, x, e = _get(o, "x", "int")
    if not ok:
        errs.append(e or "")
    ok, y, e = _get(o, "y", "int")
    if not ok:
        errs.append(e or "")
    if errs:
        return None, errs
    return _Point(int(x), int(y)), []


def _validate_target(o: Dict[str, Any]) -> Tuple[Optional[Target], List[str]]:
    errs: List[str] = []
    ok, tid, e = _get(o, "id", "str")
    if not ok:
        errs.append(e or "")
    ok, shape, e = _get(o, "shape", "str")
    if not ok:
        errs.append(e or "")
    rect: Optional[_Rect] = None
    radius: Optional[int] = None
    circle: Optional[_Circle] = None
    polygon: Optional[List[_Point]] = None

    if isinstance(shape, str):
        if shape not in ("rect", "rounded", "circle", "polygon"):
            errs.append("shape must be one of rect/rounded/circle/polygon")
        if shape in ("rect", "rounded"):
            ok2, rdict, e2 = _get(o, "rect", "dict")
            if not ok2:
                errs.append(e2 or "")
            else:
                rect, e_rect = _validate_rect(rdict)  # type: ignore[arg-type]
                errs.extend(e_rect)
            if shape == "rounded":
                val = o.get("radius", None)
                if val is None or not _is_int(val):
                    errs.append("radius must be integer for rounded")
                else:
                    radius = int(val)
        elif shape == "circle":
            ok2, cdict, e2 = _get(o, "circle", "dict")
            if not ok2:
                errs.append(e2 or "")
            else:
                circle, e_c = _validate_circle(cdict)  # type: ignore[arg-type]
                errs.extend(e_c)
        elif shape == "polygon":
            ok2, parr, e2 = _get(o, "polygon", "list")
            if not ok2:
                errs.append(e2 or "")
            else:
                pts: List[_Point] = []
                for it in parr:  # type: ignore[assignment]
                    if not isinstance(it, dict):
                        errs.append("polygon items must be object")
                        continue
                    p, pe = _validate_point(it)
                    if pe:
                        errs.extend(pe)
                    elif p:
                        pts.append(p)
                polygon = pts

    if errs:
        return None, errs
    return Target(
        id=str(tid),
        shape=str(shape),  # type: ignore[arg-type]
        rect=rect,
        radius=radius,
        circle=circle,
        polygon=polygon,
    ), []


def validate_set_targets(obj: Dict[str, Any]) -> Tuple[Optional[SetTargets], List[str]]:
    errs: List[str] = []
    if obj.get("type") != "set_targets":
        errs.append("type must be 'set_targets'")
        return None, errs

    # window
    ok, wdict, e = _get(obj, "window", "dict")
    if not ok:
        errs.append(e or "")
        return None, errs
    werrs: List[str] = []
    ok, mon, e = _get(wdict, "monitor", "int")
    if not ok:
        werrs.append(e or "")
    ok, sca, e = _get(wdict, "scale", "num")
    if not ok:
        werrs.append(e or "")
    ok, bdict, e = _get(wdict, "bounds", "dict")
    if not ok:
        werrs.append(e or "")
    rect: Optional[_WindowBounds] = None
    if ok and isinstance(bdict, dict):
        rb, rbe = _validate_rect(bdict)  # type: ignore[arg-type]
        if rbe:
            werrs.extend(rbe)
        elif rb:
            rect = _WindowBounds(x=rb.x, y=rb.y, w=rb.w, h=rb.h)

    if werrs:
        errs.extend(werrs)
        return None, errs

    window = _Window(monitor=int(mon), scale=float(sca), bounds=rect)  # type: ignore[arg-type]

    # targets
    ok, tarr, e = _get(obj, "targets", "list")
    if not ok:
        errs.append(e or "")
        return None, errs
    targets: List[Target] = []
    for it in tarr:  # type: ignore[assignment]
        if not isinstance(it, dict):
            errs.append("targets items must be object")
            continue
        tgt, terrs = _validate_target(it)
        if terrs:
            errs.extend(terrs)
        elif tgt:
            targets.append(tgt)
    if not targets:
        errs.append("targets must contain at least one valid item")

    # optional
    freqs: Optional[List[float]] = None
    if "frequencies" in obj:
        f_ok, f_arr, e = _get(obj, "frequencies", "list")
        if not f_ok:
            errs.append(e or "")
        else:
            tmp: List[float] = []
            for v in f_arr:  # type: ignore[assignment]
                if not _is_num(v):
                    errs.append("frequencies items must be number")
                else:
                    tmp.append(float(v))
            freqs = tmp

    theme = obj.get("theme", None)
    if theme is not None and not isinstance(theme, dict):
        errs.append("theme must be object if present")

    if errs:
        return None, errs
    return SetTargets(type="set_targets", window=window, targets=targets, frequencies=freqs, theme=theme), []


def validate_clear_targets(obj: Dict[str, Any]) -> Tuple[Optional[ClearTargets], List[str]]:
    if obj.get("type") != "clear_targets":
        return None, ["type must be 'clear_targets'"]
    return ClearTargets(type="clear_targets"), []


def validate_set_mode(obj: Dict[str, Any]) -> Tuple[Optional[SetMode], List[str]]:
    if obj.get("type") != "set_mode":
        return None, ["type must be 'set_mode'"]
    mode = obj.get("mode", None)
    if mode not in ("live", "sim"):
        return None, ["mode must be 'live' or 'sim'"]
    return SetMode(type="set_mode", mode=mode), []  # type: ignore[arg-type]


def validate_decision(obj: Dict[str, Any]) -> Tuple[Optional[Decision], List[str]]:
    errs: List[str] = []
    if obj.get("type") != "decision":
        errs.append("type must be 'decision'")
        return None, errs
    ok, tid, e = _get(obj, "target_id", "str")
    if not ok:
        errs.append(e or "")
    ok, f, e = _get(obj, "freq", "num")
    if not ok:
        errs.append(e or "")
    ok, c, e = _get(obj, "confidence", "num")
    if not ok:
        errs.append(e or "")
    ok, rt, e = _get(obj, "rt_ms", "int")
    if not ok:
        errs.append(e or "")
    if errs:
        return None, errs
    return Decision(type="decision", target_id=str(tid), freq=float(f), confidence=float(c), rt_ms=int(rt)), []


def validate_cancel(obj: Dict[str, Any]) -> Tuple[Optional[Cancel], List[str]]:
    if obj.get("type") != "cancel":
        return None, ["type must be 'cancel'"]
    ok, rsn, e = _get(obj, "reason", "str")
    if not ok:
        return None, [e or ""]
    return Cancel(type="cancel", reason=str(rsn)), []


def validate_heartbeat(obj: Dict[str, Any]) -> Tuple[Optional[Heartbeat], List[str]]:
    if obj.get("type") != "heartbeat":
        return None, ["type must be 'heartbeat'"]
    ok, ts, e = _get(obj, "ts", "int")
    if not ok:
        return None, [e or ""]
    return Heartbeat(type="heartbeat", ts=int(ts)), []


def validate_active_frequencies(obj: Dict[str, Any]) -> Tuple[Optional[ActiveFrequencies], List[str]]:
    if obj.get("type") != "active_frequencies":
        return None, ["type must be 'active_frequencies'"]
    ok, arr, e = _get(obj, "freqs", "list")
    if not ok:
        return None, [e or ""]
    freqs: List[float] = []
    for v in arr:  # type: ignore[assignment]
        if not isinstance(v, (int, float)):
            return None, ["freqs items must be number"]
        freqs.append(float(v))
    return ActiveFrequencies(type="active_frequencies", freqs=freqs), []


def validate_winner(obj: Dict[str, Any]) -> Tuple[Optional[Winner], List[str]]:
    errs: List[str] = []
    if obj.get("type") != "winner":
        errs.append("type must be 'winner'")
        return None, errs
    ok, f, e = _get(obj, "freq", "num")
    if not ok:
        errs.append(e or "")
    ok, c, e = _get(obj, "confidence", "num")
    if not ok:
        errs.append(e or "")
    ok, s, e = _get(obj, "snr_db", "num")
    if not ok:
        errs.append(e or "")
    if errs:
        return None, errs
    return Winner(type="winner", freq=float(f), confidence=float(c), snr_db=float(s)), []


# === 総合パーサ ===

ParsedMessage = Union[
    RegisterApp,
    SetTargets,
    ClearTargets,
    SetMode,
    Decision,
    Cancel,
    Heartbeat,
    ActiveFrequencies,
    Winner,
]


def parse_message(payload: Union[str, Dict[str, Any]]) -> Tuple[Optional[ParsedMessage], List[str]]:
    """
    JSON文字列または辞書を受け取り、設計仕様に適合する dataclass に変換する。
    失敗時は (None, errors) を返す。
    """
    if isinstance(payload, str):
        try:
            obj = json.loads(payload)
        except Exception as exc:  # pragma: no cover
            return None, [f"invalid json: {exc}"]
    else:
        obj = payload

    if not isinstance(obj, dict):
        return None, ["payload must be a JSON object"]

    typ = obj.get("type", None)
    if typ == "register_app":
        return validate_register_app(obj)
    if typ == "set_targets":
        return validate_set_targets(obj)
    if typ == "clear_targets":
        return validate_clear_targets(obj)
    if typ == "set_mode":
        return validate_set_mode(obj)
    if typ == "decision":
        return validate_decision(obj)
    if typ == "cancel":
        return validate_cancel(obj)
    if typ == "heartbeat":
        return validate_heartbeat(obj)
    if typ == "active_frequencies":
        return validate_active_frequencies(obj)
    if typ == "winner":
        return validate_winner(obj)

    return None, ["unknown or missing 'type'"]
