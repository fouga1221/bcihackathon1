# overlay/overlay_window.py
"""
overlay_window.py
透明・最前面のオーバーレイウィンドウ。受け取ったターゲット形状を描画し、
各ターゲットに割り当てられた周波数のフリッカ（整数フレーム点滅）を行う。

拡張（プレビュー & カラー切替）:
- フリック配色を COLOR_STYLES / COLOR_STYLE_INDEX で切替可能に（定数変更のみで反映）。
- winner 受信後の「プレビュー」表示に対応（内部API）：
  - start_preview(target_id): フリック停止（active_frequencies=[] を通知）、winnerのみ静的表示
  - end_preview(): プレビュー終了（描画は維持しない。通常はその後 clear_targets が呼ばれる）
  - post_start_preview/post_end_preview: GUIスレッド外から安全に呼べるラッパ
  ※WSスキーマ変更なし。クリック注入やN秒待ちは ws_server 側のフローで制御。

座標系（既存仕様を維持）:
- set_targets で受け取る座標は「画面の物理ピクセル(グローバル)」。
  オーバーレイ（＝モニタ矩形）の原点を差し引いて「ウィジェット座標」で保持。
- get_target_center_xy は「ウィジェット座標 → 画面グローバル」へ再変換（モニタ原点を加算）。
"""

from __future__ import annotations

import time
import logging
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple

from PySide6 import QtCore, QtGui, QtWidgets

from .stimulus_renderer import FlickerEngine
from .frequency_allocator import allocate_frequencies
from .telemetry_panel import TelemetryPanel

logger = logging.getLogger(__name__)

# =========================
#  フリック配色のプリセット
#  （必要に応じて色を追加）
# =========================
COLOR_STYLES: list[dict] = [
    # 0: Teal（従来デフォルトに近い）
    {"name": "teal", "outline": (0, 209, 178, 220), "on": (0, 209, 178, 120), "off": (0, 0, 0, 10),
     "preview_outline": (0, 209, 178, 255), "preview_fill": (0, 209, 178, 80)},
    # 1: Amber（暖色・目立ちやすい）
    {"name": "amber", "outline": (255, 179, 0, 220), "on": (255, 179, 0, 120), "off": (0, 0, 0, 10),
     "preview_outline": (255, 179, 0, 255), "preview_fill": (255, 179, 0, 70)},
    # 2: Sky（落ち着いた青系）
    {"name": "sky", "outline": (64, 160, 255, 220), "on": (64, 160, 255, 120), "off": (0, 0, 0, 10),
     "preview_outline": (64, 160, 255, 255), "preview_fill": (64, 160, 255, 70)},
    # 3: Pink（高彩度・アクセント）
    {"name": "pink", "outline": (236, 64, 122, 220), "on": (236, 64, 122, 120), "off": (0, 0, 0, 10),
     "preview_outline": (236, 64, 122, 255), "preview_fill": (236, 64, 122, 70)},
    # 4: Lime（黄緑・視認性重視）
    {"name": "lime", "outline": (174, 214, 0, 220), "on": (174, 214, 0, 120), "off": (0, 0, 0, 10),
     "preview_outline": (174, 214, 0, 255), "preview_fill": (174, 214, 0, 70)},
]
# ここを変更するとフリック色が切り替わります（0..len(COLOR_STYLES)-1）
COLOR_STYLE_INDEX: int = 1


TargetShape = Literal["rect", "rounded", "circle", "polygon"]


@dataclass
class TargetDef:
    target_id: str
    shape: TargetShape
    rect: Optional[QtCore.QRect] = None                 # rect/rounded（※ウィジェット座標で保持）
    radius: int = 0                                     # rounded
    circle: Optional[Tuple[int, int, int]] = None       # (cx, cy, r)（※ウィジェット座標で保持）
    polygon: Optional[List[QtCore.QPoint]] = None       # polygon（※ウィジェット座標で保持）


class OverlayWindow(QtWidgets.QWidget):
    """
    DecisionSvcからのwinnerに応じて確定リングを描く。
    TelemetryPanelで動作指標を同時表示する。
    """
    # 外部通知（WSサーバが受けて decision をブロードキャスト）
    decisionRaised = QtCore.Signal(str, float, float, int)  # target_id, freq, confidence, rt_ms
    # 他スレッド→GUIスレッド に安全に渡すためのSignal（QueuedConnection）
    applyTargetsRequested = QtCore.Signal(dict)
    clearTargetsRequested = QtCore.Signal()
    winnerRequested = QtCore.Signal(float, float, float)
    # プレビュー制御（WSサーバ→GUI）
    startPreviewRequested = QtCore.Signal(str)   # target_id
    endPreviewRequested = QtCore.Signal()
    # active_frequencies の確定通知（WSサーバへ伝える用）
    activeFrequenciesChanged = QtCore.Signal(list)

    def __init__(self, monitor_geometry: QtCore.QRect, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        # Window attributes
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.setWindowFlags(
            QtCore.Qt.FramelessWindowHint
            | QtCore.Qt.WindowStaysOnTopHint
            | QtCore.Qt.Tool
        )
        # オーバーレイは「モニタ矩形」にピッタリ置く（原点＝モニタ左上）
        self.setGeometry(monitor_geometry)

        # Telemetry panel (optional floating window)
        self._telemetry = TelemetryPanel()
        self._telemetry.move(monitor_geometry.left() + 20, monitor_geometry.top() + 20)
        self._telemetry.show()

        # 60 FPS timer (default)
        self._refresh_hz = 60.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(int(1000.0 / self._refresh_hz))
        self._timer.timeout.connect(self._on_tick)

        self._frame_index = 0
        self._mode: Literal["live", "sim"] = "live"

        # Targets and frequency assignment
        self._targets: Dict[str, TargetDef] = {}
        self._assignment: Dict[str, float] = {}  # target_id -> freq
        self._flicker = FlickerEngine([])

        # Last decision / timing
        self._last_decision_ts: Optional[float] = None   # 決定が来た「絶対時刻」（monotonic）
        self._last_decision_tid: Optional[str] = None
        self._targets_set_ts: Optional[float] = None     # set_targets 完了の基準（monotonic）
        self.last_rt_ms: int = 0                         # 公開用の反応時間[ms]

        # プレビュー状態
        self._preview_active: bool = False
        self._preview_tid: Optional[str] = None
        self._preview_saved_freqs: Optional[List[float]] = None

        # Style（定数で選択された配色を適用）
        self._pen_outline: QtGui.QPen
        self._brush_on: QtGui.QBrush
        self._brush_off: QtGui.QBrush
        self._preview_pen: QtGui.QPen
        self._preview_brush: QtGui.QBrush
        self._apply_color_style(COLOR_STYLE_INDEX)

        # ---- クロススレッド安全化：WS受信スレッド → GUI スレッド ----
        self.applyTargetsRequested.connect(self.set_targets_from_message, QtCore.Qt.QueuedConnection)
        self.clearTargetsRequested.connect(self.clear_targets, QtCore.Qt.QueuedConnection)
        self.winnerRequested.connect(self.on_winner_from_decision, QtCore.Qt.QueuedConnection)
        self.startPreviewRequested.connect(self.start_preview, QtCore.Qt.QueuedConnection)
        self.endPreviewRequested.connect(self.end_preview, QtCore.Qt.QueuedConnection)

    # ---- Public control methods (called from WS server) ----

    def start(self) -> None:
        self.show()
        self._timer.start()
        self._targets.clear()
        self._assignment.clear()
        self._flicker.set_frequencies([])
        self._telemetry.set_active_frequencies([])
        self._telemetry.set_assignment({})

        # タイミング系のリセット（リング/RTも消す）
        self._targets_set_ts = None
        self._last_decision_ts = None
        self._last_decision_tid = None
        self.last_rt_ms = 0
        # プレビュー解除
        self._preview_active = False
        self._preview_tid = None
        self._preview_saved_freqs = None

        self.update()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def set_mode(self, mode: Literal["live", "sim"]) -> None:
        self._mode = mode
        self._telemetry.set_mode(mode)

    def set_display_refresh_hz(self, hz: float) -> None:
        """将来120Hzなどに切り替えるときに使用。"""
        hz = max(10.0, float(hz))
        self._refresh_hz = hz
        self._timer.setInterval(int(1000.0 / self._refresh_hz))
        self._telemetry.set_display_refresh_hz(hz)

    def clear_targets(self) -> None:
        """全ターゲットの消去。active_frequencies=[] を通知して Decision 側を停止させる。"""
        self._targets.clear()
        self._assignment.clear()
        self._flicker.set_frequencies([])
        self._telemetry.set_active_frequencies([])
        self._telemetry.set_assignment({})
        # タイミング系のリセット（リング/RTも消す）
        self._targets_set_ts = None
        self._last_decision_ts = None
        self._last_decision_tid = None
        self.last_rt_ms = 0
        # プレビュー解除
        self._preview_active = False
        self._preview_tid = None
        self._preview_saved_freqs = None
        # DecisionSvc へ空freqを通知（仕様：clearでフリック停止）
        try:
            self.activeFrequenciesChanged.emit([])
        except Exception:
            pass
        self.update()

    def set_targets_from_message(self, msg: dict) -> List[float]:
        """
        set_targets JSONからターゲット群を構築し、周波数割当を行う。
        受け取る rect/circle/polygon は「画面の物理ピクセル（グローバル座標）」前提。
        描画のため、オーバーレイウィンドウの原点（＝self.geometry().topLeft）を差し引いて
        「ウィジェット座標」に正規化して保持する。
        返り値: アクティブ周波数のリスト（DecisionSvcへ伝搬用）
        """
        # オーバーレイウィンドウのグローバル原点（＝モニタ左上）
        geo = self.geometry()
        ox, oy = int(geo.x()), int(geo.y())

        # プレビュー解除（新しい set_targets 開始時）
        self._preview_active = False
        self._preview_tid = None
        self._preview_saved_freqs = None

        # Targets
        self._targets.clear()
        targets = msg.get("targets") or []
        for t in targets:
            tid = str(t.get("id"))
            shape = t.get("shape")
            if shape not in ("rect", "rounded", "circle", "polygon"):
                continue
            td = TargetDef(target_id=tid, shape=shape)
            if shape in ("rect", "rounded"):
                r = t.get("rect") or {}
                # グローバル→ウィジェット座標へ平行移動
                x = int(r.get("x", 0)) - ox
                y = int(r.get("y", 0)) - oy
                w = int(r.get("w", 0))
                h = int(r.get("h", 0))
                td.rect = QtCore.QRect(x, y, w, h)
                if shape == "rounded":
                    td.radius = int(t.get("radius", 8))
            elif shape == "circle":
                c = t.get("circle") or {}
                cx = int(c.get("cx", 0)) - ox
                cy = int(c.get("cy", 0)) - oy
                r = int(c.get("r", 0))
                td.circle = (cx, cy, r)
            elif shape == "polygon":
                pts = []
                for p in t.get("polygon") or []:
                    px = int(p.get("x", 0)) - ox
                    py = int(p.get("y", 0)) - oy
                    pts.append(QtCore.QPoint(px, py))
                td.polygon = pts
            self._targets[tid] = td

        # Frequency assignment
        requested_freqs = msg.get("frequencies")
        self._assignment = allocate_frequencies(list(self._targets.keys()), requested_freqs)
        self._flicker.set_frequencies(list(self._assignment.values()))

        # Telemetry update
        self._telemetry.set_active_frequencies(self._flicker.active_frequencies())
        self._telemetry.set_assignment(self._assignment)

        # タイミング初期化（この時点をRT計測の基準にする）
        self._targets_set_ts = time.monotonic()
        self.last_rt_ms = 0
        self._last_decision_ts = None
        self._last_decision_tid = None

        self.update()
        freqs = self._flicker.active_frequencies()
        try:
            logger.info(
                "[Overlay] set_targets: targets=%d freqs=%s monitor_origin=(%d,%d)",
                len(self._targets), freqs, ox, oy
            )
        except Exception:
            pass
        # WSサーバへ通知（active_frequencies ブロードキャストのトリガ）
        self.activeFrequenciesChanged.emit(freqs)

        return freqs

    def on_winner_from_decision(self, freq_hz: float, confidence: float, snr_db: float) -> Optional[str]:
        """
        DecisionSvc→Overlay の winner 通知経路。
        freq に対応する target_id を解決して confirm-ring を描画し、decisionRaised を発火。
        ここで last_rt_ms を set_targets からの経過で算出する。
        ※ プレビュー制御は ws_server 側で post_start_preview/post_end_preview を用いて行う。
        """
        target_id = self._target_id_for_freq(freq_hz)

        # 反応時間(ms)の計算（monotonic基準）
        now = time.monotonic()
        t0 = self._targets_set_ts if self._targets_set_ts is not None else now
        self.last_rt_ms = int(max(0.0, (now - t0) * 1000.0))

        # 決定の可視化用タイムスタンプ（フェードに使用）
        self._last_decision_ts = now
        self._last_decision_tid = target_id

        # テレメトリ更新
        self._telemetry.set_winner(freq_hz, confidence, snr_db)

        if target_id is not None:
            # 見栄え/外部通知用の signal（WSサーバが decision をブロードキャスト）
            self.decisionRaised.emit(target_id, freq_hz, confidence, self.last_rt_ms)
            self.update()
        return target_id

    def active_frequencies(self) -> List[float]:
        return self._flicker.active_frequencies()

    # ---- Preview control (GUI thread) ----

    def start_preview(self, target_id: str) -> None:
        """winner のみ静的表示に切り替え、Decision 側の検出も止める（active_frequencies=[] を配信）。"""
        if target_id not in self._targets:
            logger.warning("start_preview: unknown target_id=%s", target_id)
            return
        if self._preview_active and self._preview_tid == target_id:
            # すでに同一ターゲットをプレビュー中
            return

        # 現在の flicker を停止（復帰不要の想定。通常はこの後 clear_targets）
        self._preview_saved_freqs = self._flicker.active_frequencies()
        self._flicker.set_frequencies([])
        try:
            self.activeFrequenciesChanged.emit([])  # Decision エンジン停止
        except Exception:
            pass

        self._preview_tid = target_id
        self._preview_active = True
        self._last_decision_ts = None  # リング表示は止める
        logger.info("preview start: target_id=%s", target_id)
        self.update()

    def end_preview(self) -> None:
        """プレビュー終了（描画上 winner-only を解除）。通常はこの後 clear_targets が来る。"""
        if not self._preview_active:
            return
        logger.info("preview end: target_id=%s", self._preview_tid)
        self._preview_active = False
        self._preview_tid = None
        # flicker は自動再開しない（clear_targets まで静止のまま）
        self.update()

    # ---- Internal helpers ----

    def _apply_color_style(self, idx: int) -> None:
        """COLOR_STYLES の指定インデックスからペン/ブラシを構築して適用。範囲外なら0を使用。"""
        if not (0 <= idx < len(COLOR_STYLES)):
            idx = 0
        style = COLOR_STYLES[idx]
        r_o, g_o, b_o, a_o = style["outline"]
        r_on, g_on, b_on, a_on = style["on"]
        r_off, g_off, b_off, a_off = style["off"]
        r_po, g_po, b_po, a_po = style.get("preview_outline", style["outline"])
        r_pf, g_pf, b_pf, a_pf = style.get("preview_fill", style["on"])

        self._pen_outline = QtGui.QPen(QtGui.QColor(r_o, g_o, b_o, a_o), 2.0)
        self._brush_on = QtGui.QBrush(QtGui.QColor(r_on, g_on, b_on, a_on))
        self._brush_off = QtGui.QBrush(QtGui.QColor(r_off, g_off, b_off, a_off))
        self._preview_pen = QtGui.QPen(QtGui.QColor(r_po, g_po, b_po, a_po), 3.0)
        self._preview_brush = QtGui.QBrush(QtGui.QColor(r_pf, g_pf, b_pf, a_pf))

        try:
            logger.info("Overlay color style: #%d (%s)", idx, style.get("name", "?"))
        except Exception:
            pass

    def _target_id_for_freq(self, freq_hz: float) -> Optional[str]:
        for tid, f in self._assignment.items():
            if abs(f - freq_hz) < 1e-6:
                return tid
        return None

    # --- Center helpers (GUIスレッド専用) ---
    def get_target_center_point(self, target_id: str) -> Optional[QtCore.QPoint]:
        """ターゲットの幾何から中心点(QPoint, ※ウィジェット座標)を返す。"""
        td = self._targets.get(target_id)
        if not td:
            return None
        if td.rect is not None:
            return td.rect.center()
        if td.circle is not None:
            return QtCore.QPoint(td.circle[0], td.circle[1])
        if td.polygon:
            xs = sum(p.x() for p in td.polygon) / len(td.polygon)
            ys = sum(p.y() for p in td.polygon) / len(td.polygon)
            return QtCore.QPoint(int(xs), int(ys))
        return None

    def get_target_center_xy(self, target_id: str) -> Optional[Tuple[int, int]]:
        """
        中心点を (x, y) で返す。
        戻り値は「物理ピクセルのグローバル座標」。
        ウィジェット中心（ローカル）＋ オーバーレイウィンドウの幾何（モニタ原点）で再変換。
        """
        pt = self.get_target_center_point(target_id)
        if pt is None:
            return None

        geo = self.geometry()  # グローバル（モニタ原点）
        gx = int(geo.x() + pt.x())
        gy = int(geo.y() + pt.y())
        return gx, gy

    def _on_tick(self) -> None:
        self._frame_index += 1
        self.update()

    # ---- Painting ----

    def paintEvent(self, ev: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHints(QtGui.QPainter.Antialiasing, True)

        if self._preview_active and self._preview_tid:
            # winner のみ静的表示（フリック無効）
            td = self._targets.get(self._preview_tid)
            if td:
                painter.setPen(self._preview_pen)
                painter.setBrush(self._preview_brush)
                if td.shape in ("rect", "rounded") and td.rect is not None:
                    if td.shape == "rounded":
                        painter.drawRoundedRect(td.rect, td.radius, td.radius)
                    else:
                        painter.drawRect(td.rect)
                elif td.shape == "circle" and td.circle is not None:
                    cx, cy, r = td.circle
                    painter.drawEllipse(QtCore.QPoint(cx, cy), r, r)
                elif td.shape == "polygon" and td.polygon:
                    poly = QtGui.QPolygon(td.polygon)
                    painter.drawPolygon(poly)
            # プレビュー中は confirm-ring も表示しない
            painter.end()
            return

        # 通常のフリック描画
        for tid, td in self._targets.items():
            freq = self._assignment.get(tid)
            on = False
            if freq is not None:
                on = self._flicker.is_on(freq, self._frame_index)

            painter.setPen(self._pen_outline)
            painter.setBrush(self._brush_on if on else self._brush_off)

            if td.shape in ("rect", "rounded") and td.rect is not None:
                if td.shape == "rounded":
                    painter.drawRoundedRect(td.rect, td.radius, td.radius)
                else:
                    painter.drawRect(td.rect)
            elif td.shape == "circle" and td.circle is not None:
                cx, cy, r = td.circle
                painter.drawEllipse(QtCore.QPoint(cx, cy), r, r)
            elif td.shape == "polygon" and td.polygon:
                poly = QtGui.QPolygon(td.polygon)
                painter.drawPolygon(poly)

        # Confirm ring for the last decided target (fade 0.6s) ※色は固定（視認性重視）
        if self._last_decision_ts and self._last_decision_tid:
            t = time.monotonic() - self._last_decision_ts
            if 0.0 <= t <= 0.6:
                alpha = int(180 * (1.0 - t / 0.6))
                pen = QtGui.QPen(QtGui.QColor(255, 179, 0, alpha), 3.0)
                painter.setPen(pen)
                painter.setBrush(QtCore.Qt.NoBrush)

                td = self._targets.get(self._last_decision_tid)
                if td:
                    center = None
                    if td.rect is not None:
                        center = td.rect.center()
                    elif td.circle is not None:
                        center = QtCore.QPoint(td.circle[0], td.circle[1])
                    elif td.polygon:
                        xs = sum(p.x() for p in td.polygon) / len(td.polygon)
                        ys = sum(p.y() for p in td.polygon) / len(td.polygon)
                        center = QtCore.QPoint(int(xs), int(ys))
                    if center:
                        painter.drawEllipse(center, 18, 18)
            else:
                self._last_decision_ts = None
                self._last_decision_tid = None

        painter.end()

    # ---- 他スレッドから安全に呼べるポスト系 ----
    def post_set_targets(self, msg: dict) -> None:
        """WS受信スレッドなど、UI以外のスレッドから呼ぶ。"""
        self.applyTargetsRequested.emit(dict(msg))

    def post_clear_targets(self) -> None:
        """WS受信スレッドなど、UI以外のスレッドから呼ぶ。"""
        self.clearTargetsRequested.emit()

    def post_winner(self, freq_hz: float, confidence: float, snr_db: float) -> None:
        """WS受信スレッドなど、UI以外のスレッドから呼ぶ。"""
        self.winnerRequested.emit(float(freq_hz), float(confidence), float(snr_db))

    def post_start_preview(self, target_id: str) -> None:
        """WS受信スレッドなど、UI以外のスレッドから呼ぶ（プレビュー開始）。"""
        self.startPreviewRequested.emit(str(target_id))

    def post_end_preview(self) -> None:
        """WS受信スレッドなど、UI以外のスレッドから呼ぶ（プレビュー終了）。"""
        self.endPreviewRequested.emit()
