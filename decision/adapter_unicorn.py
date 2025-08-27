"""
adapter_unicorn.py
g.tec Unicorn の Python API (UnicornPy) を用いた最小アダプタ。
DLL/モジュールの探索パスを追加してから import する。
"""

from __future__ import annotations

import os
import sys
import time
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, List, Optional

import numpy as np

from .device_adapter_base import EEGDeviceAdapter, EEGFrame


def _prepare_unicorn_paths() -> Path:
    """
    sdk/unicorn/Lib を見つけて
      - Windows: DLL検索パスに追加（os.add_dll_directory）
      - どのOSでも: sys.path に追加（UnicornPy.pyd/py をそこから import できるように）
    を行う。存在しなければパスを返すだけ。
    """
    root = Path(__file__).resolve().parents[1]  # プロジェクトルート想定
    lib_dir = root / "sdk" / "unicorn" / "Lib"
    if lib_dir.exists():
        # モジュール検索
        if str(lib_dir) not in sys.path:
            sys.path.insert(0, str(lib_dir))
        # DLL検索（Windowsのみ有効）
        if sys.platform.startswith("win"):
            try:
                os.add_dll_directory(str(lib_dir))
            except Exception:
                # 旧Pythonでも壊れはしないので握りつぶす
                pass
    return lib_dir


def _import_unicornpy():
    """
    UnicornPy をインポートし、分かりやすい例外メッセージを付与する。
    """
    lib_dir = _prepare_unicorn_paths()
    try:
        import UnicornPy  # type: ignore
        return UnicornPy
    except ModuleNotFoundError as e:
        raise ModuleNotFoundError(
            "UnicornPy モジュールが見つかりません。次のいずれかを実施してください：\n"
            "  1) ベンダ提供の UnicornPy wheel をインストール:  pip install <path>/UnicornPy-*-cp311-*-win_amd64.whl\n"
            f"  2) UnicornPy.pyd/UnicornPy.py を {lib_dir} に置き、同ディレクトリを保持\n"
            "現在の sys.path: " + repr(sys.path[:5]) + " ..."
        ) from e
    except ImportError as e:
        raise ImportError(
            "UnicornPy のロードに失敗しました（依存DLL未解決の可能性）。\n"
            f"  - DLL 置き場: {lib_dir}\n"
            "  - Windows の場合: Visual C++ 再頒布可能パッケージ(2015–2022 x64)の導入、\n"
            "    さらに Unicorn.dll 等が上記フォルダに存在するか確認してください。\n"
            "  - Python/OS のビット数と UnicornPy ビルドが一致しているか（例: Python 3.11 x64）。"
        ) from e


# ここで確実に import
UnicornPy = _import_unicornpy()  # noqa: N816  大文字名はベンダモジュール


@dataclass
class UnicornConfig:
    serial: Optional[str] = None          # 指定無なら最初の1台
    frames_per_read: int = 8              # GetData の FrameLength
    testsignal: bool = False              # 内蔵テスト信号の有無


class UnicornAdapter(EEGDeviceAdapter):
    """
    - GetData(frames, bytearray, nbytes) を別スレッドで連続呼び出し
    - numpy.float32 に変換し (ch, frames) に整形して read() で返す
    """

    def __init__(self, cfg: UnicornConfig = UnicornConfig()) -> None:
        self.cfg = cfg
        self._dev: Optional[UnicornPy.Unicorn] = None
        self._stop = threading.Event()
        self._queue: List[EEGFrame] = []
        self._lock = threading.Lock()
        self._ch_count = 0
        self._fs = float(UnicornPy.SamplingRate)
        self._ch_names: List[str] = []

    # ---- life cycle ----

    def start(self) -> None:
        if self._dev is None:
            self._connect()
        self._dev.StartAcquisition(bool(self.cfg.testsignal))
        self._stop.clear()
        threading.Thread(target=self._acquire_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        time.sleep(0.05)
        try:
            if self._dev is not None:
                self._dev.StopAcquisition()
        finally:
            self._dev = None

    def read(self) -> Iterator[EEGFrame]:
        while not self._stop.is_set():
            item: Optional[EEGFrame] = None
            with self._lock:
                if self._queue:
                    item = self._queue.pop(0)
            if item is None:
                time.sleep(0.001)
                continue
            yield item

    # ---- internal ----

    def _connect(self) -> None:
        devs = UnicornPy.GetAvailableDevices(True)
        if not devs:
            raise RuntimeError("No Unicorn device available. Pair first.")
        serial = self.cfg.serial or devs[0]
        self._dev = UnicornPy.Unicorn(serial)
        self._ch_count = int(self._dev.GetNumberOfAcquiredChannels())
        try:
            _conf = self._dev.GetConfiguration()
            self._ch_names = [f"Ch{i+1}" for i in range(self._ch_count)]
        except Exception:
            self._ch_names = [f"Ch{i+1}" for i in range(self._ch_count)]

    def _acquire_loop(self) -> None:
        frames = max(1, int(self.cfg.frames_per_read))
        nchan = self._ch_count
        buf_nbytes = frames * nchan * 4  # float32
        recv = bytearray(buf_nbytes)

        try:
            while not self._stop.is_set():
                t0 = time.monotonic()
                self._dev.GetData(frames, recv, buf_nbytes)
                arr = np.frombuffer(recv, dtype=np.float32, count=frames * nchan)
                arr = arr.reshape(frames, nchan).T.copy()
                frame = EEGFrame(ts=t0, data=arr, fs=self._fs, ch_names=self._ch_names)
                with self._lock:
                    self._queue.append(frame)
        except UnicornPy.DeviceException:
            pass
        except Exception:
            pass
