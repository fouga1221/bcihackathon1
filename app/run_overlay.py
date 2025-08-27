# overlay/run_overlay.py
"""
run_overlay.py
Qt オーバーレイと WS サーバを起動するエントリポイント。

拡張:
- --preview-hold オプションで「winner プレビューのホールド秒数」を指定可能にした。
  （ws_server.PREVIEW_HOLD_SEC を起動時に上書き）

設計方針:
- PySide6 のGUIはメインスレッド、websocketsサーバは専用スレッドで asyncio ループを回す。
- 公開API（/v1 の既存メッセージ）のみ扱い、プロトコル変更は行わない。
- ログは標準の logging を使用。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import threading
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

from overlay.overlay_window import OverlayWindow
from overlay.ws_server import OverlayWSServer
# 起動時にプレビュー保持時間を差し替えるため、モジュール自体も参照
from overlay import ws_server as ws_srv_mod


log = logging.getLogger(__name__)


class _WSServerThread(threading.Thread):
    """
    asyncio イベントループを専用スレッドで動かし、
    OverlayWSServer.start()/stop() を安全に呼び出す。
    """

    def __init__(self, server: OverlayWSServer) -> None:
        super().__init__(daemon=True)
        self._server = server
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._started = threading.Event()

    def run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.create_task(self._server.start())
        self._started.set()
        self._loop.run_forever()

    def stop(self) -> None:
        if not self._loop:
            return

        async def _shutdown() -> None:
            await self._server.stop()
            self._loop.stop()  # type: ignore[union-attr]

        asyncio.run_coroutine_threadsafe(_shutdown(), self._loop)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="SSVEP Overlay (Qt) + WS server")
    p.add_argument("--host", default="127.0.0.1", help="WS host (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=9414, help="WS port (default: 9414)")
    p.add_argument("--path", default="/v1", help="WS path (default: /v1)")
    p.add_argument("--monitor", type=int, default=0, help="Target monitor index (default: 0)")
    p.add_argument("--refresh", type=float, default=60.0, help="Display refresh Hz (default: 60)")
    # 追加: winner プレビューのホールド秒数
    p.add_argument(
        "--preview-hold",
        type=float,
        default=0.8,
        help="Seconds to hold winner-only overlay before clicking (default: 0.8)",
    )
    # ついでにログ詳細度
    p.add_argument("-v", "--verbose", action="count", default=0, help="Increase verbosity (-v, -vv)")
    return p.parse_args()


def _select_screen_geometry(app: QtWidgets.QApplication, monitor_index: int) -> QtCore.QRect:
    screens = QtGui.QGuiApplication.screens()
    if not screens:
        raise RuntimeError("No screen available.")
    m = max(0, min(monitor_index, len(screens) - 1))
    return screens[m].geometry()


def main() -> None:
    args = _parse_args()
    # logging
    level = logging.WARNING - min(args.verbose, 2) * 10
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log.info("start overlay: host=%s port=%d path=%s monitor=%d refresh=%.1f preview_hold=%.3f",
             args.host, args.port, args.path, args.monitor, args.refresh, args.preview_hold)

    # ---- ws_server のプレビュー保持時間を起動時に上書き ----
    try:
        ws_srv_mod.PREVIEW_HOLD_SEC = float(args.preview_hold)
        log.info("set PREVIEW_HOLD_SEC=%.3f", ws_srv_mod.PREVIEW_HOLD_SEC)
    except Exception:
        log.exception("failed to set PREVIEW_HOLD_SEC (keeping default)")

    # Qt アプリ
    app = QtWidgets.QApplication([])

    # 画面ジオメトリとオーバーレイ生成
    geo = _select_screen_geometry(app, args.monitor)
    overlay = OverlayWindow(geo)
    overlay.set_display_refresh_hz(float(args.refresh))
    overlay.start()

    # WSサーバ起動（別スレッド）
    ws_server = OverlayWSServer(
        overlay=overlay,
        host=args.host,
        port=int(args.port),
        path=args.path,
        on_active_freqs=None,  # 設計仕様のWSブロードキャストで通知する想定
    )
    srv_thread = _WSServerThread(ws_server)
    srv_thread.start()

    # Qt 終了時に WS を止める
    def _on_quit() -> None:
        log.info("Qt quitting; stopping WS server thread")
        srv_thread.stop()

    app.aboutToQuit.connect(_on_quit)  # type: ignore[arg-type]

    app.exec()


if __name__ == "__main__":
    main()
