"""
injector_base.py
クリック注入の抽象と、OSごとの実装を選択するファクトリ。
- 失敗時は No-Op にフォールバックして落ちないようにする
- 互換のため get_injector() エイリアスを用意
- move_and_click(x, y) をラッパ側で提供（既存コード互換）
- bounds をラッパ側でも検証（越境操作は行わない）
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol
import sys
import logging
import os

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClickBounds:
    """許可された注入領域（スクリーン座標、物理ピクセル）。"""
    x: int
    y: int
    w: int
    h: int

    def contains(self, px: int, py: int) -> bool:
        return (self.x <= px < self.x + self.w) and (self.y <= py < self.y + self.h)


class ClickInjector(Protocol):
    """
    OS依存のクリック注入インターフェース。
    - set_bounds(): 許可領域を設定（Noneで無制限）
    - click(x, y): 左クリック注入（必要なら移動も含めてその座標でクリック）
    - move(x, y): マウスカーソル移動
    - press(ax_id): アクセシビリティAPI等で要素をInvoke（未対応OSはFalse）
    """

    def set_bounds(self, bounds: Optional[ClickBounds]) -> None: ...
    def click(self, x: int, y: int) -> bool: ...
    def move(self, x: int, y: int) -> bool: ...
    def press(self, ax_id: str) -> bool: ...


class _NoOpInjector:
    """フォールバック用：ログだけ出して何もしない。"""

    def __init__(self):
        self._bounds: Optional[ClickBounds] = None
        logger.warning("[Click] Using No-Op injector (fallback).")

    def set_bounds(self, bounds: Optional[ClickBounds]) -> None:
        self._bounds = bounds
        logger.info(f"[Click][noop] bounds set: {bounds}")

    def click(self, x: int, y: int) -> bool:
        if self._bounds and not self._bounds.contains(x, y):
            logger.warning(f"[Click][noop] click out of bounds: ({x},{y}) not in {self._bounds}")
            return False
        logger.info(f"[Click][noop] click({x},{y})")
        return True

    def move(self, x: int, y: int) -> bool:
        if self._bounds and not self._bounds.contains(x, y):
            logger.warning(f"[Click][noop] move out of bounds: ({x},{y}) not in {self._bounds}")
            return False
        logger.info(f"[Click][noop] move({x},{y})")
        return True

    def press(self, ax_id: str) -> bool:
        logger.info(f"[Click][noop] press({ax_id})")
        return False


class _InjectorWrapper:
    """
    各OS実装をラップして:
      - bounds の検証（越境操作は抑止）
      - move_and_click(x, y) の提供（既存コード互換）
      - 例外の握りつぶし＋ログ
    """

    def __init__(self, inner: ClickInjector):
        self._inner = inner
        self._bounds: Optional[ClickBounds] = None

    # --- 互換メソッド（既存コードで呼ばれる可能性あり） ---
    def move_and_click(self, x: int, y: int) -> bool:
        """必要に応じて move → click を連続実行。"""
        ok_move = self.move(x, y)
        ok_click = self.click(x, y) if ok_move else False
        return ok_move and ok_click

    # --- ClickInjector 互換 ---
    def set_bounds(self, bounds: Optional[ClickBounds]) -> None:
        self._bounds = bounds
        try:
            self._inner.set_bounds(bounds)
        except Exception as e:
            logger.error(f"[Click] set_bounds failed: {e!r}")

    def _check_bounds(self, x: int, y: int) -> bool:
        if self._bounds and not self._bounds.contains(x, y):
            logger.warning(f"[Click] out of bounds: ({x},{y}) not in {self._bounds}")
            return False
        return True

    def click(self, x: int, y: int) -> bool:
        if not self._check_bounds(x, y):
            return False
        try:
            return bool(self._inner.click(x, y))
        except Exception as e:
            logger.error(f"[Click] click failed at ({x},{y}): {e!r}")
            return False

    def move(self, x: int, y: int) -> bool:
        if not self._check_bounds(x, y):
            return False
        try:
            return bool(self._inner.move(x, y))
        except Exception as e:
            logger.error(f"[Click] move failed to ({x},{y}): {e!r}")
            return False

    def press(self, ax_id: str) -> bool:
        try:
            return bool(self._inner.press(ax_id))
        except Exception as e:
            logger.error(f"[Click] press({ax_id}) failed: {e!r}")
            return False


def _load_platform_injector() -> ClickInjector:
    """
    実行中のプラットフォームに応じた実装を返す。
    - Windows: SendInputベース（injector_win.WinClickInjector）
    - macOS: Quartz CGEvent（injector_mac.MacClickInjector）
    - Linux(X11): xdotool 経由（injector_x11.X11ClickInjector）
    環境変数 SSVEP_INJECTOR=noop で強制 No-Op
    """
    # 明示的な無効化（トラブルシュート用）
    if os.environ.get("SSVEP_INJECTOR", "").lower() in {"none", "noop", "off", "disable", "disabled"}:
        return _NoOpInjector()

    try:
        if sys.platform.startswith("win"):
            from .injector_win import WinClickInjector
            return WinClickInjector()
        if sys.platform == "darwin":
            from .injector_mac import MacClickInjector
            return MacClickInjector()
        # その他は X11 前提
        from .injector_x11 import X11ClickInjector
        return X11ClickInjector()
    except Exception as e:
        logger.error(f"[Click] platform injector init failed, falling back to No-Op: {e!r}")
        return _NoOpInjector()


def create_platform_injector() -> ClickInjector:
    """
    外部向けファクトリ。OS別実装をラップして安全に返す。
    """
    inj = _load_platform_injector()
    return _InjectorWrapper(inj)


# 互換用エイリアス（古い呼び出し側が使っている可能性あり）
def get_injector() -> ClickInjector:
    return create_platform_injector()
