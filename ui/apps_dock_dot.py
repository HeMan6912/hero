"""Minimal bottom-left live running apps dot and quick switcher popup."""

from __future__ import annotations

import math

from PyQt6.QtCore import QEvent, QPoint, QPointF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QFontMetrics, QGuiApplication, QPainter, QRadialGradient
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


class RunningAppsPopup(QWidget):
    """Floating glass popup listing live running apps and active-command prep."""

    app_selected = pyqtSignal(int)
    ask_for_app_requested = pyqtSignal(int)
    closed = pyqtSignal()

    def __init__(self, dot_hit_test=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._apps: list[dict] = []
        self._last_apps_sig: tuple | None = None
        self._dot_hit_test = dot_hit_test
        self.setWindowTitle("Hero Running Apps")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(276)
        self.installEventFilter(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._card = QFrame()
        self._card.setObjectName("appsPopupCard")
        self._card.setStyleSheet(
            "QFrame#appsPopupCard { background: rgba(9, 11, 18, 244); border: none; border-radius: 14px; }"
        )
        outer.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        title = QLabel("Running Apps")
        title.setStyleSheet("color: #eaf0ff; font-size: 12px; font-weight: 600;")
        hdr.addWidget(title)
        self._count_lbl = QLabel("0 live")
        self._count_lbl.setStyleSheet("color: rgba(125, 207, 255, 0.78); font-size: 10px; font-weight: 600;")
        hdr.addWidget(self._count_lbl)
        hdr.addStretch(1)
        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: rgba(200,210,240,0.55); border: none; border-radius: 10px; font-size: 14px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.08); color: #ffffff; }"
        )
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self._prep_lbl = QLabel("No active desktop app detected")
        self._prep_lbl.setStyleSheet("color: rgba(158, 206, 106, 0.85); font-size: 10px;")
        root.addWidget(self._prep_lbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { background: transparent; width: 4px; }"
            "QScrollBar::handle:vertical { background: rgba(125,207,255,0.28); border-radius: 2px; }"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
        self._list_widget = QWidget()
        self._list_widget.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 2, 0)
        self._list_layout.setSpacing(4)
        self._list_layout.addStretch(1)
        self._scroll.setWidget(self._list_widget)
        root.addWidget(self._scroll)

    def set_apps(self, apps: list[dict]) -> None:
        self._apps = list(apps or [])
        sig = tuple(
            (int(a.get("hwnd") or 0), str(a.get("title") or ""), bool(a.get("is_active")))
            for a in self._apps
        )
        if sig == self._last_apps_sig and self._list_layout.count() > 1:
            return
        self._last_apps_sig = sig
        while self._list_layout.count() > 1:
            it = self._list_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        self._count_lbl.setText(f"{len(self._apps)} live")
        active = next((a for a in self._apps if a.get("is_active")), self._apps[0] if self._apps else None)
        if active:
            short_act = str(active.get("name") or "App")
            if len(short_act) > 16:
                short_act = short_act[:15].rstrip() + "…"
            self._prep_lbl.setText(f"Prepared for {short_act} ({active.get('category', 'app')})")
        else:
            self._prep_lbl.setText("No open apps detected")

        if not self._apps:
            empty = QLabel("No desktop windows open.")
            empty.setStyleSheet("color: rgba(180,192,224,0.55); font-size: 11px; padding: 14px 4px;")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._list_layout.insertWidget(0, empty)
            self._scroll.setFixedHeight(54)
            self.adjustSize()
            return

        for app in self._apps:
            hwnd = int(app.get("hwnd") or 0)
            name = str(app.get("name") or "App")
            title = str(app.get("title") or "")
            is_act = bool(app.get("is_active"))

            row_frame = QFrame()
            bg = "rgba(158, 206, 106, 0.12)" if is_act else "rgba(255, 255, 255, 0.03)"
            row_frame.setStyleSheet(
                f"QFrame {{ background: {bg}; border: none; border-radius: 9px; }}"
                "QFrame:hover { background: rgba(122, 162, 247, 0.14); }"
            )
            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(8, 5, 6, 5)
            rl.setSpacing(6)

            dot = QLabel("●")
            dot.setStyleSheet(
                f"color: {'#9ece6a' if is_act else '#7dcfff'}; font-size: 9px; background: transparent;"
            )
            rl.addWidget(dot)

            short_name = name if len(name) <= 18 else (name[:17].rstrip() + "…")
            info_btn = QPushButton("")
            fm = QFontMetrics(info_btn.font())
            el_name = fm.elidedText(short_name, Qt.TextElideMode.ElideRight, 168)
            el_title = fm.elidedText(title, Qt.TextElideMode.ElideRight, 168) if title else ""
            info_btn.setText(f"{el_name}\n{el_title}" if el_title else el_name)
            info_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            info_btn.setToolTip(f"Switch to {name} and target commands here")
            info_btn.setStyleSheet(
                "QPushButton { text-align: left; background: transparent; border: none;"
                " color: #e4ecff; font-size: 11px; padding: 0; }"
                "QPushButton:hover { color: #ffffff; }"
            )
            info_btn.clicked.connect(lambda _=False, h=hwnd: self._select(h))
            rl.addWidget(info_btn, 1)

            ask_btn = QPushButton("Ask")
            ask_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            ask_btn.setToolTip(f"Prepare Hero for {name} and open chat")
            ask_btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,0.07); color: #cde2ff; border: none;"
                " border-radius: 6px; padding: 3px 8px; font-size: 10px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(125,207,255,0.28); color: #ffffff; }"
            )
            ask_btn.clicked.connect(lambda _=False, h=hwnd: self._ask(h))
            rl.addWidget(ask_btn)

            self._list_layout.insertWidget(self._list_layout.count() - 1, row_frame)

        visible_rows = min(len(self._apps), 6)
        self._scroll.setFixedHeight(max(52, visible_rows * 44))
        self.adjustSize()

    def _select(self, hwnd: int) -> None:
        self.hide()
        self.app_selected.emit(hwnd)

    def _ask(self, hwnd: int) -> None:
        self.hide()
        self.ask_for_app_requested.emit(hwnd)

    def eventFilter(self, obj, event) -> bool:
        if obj is self and event.type() == QEvent.Type.WindowDeactivate:
            if callable(self._dot_hit_test) and self._dot_hit_test():
                return super().eventFilter(obj, event)
            self.hide()
        return super().eventFilter(obj, event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.closed.emit()


class LiveAppsDot(QWidget):
    """Minimal glowing live dot in the bottom-left screen corner that pops up running apps."""

    app_selected = pyqtSignal(int)
    ask_for_app_requested = pyqtSignal(int)
    refresh_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._apps: list[dict] = []
        self._phase = 0.0
        self._hover = False
        self.setFixedSize(26, 26)
        self.setWindowTitle("Hero Running Apps Dot")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Running apps · Click to view & prepare Hero")

        self.popup = RunningAppsPopup(dot_hit_test=self._is_cursor_inside)
        self.popup.app_selected.connect(self.app_selected.emit)
        self.popup.ask_for_app_requested.connect(self.ask_for_app_requested.emit)
        self.popup.closed.connect(self.update)

        self._timer = QTimer(self)
        self._timer.setInterval(85)
        self._timer.timeout.connect(self._tick)
        self.snap_bottom_left()

    def _is_cursor_inside(self) -> bool:
        return self.isVisible() and self.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos())

    def snap_bottom_left(self) -> None:
        scr = QGuiApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.availableGeometry()
        self.move(geo.left() + 14, geo.bottom() - self.height() - 14)

    def set_apps(self, apps: list[dict]) -> None:
        self._apps = list(apps or [])
        active = next((a for a in self._apps if a.get("is_active")), self._apps[0] if self._apps else None)
        if active:
            self.setToolTip(
                f"Live: {active.get('name')} ({len(self._apps)} running) · Click to view"
            )
        else:
            self.setToolTip("No active apps · Click to inspect")
        self.popup.set_apps(self._apps)
        if self.popup.isVisible():
            self._position_popup()
        self.update()

    def _position_popup(self) -> None:
        scr = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.availableGeometry()
        px = max(geo.left() + 8, min(geo.right() - self.popup.width() - 8, self.x()))
        py = max(geo.top() + 8, self.y() - self.popup.height() - 8)
        self.popup.move(px, py)

    def toggle_popup(self) -> None:
        if self.popup.isVisible():
            self.popup.hide()
            return
        self.refresh_requested.emit()
        self.popup.set_apps(self._apps)
        self._position_popup()
        self.popup.show()
        self.popup.raise_()
        self.popup.activateWindow()
        self.update()

    def showEvent(self, event) -> None:
        self.snap_bottom_left()
        if not self._timer.isActive():
            self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_popup()
            event.accept()

    def _tick(self) -> None:
        self._phase += 0.10
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = QPointF(self.width() / 2.0, self.height() / 2.0)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(9, 11, 18, 228 if (self._hover or self.popup.isVisible()) else 195))
        p.drawEllipse(c, 11.5, 11.5)

        has_active = any(a.get("is_active") for a in self._apps)
        col = QColor("#9ece6a" if (has_active or self.popup.isVisible()) else "#7dcfff")
        pulse = 0.65 + 0.35 * (0.5 + 0.5 * math.sin(self._phase * 1.6))
        glow = QRadialGradient(c, 9.5)
        glow.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), int(220 * pulse)))
        glow.setColorAt(0.55, QColor(col.red(), col.green(), col.blue(), int(95 * pulse)))
        glow.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
        p.setBrush(glow)
        p.drawEllipse(c, 9.5, 9.5)

        p.setBrush(col)
        r = 4.2 if (self._hover or self.popup.isVisible()) else 3.5
        p.drawEllipse(c, r, r)
        p.end()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        self.popup.close()
        super().closeEvent(event)
