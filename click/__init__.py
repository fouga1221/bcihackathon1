"""
click パッケージ
- OSごとのクリック注入アダプタを提供する。
"""

from .injector_base import ClickBounds, ClickInjector, create_platform_injector

__all__ = ["ClickBounds", "ClickInjector", "create_platform_injector"]
