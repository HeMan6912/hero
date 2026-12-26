"""System tray presence via pystray, running on its own thread.

Menu callbacks emit Qt signals (queued across threads), so all real work
happens on the GUI thread. The icon tint reflects provider status.
"""

from __future__ import annotations

import logging
import threading

import pystray
from PIL import Image, ImageDraw
from PyQt6.QtCore import QObject, pyqtSignal

log = logging.getLogger(__name__)


def _make_icon(color: str) -> Image.Image:
    size = 64
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(22, 22, 30, 255))
    draw.ellipse((14, 14, 50, 50), outline=color, width=5)
    draw.ellipse((27, 27, 37, 37), fill=color)
    return image


class SystemTray(QObject):
    show_requested = pyqtSignal()
    settings_requested = pyqtSignal()
    clear_requested = pyqtSignal()
    voice_toggled = pyqtSignal()
    wake_toggled = pyqtSignal()
    mic_requested = pyqtSignal()
    read_screen_requested = pyqtSignal()
    voice_cancel_requested = pyqtSignal()
    quit_requested = pyqtSignal()

    def __init__(self, hotkey: str, voice_enabled: bool, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._voice_enabled = voice_enabled
        self._wake_enabled = False
        self._voice_state = "idle"
        self._provider_tooltip = f"Hero — press {hotkey}"
        self._status_color = "#f7768e"
        self._icon: pystray.Icon | None = None
        self._thread: threading.Thread | None = None
        menu = pystray.Menu(
            pystray.MenuItem("Show Hero", lambda: self.show_requested.emit(), default=True),
            pystray.MenuItem("Settings", lambda: self.settings_requested.emit()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Clear Session", lambda: self.clear_requested.emit()),
            pystray.MenuItem("Record voice command", lambda: self.mic_requested.emit()),
            pystray.MenuItem("Read screen text (snip & speak)", lambda: self.read_screen_requested.emit()),
            pystray.MenuItem(
                "Wake-word listening (local)", lambda: self.wake_toggled.emit(),
                checked=lambda item: self._wake_enabled,
            ),
            pystray.MenuItem("Cancel voice recording", lambda: self.voice_cancel_requested.emit()),
            pystray.MenuItem(
                "Voice readback",
                lambda: self.voice_toggled.emit(),
                checked=lambda item: self._voice_enabled,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Hero", lambda: self.quit_requested.emit()),
        )
        self._icon = pystray.Icon(
            "hero",
            _make_icon(self._status_color),
            f"Hero — press {hotkey}",
            menu,
        )

    def start(self) -> None:
        if self._icon is None:
            return
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="hero-tray"
        )
        self._thread.start()

    def _run(self) -> None:
        try:
            self._icon.run()
        except Exception:
            log.exception("System tray failed; continuing without it")

    def set_status(self, label: str) -> None:
        if label.startswith("gemini"):
            color = "#9ece6a"
            tooltip = f"Hero — online ({label})"
        elif label.startswith("ollama"):
            color = "#e0af68"
            tooltip = f"Hero — offline mode ({label})"
        else:
            color = "#f7768e"
            tooltip = "Hero — no provider configured"
        self._status_color = color
        self._provider_tooltip = tooltip
        if self._icon is not None:
            try:
                self._icon.icon = _make_icon(color)
                self._icon.title = f"{tooltip} · voice: {self._voice_state}"[:127]
            except Exception:
                log.debug("Tray status update failed", exc_info=True)

    def set_voice_enabled(self, enabled: bool) -> None:
        self._voice_enabled = enabled
        if self._icon is not None:
            try:
                self._icon.update_menu()
            except Exception:
                pass

    def set_wake_enabled(self, enabled: bool) -> None:
        self._wake_enabled = enabled
        if self._icon is not None:
            try:
                self._icon.update_menu()
            except Exception:
                pass

    def set_voice_state(self, state: str) -> None:
        self._voice_state = state
        if self._icon is not None:
            try:
                self._icon.title = f"{self._provider_tooltip} · voice: {state}"[:127]
            except Exception:
                pass

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)