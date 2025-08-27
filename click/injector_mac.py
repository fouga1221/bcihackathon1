"""
injector_mac.py
macOS の Quartz (pyobjc-framework-Quartz) を使ったクリック注入。
IDE での「Quartz 未解決」警告を避けるため、importlib による遅延インポートに変更。
mac 以外の OS では常に False を返す。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
import importlib
import sys

from .injector_base import ClickBounds, ClickInjector


def _load_coregraphics():
    """
    Quartz.CoreGraphics を必要時のみ読み込む。
    - macOS 以外では None
    - モジュール未インストール（pyobjc-framework-Quartz 未導入）でも None
    """
    if sys.platform != "darwin":
        return None
    try:
        return importlib.import_module("Quartz.CoreGraphics")
    except Exception:
        return None


@dataclass
class MacClickInjector(ClickInjector):
    """
    Quartz の CGEvent を用いてマウス移動/クリックを注入。
    アクセシビリティ権限がない場合やモジュール未導入の場合は False を返す。
    """
    bounds: Optional[ClickBounds] = None

    def set_bounds(self, bounds: Optional[ClickBounds]) -> None:
        self.bounds = bounds

    def move(self, x: int, y: int) -> bool:
        if not self._allowed(x, y):
            return False
        cg = _load_coregraphics()
        if cg is None:
            return False
        try:
            ev = cg.CGEventCreateMouseEvent(
                None, cg.kCGEventMouseMoved, (x, y), cg.kCGMouseButtonLeft
            )
            cg.CGEventPost(cg.kCGHIDEventTap, ev)
            return True
        except Exception:
            return False

    def click(self, x: int, y: int) -> bool:
        if not self._allowed(x, y):
            return False
        cg = _load_coregraphics()
        if cg is None:
            return False
        try:
            down = cg.CGEventCreateMouseEvent(
                None, cg.kCGEventLeftMouseDown, (x, y), cg.kCGMouseButtonLeft
            )
            up = cg.CGEventCreateMouseEvent(
                None, cg.kCGEventLeftMouseUp, (x, y), cg.kCGMouseButtonLeft
            )
            cg.CGEventPost(cg.kCGHIDEventTap, down)
            cg.CGEventPost(cg.kCGHIDEventTap, up)
            return True
        except Exception:
            return False

    def press(self, ax_id: str) -> bool:
        # AXAPI で要素Invokeは依存が重いので未対応（将来拡張）
        return False

    def _allowed(self, x: int, y: int) -> bool:
        return True if self.bounds is None else self.bounds.contains(x, y)
