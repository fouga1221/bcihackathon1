"""
injector_win.py
Windows の SendInput API を用いて、スクリーン座標へのクリックを注入する。

修正点:
- ctypes.wintypes に ULONG_PTR が無い環境へ対応（自前定義）
- INPUT 構造体を {type, mi} で定義（Union をやめて ABI ミスを回避）
- SendInput の argtypes/restype を明示、失敗時に GetLastError を表示
- 仮想デスクトップ対応（MOUSEEVENTF_VIRTUALDESK）
- click(x,y) は SetCursorPos→DOWN/UP に変更して可視的な移動を保証
- move(x,y) は ABS 移動（失敗時は SetCursorPos フォールバック）
- GetCursorPos を使ったデバッグログを維持
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, List
import ctypes
from ctypes import wintypes

from .injector_base import ClickBounds, ClickInjector

# --- Win32 定数 ---
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000  # 仮想デスクトップ基準（マルチモニタ/負座標対応）

INPUT_MOUSE = 0

# --- user32 / kernel32 ---
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# ctypes.wintypes に ULONG_PTR が無い環境向けの自前定義
if hasattr(wintypes, "ULONG_PTR"):
    ULONG_PTR = wintypes.ULONG_PTR  # type: ignore[attr-defined]
else:
    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

# --- Win32 構造体 ---
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]

class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("mi", MOUSEINPUT),
    ]

# 関数プロトタイプを明示
# BOOL SetCursorPos(int X, int Y);
user32.SetCursorPos.argtypes = (wintypes.INT, wintypes.INT)
user32.SetCursorPos.restype = wintypes.BOOL
# int GetSystemMetrics(int nIndex);
user32.GetSystemMetrics.argtypes = (wintypes.INT,)
user32.GetSystemMetrics.restype = wintypes.INT
# UINT SendInput(UINT cInputs, LPINPUT pInputs, int cbSize);
LPINPUT = ctypes.POINTER(INPUT)
user32.SendInput.argtypes = (wintypes.UINT, LPINPUT, ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
# BOOL GetCursorPos(LPPOINT);
class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]
user32.GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
user32.GetCursorPos.restype = wintypes.BOOL

def _last_error_msg() -> str:
    err = kernel32.GetLastError()
    if not err:
        return "0"
    buf = ctypes.create_unicode_buffer(512)
    kernel32.FormatMessageW(
        0x00001000,  # FORMAT_MESSAGE_FROM_SYSTEM
        None,
        err,
        0,
        buf,
        len(buf),
        None,
    )
    return f"{err} ({buf.value.strip()})"

def _get_cursor_pos() -> tuple[int, int]:
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


@dataclass
class WinClickInjector(ClickInjector):
    """
    - 許可領域（bounds）外は注入しない。
    - 画面座標 → 0..65535 の絶対座標に変換して SendInput で送出（仮想デスクトップ対応）。
    - click は SetCursorPos→DOWN/UP にして見た目の移動も保証。
    """
    bounds: Optional[ClickBounds] = None

    def __post_init__(self):
        self._vx, self._vy, self._vw, self._vh = self._virtual_screen()

    # --- ClickInjector API ---
    def set_bounds(self, bounds: Optional[ClickBounds]) -> None:
        self.bounds = bounds

    def move(self, x: int, y: int) -> bool:
        if not self._allowed(x, y):
            return False
        ax, ay = self._to_abs(x, y)

        prex, prey = _get_cursor_pos()
        ok = self._send_inputs([self._mk_move(ax, ay)])
        postx, posty = _get_cursor_pos()
        print(f"[Click][win] move pre=({prex},{prey}) post=({postx},{posty}) ok={ok}")
        if not ok:
            # フォールバック：SetCursorPos を使う
            if not user32.SetCursorPos(int(x), int(y)):
                print(f"[Click][win] SetCursorPos failed: {_last_error_msg()}")
                return False
        return True

    def click(self, x: int, y: int) -> bool:
        if not self._allowed(x, y):
            return False
        # 見た目を確実に移動（move の環境依存を回避）
        if not user32.SetCursorPos(int(x), int(y)):
            print(f"[Click][win] SetCursorPos failed: {_last_error_msg()}")
            return False
        # クリックのみ SendInput
        ok = self._send_inputs([self._mk_down(), self._mk_up()])
        if not ok:
            print(f"[Click][win] SendInput DOWN/UP failed: {_last_error_msg()}")
        return ok

    def press(self, ax_id: str) -> bool:
        # 未実装（UIAutomation/UIA で拡張可能）
        return False

    # --- internal helpers ---
    def _allowed(self, x: int, y: int) -> bool:
        return True if self.bounds is None else self.bounds.contains(x, y)

    @staticmethod
    def _virtual_screen() -> tuple[int, int, int, int]:
        vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        return vx, vy, vw, vh

    def _to_abs(self, x: int, y: int) -> tuple[int, int]:
        # 0..65535 正規化（端の丸め対策）
        ax = int(round((x - self._vx) * 65535 / max(self._vw - 1, 1)))
        ay = int(round((y - self._vy) * 65535 / max(self._vh - 1, 1)))
        # クリップ
        ax = 0 if ax < 0 else (65535 if ax > 65535 else ax)
        ay = 0 if ay < 0 else (65535 if ay > 65535 else ay)
        return ax, ay

    @staticmethod
    def _send_inputs(inputs: List[INPUT]) -> bool:
        if not inputs:
            return True
        arr = (INPUT * len(inputs))(*inputs)
        sent = int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))
        if sent != len(inputs):
            print(f"[Click][win] SendInput sent={sent}/{len(inputs)} err={_last_error_msg()}")
            return False
        return True

    @staticmethod
    def _mk_move(ax: int, ay: int) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi = MOUSEINPUT(
            dx=ax,
            dy=ay,
            mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            time=0,
            dwExtraInfo=ULONG_PTR(0),
        )
        return inp

    @staticmethod
    def _mk_down() -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=ULONG_PTR(0))
        return inp

    @staticmethod
    def _mk_up() -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=ULONG_PTR(0))
        return inp
