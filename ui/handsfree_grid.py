"""Click-through 3x3 recursive numbered grid overlay for Hands-Free / Voice Mouse Mode."""

from __future__ import annotations

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget


class HandsFreeGridOverlay(QWidget):
    """Transparent, always-on-top, click-through 3x3 numbered grid overlay."""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._rect: tuple[int, int, int, int] | None = None
        self._depth: int = 0
        self._sync_screen()

    def _sync_screen(self) -> None:
        scr = QApplication.primaryScreen()
        if scr is not None:
            self.setGeometry(scr.geometry())

    def show_rect(self, rect: tuple[int, int, int, int], depth: int = 0) -> None:
        self._sync_screen()
        x, y, w, h = (int(v) for v in rect)
        scr = QApplication.primaryScreen()
        if scr is not None:
            dpr = float(scr.devicePixelRatio() or 1.0)
            # tools/handsfree_mode.py always passes physical screen pixels from pyautogui.
            # Convert to Qt logical pixels so all zoom levels (0..5) align at 125%/150% DPI.
            if dpr > 1.01:
                x = int(round(x / dpr))
                y = int(round(y / dpr))
                w = int(round(w / dpr))
                h = int(round(h / dpr))
        self._rect = (x, y, w, h)
        self._depth = max(0, int(depth))
        self.show()
        self.raise_()
        self.update()

    def hide_grid(self) -> None:
        self._rect = None
        self._depth = 0
        self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._rect:
            return
        x, y, w, h = self._rect
        if w < 12 or h < 12:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Subtle dim outline around active zoom region
        outer_pen = QPen(QColor(110, 175, 255, 210), 2.5 if self._depth > 0 else 1.5)
        p.setPen(outer_pen)
        p.setBrush(QColor(12, 18, 32, 22 if self._depth == 0 else 36))
        p.drawRect(QRect(x, y, w, h))

        cw = w / 3.0
        ch = h / 3.0

        # Grid divider lines
        line_pen = QPen(QColor(180, 215, 255, 165), 1.5, Qt.PenStyle.DashLine)
        p.setPen(line_pen)
        for i in (1, 2):
            lx = int(round(x + cw * i))
            ly = int(round(y + ch * i))
            p.drawLine(lx, y, lx, y + h)
            p.drawLine(x, ly, x + w, ly)

        # Centered borderless numbered labels 1..9 (with subtle shadow for readability)
        badge_size = max(28, min(56, int(min(cw, ch) * 0.38)))
        font = QFont("Segoe UI", max(12, int(badge_size * 0.56)), QFont.Weight.Bold)
        p.setFont(font)

        num = 1
        for row in range(3):
            for col in range(3):
                cx = int(round(x + (col + 0.5) * cw))
                cy = int(round(y + (row + 0.5) * ch))
                label_rect = QRect(cx - badge_size // 2, cy - badge_size // 2, badge_size, badge_size)
                shadow_rect = label_rect.translated(1, 2)
                p.setPen(QColor(0, 0, 0, 190))
                p.drawText(shadow_rect, Qt.AlignmentFlag.AlignCenter, str(num))
                p.setPen(QColor(245, 250, 255, 240))
                p.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, str(num))
                num += 1

        # Compact depth pill at top-left of active rectangle
        if self._depth > 0:
            pill_w, pill_h = 84, 22
            px = max(4, min(self.width() - pill_w - 4, x + 6))
            py = max(4, y - pill_h - 4 if y > pill_h + 10 else y + 6)
            pill = QRect(px, py, pill_w, pill_h)
            p.setPen(QPen(QColor(110, 175, 255, 200), 1.0))
            p.setBrush(QColor(15, 22, 38, 220))
            p.drawRoundedRect(pill, 6, 6)
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            p.setPen(QColor(215, 235, 255, 255))
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, f"Zoom {self._depth}")

        p.end()
