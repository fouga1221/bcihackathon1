"""
ws_client.py
Overlay（WSサーバ）と Decision サービスのあいだで内部メッセージをやり取りする最小クライアント。

【本修正の要点】
- contextlib の未参照エラー対策として import を追加
- Overlay -> Decision の `active_frequencies` を受信してコールバックで通知
- Decision -> Overlay の `winner` 送信 API を整備（仕様どおりのフィールドのみ）
- ダブル瞬き等によるキャンセル用に `send_cancel()` を追加（仕様どおりの `cancel` メッセージ）
- 受信ループで `heartbeat` を無害に処理（無視 or 将来の利用に備えて保持）
- 型注釈とPEP8順守、未接続時は安全に return
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Awaitable, Callable, Optional

import websockets


class DecisionWSClient:
    """
    非同期WSクライアント。接続後、Overlay からの `active_frequencies` を受け取り、
    周波数セットの更新をコールバックで上位（DecisionEngine 管理側）へ通知する。
    決定時は `winner` を、取消時は `cancel` を Overlay へ送信する。

    仕様（設計書準拠）:
      - 受信: {"type":"active_frequencies","freqs":[...]}
      - 送信: {"type":"winner","freq":..,"confidence":..,"snr_db":..}
              {"type":"cancel","reason":"double-blink"}
      - その他: {"type":"heartbeat","ts":...} は受信しても新規フィールドを追加せず無視
    """

    def __init__(
        self,
        url: str = "ws://127.0.0.1:9414/v1",
        on_active_freqs: Optional[Callable[[list[float]], Awaitable[None]]] = None,
    ) -> None:
        self.url = url
        self.on_active_freqs = on_active_freqs
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._recv_task: Optional[asyncio.Task] = None
        self._last_heartbeat_ts: Optional[int] = None

    # ---- lifecycle ----

    async def connect(self) -> None:
        """Overlay の WS サーバに接続し、受信ループを開始する。"""
        self._ws = await websockets.connect(self.url, ping_interval=None)
        self._recv_task = asyncio.create_task(self._recv_loop())

    async def close(self) -> None:
        """受信ループを停止し、WSをクローズする。"""
        if self._recv_task:
            self._recv_task.cancel()
            with contextlib.suppress(Exception):
                await self._recv_task
            self._recv_task = None
        if self._ws:
            await self._ws.close()
            self._ws = None

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not self._ws.closed  # type: ignore[attr-defined]

    # ---- recv loop ----

    async def _recv_loop(self) -> None:
        assert self._ws is not None
        async for raw in self._ws:
            try:
                data = json.loads(raw)
            except Exception:
                continue

            typ = data.get("type")
            if typ == "active_frequencies":
                freqs = data.get("freqs") or []
                if self.on_active_freqs:
                    # 仕様どおり float 配列にして渡す
                    await self.on_active_freqs([float(f) for f in freqs])
            elif typ == "heartbeat":
                # 新規フィールドは追加せず、最後のTSを保持するのみ（将来の監視用）
                ts = data.get("ts")
                if isinstance(ts, int):
                    self._last_heartbeat_ts = ts
            else:
                # 未使用のメッセージタイプは無視（公開APIの範囲内）
                continue

    # ---- send API ----

    async def send_winner(self, freq: float, confidence: float, snr_db: float) -> None:
        """
        Decision→Overlay: 勝者周波数を通知。
        仕様にしたがい `type/freq/confidence/snr_db` のみ送る（新規フィールドは追加しない）。
        """
        if not self._ws:
            return
        payload = {
            "type": "winner",
            "freq": float(freq),
            "confidence": float(confidence),
            "snr_db": float(snr_db),
        }
        await self._ws.send(json.dumps(payload))

    async def send_cancel(self, reason: str = "double-blink") -> None:
        """
        Decision→Overlay: 取消通知。EOGダブル瞬き検出時などに使用。
        仕様にしたがい `type/cancel` と `reason` のみを送る。
        """
        if not self._ws:
            return
        payload = {"type": "cancel", "reason": str(reason)}
        await self._ws.send(json.dumps(payload))
