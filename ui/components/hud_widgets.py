"""Futuristic HUD primitives: animated glow orb, voice equalizer, live system
stats chip, and Windows 11 acrylic-blur / rounded-corner integration.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

import psutil
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QLabel, QWidget

_LOGO_PATH = Path(__file__).resolve().parents[2] / "assets" / "hero_logo_mark.png"
_LOGO_PIXMAP: QPixmap | None = None


def _get_logo_pixmap() -> QPixmap | None:
    global _LOGO_PIXMAP
    if _LOGO_PIXMAP is None and _LOGO_PATH.is_file():
        pm = QPixmap(str(_LOGO_PATH))
        if not pm.isNull():
            _LOGO_PIXMAP = pm
    return _LOGO_PIXMAP

_ACCENT = "#7aa2f7"
_VIOLET = "#bb9af7"
_CYAN = "#7dcfff"
_RED = "#f7768e"
_SHOWN = (QEvent.Type.Show, QEvent.Type.ShowToParent)
_HIDDEN = (QEvent.Type.Hide, QEvent.Type.HideToParent)


class _IdleAware:
    """Mixin: run repaint/sampling timers only while the HUD is actually visible.

    A hidden HUD must not keep burning CPU on a laptop; parent hide/show is
    delivered as HideToParent/ShowToParent, not as hideEvent/showEvent.
    """

    def _start_idle_timer(self) -> None:
        raise NotImplementedError

    def event(self, event):
        if event.type() in _SHOWN:
            self._start_idle_timer()
        elif event.type() in _HIDDEN:
            self._timer.stop()
        return super().event(event)


class GlowOrb(_IdleAware, QWidget):
    """Pulsing neon orb; spins a comet ring while thinking / streaming."""

    def __init__(
        self, size: int = 22, parent: QWidget | None = None, animated: bool = True
    ) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._phase = 0.0
        self._mode = "idle"
        self._animated = animated
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)
        if animated and self.isVisible():
            self._timer.start()

    def _start_idle_timer(self) -> None:
        if self._animated:
            self._timer.start()

    def set_mode(self, mode: str) -> None:
        if mode == self._mode:
            return
        self._mode = mode
        # Repaint cadence tracks activity so an idle HUD stays cheap and fluid without glitching.
        self._timer.setInterval({"idle": 80, "thinking": 50, "streaming": 40}.get(mode, 80))
        self.update()

    def _tick(self) -> None:
        self._phase += {"idle": 0.05, "thinking": 0.12, "streaming": 0.16}.get(
            self._mode, 0.05
        )
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = min(self.width(), self.height()) / 2 - 1
        base = QColor(
            {"idle": _CYAN, "thinking": _VIOLET, "streaming": _ACCENT}.get(
                self._mode, _CYAN
            )
        )
        pulse = 0.65 + 0.35 * (
            0.5 + 0.5 * math.sin(self._phase * (2.2 if self._mode == "idle" else 6.0))
        )
        # Soft pulsing neon aura behind the floating transparent H logo
        p.setPen(Qt.PenStyle.NoPen)
        glow = QRadialGradient(c, r * 1.05)
        glow.setColorAt(0.0, QColor(base.red(), base.green(), base.blue(), int(155 * pulse)))
        glow.setColorAt(0.55, QColor(base.red(), base.green(), base.blue(), int(60 * pulse)))
        glow.setColorAt(1.0, QColor(base.red(), base.green(), base.blue(), 0))
        p.setBrush(glow)
        p.drawEllipse(c, r * 1.05, r * 1.05)

        pm = _get_logo_pixmap()
        if pm is not None:
            # Smooth breathing scale + gentle floating sway (zero background!)
            scale = 0.80 + 0.08 * math.sin(self._phase * (1.8 if self._mode == "idle" else 4.5))
            sway_deg = math.sin(self._phase * (1.2 if self._mode == "idle" else 3.2)) * (
                3.5 if self._mode == "idle" else 8.0
            )
            logo_side = min(self.width(), self.height()) * scale
            aspect = pm.width() / max(1, pm.height())
            lw = logo_side * aspect if aspect < 1.0 else logo_side
            lh = logo_side if aspect < 1.0 else logo_side / aspect
            p.save()
            p.translate(c)
            p.rotate(sway_deg)
            p.drawPixmap(QRectF(-lw / 2, -lh / 2, lw, lh), pm, QRectF(pm.rect()))
            p.restore()
        else:
            core = QRadialGradient(c, r * 0.45)
            core.setColorAt(0, QColor("#ffffff"))
            core.setColorAt(1, base)
            p.setBrush(core)
            p.drawEllipse(c, r * 0.38, r * 0.38)

        if self._mode != "idle":
            pen = QPen(QColor(base.red(), base.green(), base.blue(), 195))
            pen.setWidthF(max(1.3, r * 0.11))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            start = int(math.degrees(self._phase * 2.0)) % 360
            ring = r * 0.90
            p.drawArc(
                QRectF(c.x() - ring, c.y() - ring, ring * 2, ring * 2),
                start * 16,
                110 * 16,
            )
        p.end()


class EqualizerBars(QWidget):
    """Animated voice-input equalizer shown while push-to-talk is held."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(32, 14)
        self._phase = 0.0
        self._active = False
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._timer.start()
            self.show()
        else:
            self._timer.stop()
            self.hide()
        self.update()

    def _tick(self) -> None:
        self._phase += 0.35
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(_RED))
        pen.setWidthF(2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for i in range(5):
            h = 3 + (abs(math.sin(self._phase + i * 0.9)) * 9 if self._active else 1)
            x = 3 + i * 6.5
            p.drawLine(QPointF(x, 12), QPointF(x, 12 - h))
        p.end()


class StatsChip(_IdleAware, QLabel):
    """Live CPU / RAM / clock readout, refreshed every 5 s while visible."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.refresh)
        psutil.cpu_percent(None)  # prime the sampler
        self.refresh()
        if self.isVisible():
            self._timer.start()

    def _start_idle_timer(self) -> None:
        self.refresh()  # show fresh numbers, not a stale hidden-HUD snapshot
        self._timer.start()

    def refresh(self) -> None:
        cpu = psutil.cpu_percent(None)
        ram = psutil.virtual_memory().percent
        color = _RED if ram > 88 or cpu > 90 else _CYAN
        self.setStyleSheet(
            f"color: {color}; background: rgba(125,207,255,0.08);"
            "border: 1px solid rgba(125,207,255,0.28); border-top: 1px solid rgba(255,255,255,0.25);"
            "border-radius: 8px; padding: 3px 9px; font-size: 10px; font-family: 'Segoe UI', Consolas, monospace;"
        )
        self.setText(f"CPU {cpu:.0f}% · RAM {ram:.0f}% · {time.strftime('%H:%M')}")


def apply_windows_glass(hwnd: int) -> None:
    """Apply dark title hint while suppressing outer DWM rectangular borders/halos."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 20, ctypes.byref(dark), ctypes.sizeof(dark)
        )

        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_DONOTROUND = 1
        # Prevent DWM from drawing a native rectangular/rounded box around our translucent 14px margin.
        pref = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref)
        )

        # DWMWA_BORDER_COLOR = 34, DWMWA_COLOR_NONE = 0xFFFFFFFE
        none_col = ctypes.c_uint(0xFFFFFFFE)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 34, ctypes.byref(none_col), ctypes.sizeof(none_col)
        )
    except Exception:
        pass


class MiniEdgeOrb(_IdleAware, QWidget):
    """Floating edge orb for quick summon and drag-and-drop file inspection."""

    orb_clicked = pyqtSignal()
    files_dropped = pyqtSignal(list)

    def __init__(self, dock_side: str = "right", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dock_side = "left" if dock_side == "left" else "right"
        self._phase = 0.0
        self._drag_hover = False
        self._press_pos: QPoint | None = None
        self._dragged = False
        self.setFixedSize(44, 44)
        self.setWindowTitle("Hero Mini Orb")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to open Hero · Drop files/images/PDFs here")
        self._timer = QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._tick)
        self.snap_to_edge(self._dock_side)

    def _start_idle_timer(self) -> None:
        self._timer.start()

    def _tick(self) -> None:
        self._phase += 0.08
        self.update()

    def snap_to_edge(self, dock_side: str = "right") -> None:
        self._dock_side = "left" if dock_side == "left" else "right"
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.left() + 8 if self._dock_side == "left" else geo.right() - self.width() - 8
        y = geo.top() + int(geo.height() * 0.42)
        self.move(x, y)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._dragged = False
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            cur = event.globalPosition().toPoint()
            if (cur - self._press_pos).manhattanLength() >= 6:
                self._dragged = True
            if self._dragged:
                screen = QGuiApplication.screenAt(cur) or QGuiApplication.primaryScreen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    ny = max(geo.top() + 8, min(geo.bottom() - self.height() - 8, cur.y() - self.height() // 2))
                    nx = geo.left() + 8 if self._dock_side == "left" else geo.right() - self.width() - 8
                    self.move(nx, ny)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_drag = self._dragged
            self._press_pos = None
            self._dragged = False
            if not was_drag:
                self.orb_clicked.emit()
            event.accept()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() and any(u.isLocalFile() for u in event.mimeData().urls()):
            self._drag_hover = True
            self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._drag_hover = False
        self.update()

    def dropEvent(self, event) -> None:
        self._drag_hover = False
        self.update()
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        p.setPen(QPen(QColor(125, 207, 255, 220 if self._drag_hover else 110), 2.0 if self._drag_hover else 1.2))
        p.setBrush(QColor(18, 22, 36, 225 if self._drag_hover else 195))
        p.drawEllipse(c, 18.0, 18.0)
        pulse = 0.75 + 0.25 * (0.5 + 0.5 * math.sin(self._phase * 2.0))
        color = QColor(_CYAN if self._drag_hover else _ACCENT)
        grad = QRadialGradient(c, 13.0)
        grad.setColorAt(0.0, QColor(235, 248, 255, 245))
        grad.setColorAt(0.4, QColor(color.red(), color.green(), color.blue(), int(225 * pulse)))
        grad.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(c, 13.0, 13.0)