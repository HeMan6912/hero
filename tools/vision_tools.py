"""Multimodal vision hub: multi-monitor capture, area snip overlay, local OCR.

Captures are saved as PNGs under the data directory and handed to the router,
which inlines them as base64 multimodal parts for Gemini or runs them through
Tesseract when operating offline.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import ctypes
import datetime
import logging
import os
import shutil
import threading
import time
from pathlib import Path

import mss
import mss.tools
from PIL import Image
from PyQt6.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from core.config_manager import DATA_DIR
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

CAPTURE_DIR = DATA_DIR / "captures"
# Full-desktop PNGs are large; keep a bounded, recent working set on disk.
MAX_CAPTURES = 40
MAX_CAPTURE_AGE_DAYS = 7


def discard_capture(path: str | Path | None) -> None:
    """Delete a transient capture (e.g. one used only to locate a click target)."""
    if not path:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        log.debug("Could not remove transient capture")


def prune_captures(directory: Path | None = None) -> int:
    """Remove old captures beyond the count/age budget. Returns files removed."""
    folder = Path(directory) if directory is not None else CAPTURE_DIR
    try:
        shots = sorted(
            (item for item in folder.glob("capture-*.png") if item.is_file()),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return 0
    cutoff = time.time() - MAX_CAPTURE_AGE_DAYS * 86400
    removed = 0
    for index, shot in enumerate(shots):
        try:
            if index < MAX_CAPTURES and shot.stat().st_mtime >= cutoff:
                continue
            shot.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def _capture_path() -> Path:
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    prune_captures()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return CAPTURE_DIR / f"capture-{stamp}.png"


def capture_full_screen(monitor_index: int = 0) -> dict:
    """monitor_index 0 grabs the entire virtual desktop (all monitors)."""
    with mss.mss() as sct:
        index = max(0, min(monitor_index, len(sct.monitors) - 1))
        shot = sct.grab(sct.monitors[index])
        path = _capture_path()
        mss.tools.to_png(shot.rgb, shot.size, output=str(path))
    return {"path": str(path), "width": shot.width, "height": shot.height}


def capture_active_window(hwnd: int | None = None) -> dict:
    """Focus and capture the remembered external window, never the HUD."""
    import win32gui
    import win32process

    if not isinstance(hwnd, int) or isinstance(hwnd, bool) or hwnd <= 0:
        raise RuntimeError("No target window. Summon Hero from the app you want to capture.")
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise RuntimeError("The target window is no longer available.")
    _, process_id = win32process.GetWindowThreadProcessId(hwnd)
    if not process_id or process_id == os.getpid():
        raise RuntimeError("Cannot capture Hero's own window as the target.")
    if hwnd == win32gui.GetDesktopWindow() or win32gui.GetClassName(hwnd) in {
        "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    }:
        raise RuntimeError("The desktop or shell is not an app target window.")
    if win32gui.IsIconic(hwnd):
        raise RuntimeError("The target window is minimized. Restore it before capturing.")

    from tools.system_actions import _focus_window

    if not _focus_window(hwnd):
        raise RuntimeError("Could not focus the target window. Nothing was captured.")
    if (
        not win32gui.IsWindow(hwnd)
        or win32gui.IsIconic(hwnd)
        or win32gui.GetForegroundWindow() != hwnd
    ):
        raise RuntimeError("The target window is no longer ready for capture.")
    rect = win32gui.GetWindowRect(hwnd)
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        frame = _RECT()
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd), 9, ctypes.byref(frame), ctypes.sizeof(frame)
        )
        if result == 0 and frame.right > frame.left and frame.bottom > frame.top:
            rect = (frame.left, frame.top, frame.right, frame.bottom)
    except Exception:
        pass
    left, top, right, bottom = rect
    if right <= left or bottom <= top:
        raise RuntimeError("The target window has no capturable bounds.")
    region = {
        "left": left,
        "top": top,
        "width": right - left,
        "height": bottom - top,
    }
    with mss.mss() as sct:
        shot = sct.grab(region)
        path = _capture_path()
        mss.tools.to_png(shot.rgb, shot.size, output=str(path))
    return {"path": str(path), "width": shot.width, "height": shot.height}


def _copy_image_to_clipboard(path: str) -> bool:
    """Copy a captured PNG image onto the Windows/Qt clipboard if a GUI app exists."""
    try:
        from PyQt6.QtGui import QImage
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            img = QImage(path)
            if not img.isNull():
                app.clipboard().setImage(img)
                return True
    except Exception:
        pass
    return False


async def capture_screen(
    context: ToolContext,
    target: str = "full_screen",
    monitor: int = 0,
    copy_to_clipboard: bool = False,
) -> dict:
    guard = getattr(context, "capture_guard", None)
    try:
        async with (guard() if guard is not None else nullcontext()):
            if target == "active_window":
                info = await asyncio.to_thread(capture_active_window, context.target_hwnd)
            elif target == "full_screen":
                info = await asyncio.to_thread(capture_full_screen, monitor)
            else:
                return {"error": f"Unknown target '{target}'. Use full_screen or active_window."}
    except Exception as exc:
        return {"error": f"Screen capture failed: {exc}"}
    copied = _copy_image_to_clipboard(info["path"]) if copy_to_clipboard else False
    suffix = " Copied to clipboard." if copied else ""
    return {
        "target": target,
        "width": info["width"],
        "height": info["height"],
        "path": info["path"],
        "copied_to_clipboard": copied,
        "_image_path": info["path"],
        "final_reply": f"Captured {target.replace('_', ' ')} ({info['width']}×{info['height']}).{suffix}",
    }


def find_tesseract(explicit_cmd: str = "") -> str | None:
    if explicit_cmd and Path(explicit_cmd).exists():
        return explicit_cmd
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe",
    ):
        if candidate.exists():
            return str(candidate)
    return None


def ocr_image(image_path: str, tesseract_cmd: str = "") -> str:
    executable = find_tesseract(tesseract_cmd)
    if executable is None:
        raise RuntimeError(
            "Tesseract OCR is not installed. Install it from "
            "https://github.com/UB-Mannheim/tesseract/wiki or set tools.tesseract_cmd."
        )
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = executable
    with Image.open(image_path) as image:
        return pytesseract.image_to_string(image).strip()


class SnipOverlay(QWidget):
    """Fullscreen dim-and-drag region selector over the virtual desktop.

    Receives a pre-captured screenshot so the crop never includes the dim
    layer itself. Emits ``snipped(path)`` from a worker thread (queued signal).
    """

    snipped = pyqtSignal(str)
    cancelled = pyqtSignal()
    finished = pyqtSignal()

    def __init__(self, base_image: Image.Image, device_pixel_ratio: float) -> None:
        super().__init__(None)
        self.finished.connect(self.close)
        self._base = base_image
        self._dpr = max(1.0, device_pixel_ratio)
        self._origin: QPoint | None = None
        self._selection = QRect()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(QGuiApplication.primaryScreen().virtualGeometry())
        self.setMouseTracking(True)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(10, 10, 16, 150))
        if not self._selection.isNull() and self._selection.width() > 2:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(self._selection, Qt.GlobalColor.white)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            pen = QPen(QColor("#7aa2f7"))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRect(self._selection.adjusted(0, 0, -1, -1))
            label = f"{int(self._selection.width() * self._dpr)} × {int(self._selection.height() * self._dpr)}"
            painter.setPen(QColor("#c0caf5"))
            painter.drawText(self._selection.topLeft() + QPoint(6, -8), label)
        painter.setPen(QColor("#c0caf5"))
        hint = "Drag to snip a region  •  Esc to cancel"
        painter.drawText(self.rect().adjusted(0, 24, 0, 0), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, hint)
        painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.pos()
            self._selection = QRect(self._origin, self._origin)
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._origin is not None:
            self._selection = QRect(self._origin, event.pos()).normalized()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._origin is None:
            return
        self._origin = None
        selection = QRect(self._selection)
        self.hide()
        if selection.width() < 8 or selection.height() < 8:
            self.cancelled.emit()
            self.close()
            return
        threading.Thread(
            target=self._crop_and_save, args=(selection,), daemon=True
        ).start()

    def _crop_and_save(self, selection: QRect) -> None:
        try:
            box = (
                int(selection.left() * self._dpr),
                int(selection.top() * self._dpr),
                int(selection.right() * self._dpr) + 1,
                int(selection.bottom() * self._dpr) + 1,
            )
            box = (
                max(0, box[0]),
                max(0, box[1]),
                min(self._base.width, box[2]),
                min(self._base.height, box[3]),
            )
            cropped = self._base.crop(box)
            path = _capture_path()
            cropped.save(path, "PNG")
            self.snipped.emit(str(path))
        except Exception as exc:
            log.exception("Snip failed")
            self.cancelled.emit()
        finally:
            self.finished.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._origin = None
            self.cancelled.emit()
            self.close()