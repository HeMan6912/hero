"""Click-through transparent screen annotation overlay (Skydive visual guide)."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRect, QRectF, QTimer, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QWidget


class SkydiveOverlay(QWidget):
    """Frameless, click-through overlay that draws live glowing boxes, badges, and status banners."""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._highlight_rect: QRect | None = None
        self._label: str = ""
        self._banner: str = ""
        self._pulse_phase: float = 0.0
        self._pulse_dir: int = 1
        self._cursor_pos: QPointF | None = None
        self._cursor_target: QPointF | None = None
        self._cursor_tag: str = "Hero"
        self._click_ripple: float = 0.0

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._on_timeout)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(45)
        self._anim_timer.timeout.connect(self._tick_pulse)

    def _sync_virtual_geometry(self) -> None:
        screens = QGuiApplication.screens()
        if not screens:
            return
        total = QRect()
        for scr in screens:
            total = total.united(scr.geometry())
        if total.isValid():
            self.setGeometry(total)

    def show_highlight(
        self,
        rect: tuple[int, int, int, int],
        label: str = "",
        banner: str = "",
        duration_ms: int = 5000,
    ) -> None:
        self._sync_virtual_geometry()
        x1, y1, x2, y2 = rect
        gx = self.x()
        gy = self.y()
        lx = min(x1, x2) - gx
        ly = min(y1, y2) - gy
        lw = max(24, abs(x2 - x1))
        lh = max(20, abs(y2 - y1))
        self._highlight_rect = QRect(lx, ly, lw, lh)
        self._label = str(label or "").strip()[:72]
        if banner:
            self._banner = str(banner).strip()[:100]
        self._hide_timer.stop()
        if duration_ms > 0:
            self._hide_timer.start(max(300, int(duration_ms)))
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.show()
        self.raise_()
        self.update()

    def set_banner(self, text: str) -> None:
        clean = str(text or "").strip()[:100]
        self._banner = clean
        if not clean and self._highlight_rect is None:
            self.clear()
            return
        self._sync_virtual_geometry()
        self.show()
        self.raise_()
        self.update()

    def move_ai_cursor(self, x: int, y: int, tag: str = "Hero", banner: str = "") -> None:
        """Show and smoothly glide Hero's own floating AI cursor to (x, y) with click ripple."""
        self._sync_virtual_geometry()
        lx = float(x - self.x())
        ly = float(y - self.y())
        target = QPointF(lx, ly)
        if self._cursor_pos is None:
            self._cursor_pos = target
        self._cursor_target = target
        self._cursor_tag = str(tag or "Hero").strip()[:20]
        self._click_ripple = 1.0
        if banner:
            self._banner = str(banner).strip()[:100]
        self._hide_timer.stop()
        self._hide_timer.start(2600)
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.show()
        self.raise_()
        self.update()

    def clear(self) -> None:
        self._hide_timer.stop()
        self._anim_timer.stop()
        self._highlight_rect = None
        self._label = ""
        self._banner = ""
        self._cursor_pos = None
        self._cursor_target = None
        self._click_ripple = 0.0
        self.hide()

    def _on_timeout(self) -> None:
        self._highlight_rect = None
        self._label = ""
        self._cursor_pos = None
        self._cursor_target = None
        self._click_ripple = 0.0
        if self._banner:
            self.update()
        else:
            self.clear()

    def _tick_pulse(self) -> None:
        self._pulse_phase += 0.14 * self._pulse_dir
        if self._pulse_phase >= 1.0:
            self._pulse_phase = 1.0
            self._pulse_dir = -1
        elif self._pulse_phase <= 0.0:
            self._pulse_phase = 0.0
            self._pulse_dir = 1
        if self._cursor_pos is not None and self._cursor_target is not None:
            dx = self._cursor_target.x() - self._cursor_pos.x()
            dy = self._cursor_target.y() - self._cursor_pos.y()
            self._cursor_pos = QPointF(self._cursor_pos.x() + dx * 0.42, self._cursor_pos.y() + dy * 0.42)
        if self._click_ripple > 0.0:
            self._click_ripple = max(0.0, self._click_ripple - 0.10)
        self.update()

    def paintEvent(self, event) -> None:
        if self._highlight_rect is None and not self._banner and self._cursor_pos is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if self._banner:
            pri = QGuiApplication.primaryScreen()
            pgeo = pri.availableGeometry() if pri else self.geometry()
            pill_w = min(560, max(240, len(self._banner) * 7 + 44))
            pill_h = 30
            px = (pgeo.center().x() - self.x()) - pill_w // 2
            py = (pgeo.top() - self.y()) + 12
            pill_rect = QRectF(px, py, pill_w, pill_h)
            painter.setPen(QPen(QColor(122, 162, 247, 200), 1.5))
            painter.setBrush(QColor(14, 17, 27, 225))
            painter.drawRoundedRect(pill_rect, 15, 15)
            painter.setPen(QColor("#eef2ff"))
            f = QFont("Segoe UI", 9)
            f.setWeight(QFont.Weight.DemiBold)
            painter.setFont(f)
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._banner)

        if self._highlight_rect is not None:
            r = QRectF(self._highlight_rect)
            pad = 4.0 + 4.0 * self._pulse_phase
            outer = r.adjusted(-pad, -pad, pad, pad)
            glow_alpha = int(75 + 85 * self._pulse_phase)
            painter.setPen(QPen(QColor(125, 207, 255, glow_alpha), 5.0))
            painter.setBrush(QColor(122, 162, 247, 26))
            painter.drawRoundedRect(outer, 10, 10)

            painter.setPen(QPen(QColor("#7aa2f7"), 2.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(r, 8, 8)

            if self._label:
                f2 = QFont("Segoe UI", 9)
                f2.setWeight(QFont.Weight.DemiBold)
                painter.setFont(f2)
                fm = painter.fontMetrics()
                tw = fm.horizontalAdvance(self._label) + 18
                th = 24
                tx = max(8.0, min(r.left(), float(self.width()) - tw - 8.0))
                ty = r.top() - th - 6.0 if r.top() >= th + 12.0 else r.bottom() + 6.0
                tag = QRectF(tx, ty, tw, th)
                path = QPainterPath()
                path.addRoundedRect(tag, 7, 7)
                painter.fillPath(path, QColor(14, 17, 27, 232))
                painter.setPen(QPen(QColor(122, 162, 247, 200), 1.0))
                painter.drawPath(path)
                painter.setPen(QColor("#f5f7ff"))
                painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, self._label)

        if self._cursor_pos is not None:
            cx, cy = self._cursor_pos.x(), self._cursor_pos.y()
            if self._click_ripple > 0.0:
                rr = 8.0 + (1.0 - self._click_ripple) * 26.0
                painter.setPen(QPen(QColor(125, 207, 255, int(220 * self._click_ripple)), 2.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), rr, rr)
            arrow = QPolygonF([
                QPointF(cx, cy),
                QPointF(cx + 15.0, cy + 9.0),
                QPointF(cx + 8.0, cy + 10.5),
                QPointF(cx + 5.5, cy + 17.5),
            ])
            painter.setPen(QPen(QColor("#7dcfff"), 1.6))
            painter.setBrush(QColor("#111625"))
            painter.drawPolygon(arrow)
            if self._cursor_tag:
                f3 = QFont("Segoe UI", 8)
                f3.setWeight(QFont.Weight.Bold)
                painter.setFont(f3)
                badge = QRectF(cx + 14.0, cy + 12.0, painter.fontMetrics().horizontalAdvance(self._cursor_tag) + 12.0, 18.0)
                painter.setPen(QPen(QColor("#7aa2f7"), 1.0))
                painter.setBrush(QColor(14, 17, 27, 235))
                painter.drawRoundedRect(badge, 6, 6)
                painter.setPen(QColor("#ffffff"))
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._cursor_tag)

        painter.end()
