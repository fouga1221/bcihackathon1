"""
injector_x11.py
Linux(X11) 向け。xdotool を利用してクリックを注入する。
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import Optional

from .injector_base import ClickBounds, ClickInjector


@dataclass
class X11ClickInjector(ClickInjector):
    """
    - 依存: xdotool（インストールされていない場合は False を返す）
    - Wayland では動作しない場合がある（XWayland経由で可）。
    """
    bounds: Optional[ClickBounds] = None

    def set_bounds(self, bounds: Optional[ClickBounds]) -> None:
        self.bounds = bounds

    def _xdotool(self) -> Optional[str]:
        return shutil.which("xdotool")

    def move(self, x: int, y: int) -> bool:
        if not self._allowed(x, y):
            return False
        exe = self._xdotool()
        if not exe:
            return False
        try:
            subprocess.run(
                [exe, "mousemove", "--sync", str(x), str(y)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except subprocess.CalledProcessError:
            return False

    def click(self, x: int, y: int) -> bool:
        if not self._allowed(x, y):
            return False
        exe = self._xdotool()
        if not exe:
            return False
        try:
            subprocess.run(
                [exe, "mousemove", "--sync", str(x), str(y)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [exe, "click", "--repeat", "1", "1"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except subprocess.CalledProcessError:
            return False

    def press(self, ax_id: str) -> bool:
        # AT-SPI やアプリ固有のAutomationIdには対応しない。
        return False

    def _allowed(self, x: int, y: int) -> bool:
        return True if self.bounds is None else self.bounds.contains(x, y)
