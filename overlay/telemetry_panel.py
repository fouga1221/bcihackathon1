"""
telemetry_panel.py
アクティブ周波数・ターゲット割当・winner/信頼度に加え、
デバイス情報（fs, frames_per_read）と表示リフレッシュHzを簡易表示するパネル。
"""

from __future__ import annotations

from typing import Dict, List, Optional

from PySide6 import QtCore, QtGui, QtWidgets


class TelemetryPanel(QtWidgets.QWidget):
    winnerUpdated = QtCore.Signal(float, float, float)  # freq, confidence, snr_db

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("SSVEP Telemetry")
        self.resize(360, 320)

        # Labels
        self._lbl_mode = QtWidgets.QLabel("Mode: live", self)
        self._lbl_active = QtWidgets.QLabel("Active freqs: -", self)
        self._lbl_dev = QtWidgets.QLabel("Device: fs=- Hz, frames/read=-", self)
        self._lbl_disp = QtWidgets.QLabel("Display: 60 Hz", self)

        # Assignment table
        self._tbl_assign = QtWidgets.QTableWidget(self)
        self._tbl_assign.setColumnCount(2)
        self._tbl_assign.setHorizontalHeaderLabels(["Target ID", "Freq (Hz)"])
        self._tbl_assign.horizontalHeader().setStretchLastSection(True)
        self._tbl_assign.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self._tbl_assign.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self._tbl_assign.verticalHeader().setVisible(False)

        # Winner and confidence
        self._lbl_winner = QtWidgets.QLabel("Winner: -", self)
        self._bar_conf = QtWidgets.QProgressBar(self)
        self._bar_conf.setRange(0, 100)
        self._lbl_snr = QtWidgets.QLabel("SNR: - dB", self)

        # Layout
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self._lbl_mode)
        lay.addWidget(self._lbl_active)
        lay.addWidget(self._lbl_dev)
        lay.addWidget(self._lbl_disp)
        lay.addWidget(self._tbl_assign)
        lay.addWidget(self._lbl_winner)
        lay.addWidget(self._bar_conf)
        lay.addWidget(self._lbl_snr)

        # Internal state
        self._active_freqs: List[float] = []
        self._assign: Dict[str, float] = {}
        self._fs: Optional[float] = None
        self._frames_read: Optional[int] = None
        self._refresh_hz: Optional[float] = 60.0

    # --- Public slots called from overlay/server ---

    @QtCore.Slot(str)
    def set_mode(self, mode: str) -> None:
        self._lbl_mode.setText(f"Mode: {mode}")

    @QtCore.Slot(list)
    def set_active_frequencies(self, freqs: List[float]) -> None:
        self._active_freqs = list(freqs)
        self._lbl_active.setText(
            "Active freqs: " + (", ".join(f"{f:g}" for f in self._active_freqs) if self._active_freqs else "-")
        )

    @QtCore.Slot(dict)
    def set_assignment(self, assignment: Dict[str, float]) -> None:
        self._assign = dict(assignment)
        self._tbl_assign.setRowCount(len(self._assign))
        for r, (tid, f) in enumerate(self._assign.items()):
            self._tbl_assign.setItem(r, 0, QtWidgets.QTableWidgetItem(tid))
            self._tbl_assign.setItem(r, 1, QtWidgets.QTableWidgetItem(f"{f:g}"))

    @QtCore.Slot(float, float, float)
    def set_winner(self, freq_hz: float, confidence: float, snr_db: float) -> None:
        self._lbl_winner.setText(f"Winner: {freq_hz:g} Hz")
        self._bar_conf.setValue(int(max(0.0, min(1.0, confidence)) * 100))
        self._lbl_snr.setText(f"SNR: {snr_db:.1f} dB")
        self.winnerUpdated.emit(freq_hz, confidence, snr_db)

    @QtCore.Slot(float, int)
    def set_device_info(self, fs_hz: float, frames_per_read: int) -> None:
        self._fs = fs_hz
        self._frames_read = frames_per_read
        self._lbl_dev.setText(f"Device: fs={fs_hz:g} Hz, frames/read={frames_per_read}")

    @QtCore.Slot(float)
    def set_display_refresh_hz(self, hz: float) -> None:
        self._refresh_hz = hz
        self._lbl_disp.setText(f"Display: {hz:g} Hz")
