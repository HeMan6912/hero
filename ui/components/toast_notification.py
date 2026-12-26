"""Non-blocking toast banner with an optional one-click action button."""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)


class ToastNotification(QFrame):
    action_clicked = pyqtSignal()

    def __init__(self, parent: QWidget, accent: str = "#7aa2f7") -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self.setStyleSheet(
            f"""
            QFrame#toast {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 rgba(26, 32, 54, 0.92),
                    stop:1 rgba(14, 18, 32, 0.95));
                border: 1px solid rgba(122, 162, 247, 0.45);
                border-top: 1px solid rgba(255, 255, 255, 0.28);
                border-radius: 12px;
            }}
            QLabel {{ color: #e0e8ff; font-size: 12px; font-weight: 500; background: transparent; border: none; }}
            QPushButton {{
                color: {accent};
                background: rgba(122, 162, 247, 0.12);
                border: 1px solid rgba(122, 162, 247, 0.35);
                border-top: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 8px;
                padding: 4px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: rgba(122, 162, 247, 0.28);
                color: #ffffff;
                border-color: {accent};
            }}
            """
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 8, 8)
        layout.setSpacing(8)
        self._message = QLabel()
        self._message.setWordWrap(True)
        self._message.setMaximumWidth(460)
        layout.addWidget(self._message, 1)
        self._action = QPushButton()
        self._action.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action.clicked.connect(self._fire_action)
        self._action.hide()
        layout.addWidget(self._action)
        close = QPushButton("×")
        close.setFixedWidth(24)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.dismiss)
        layout.addWidget(close)

        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity)
        self._fade = QPropertyAnimation(self._opacity, b"opacity", self)
        self._fade.setDuration(140)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._callback: Callable[[], None] | None = None
        self.hide()

    def show_message(
        self,
        text: str,
        action_label: str | None = None,
        callback: Callable[[], None] | None = None,
        timeout_ms: int = 6000,
    ) -> None:
        self._timer.stop()
        self._message.setText(text)
        self._callback = callback
        if action_label:
            self._action.setText(action_label)
            self._action.show()
        else:
            self._action.hide()
        self.reposition()
        self.show()
        self.raise_()
        self._fade.stop()
        self._fade.setStartValue(self._opacity.opacity())
        self._fade.setEndValue(1.0)
        self._fade.start()
        if timeout_ms > 0:
            self._timer.start(timeout_ms)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        x = max(8, (parent.width() - self.width()) // 2)
        self.move(x, 10)

    def dismiss(self) -> None:
        self._timer.stop()
        self._fade.stop()
        self._fade.setStartValue(self._opacity.opacity())
        self._fade.setEndValue(0.0)
        try:
            self._fade.finished.disconnect(self._hide_now)
        except TypeError:
            pass
        self._fade.finished.connect(self._hide_now)
        self._fade.start()

    def _hide_now(self) -> None:
        self.hide()

    def _fire_action(self) -> None:
        callback = self._callback
        self.dismiss()
        self.action_clicked.emit()
        if callback is not None:
            callback()