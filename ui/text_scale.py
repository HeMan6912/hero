"""Global UI text scaling.

Every stylesheet set through QWidget.setStyleSheet is stored in its original
form and re-applied with font-size values scaled by the current factor, so the
setting can change at runtime without touching hardcoded layout sizes.
"""

from __future__ import annotations

import re

from PyQt6.QtWidgets import QApplication, QWidget

_SCALE = 1.0
_MIN_SCALE = 0.8
_MAX_SCALE = 2.0
_ORIGINAL_QSS = "_hero_original_qss"
_FONT_SIZE_PX = re.compile(r"font-size:\s*(\d+(?:\.\d+)?)px")


def _scale_fonts(qss: str, scale: float) -> str:
    if scale == 1.0 or not qss:
        return qss
    return _FONT_SIZE_PX.sub(
        lambda match: f"font-size: {float(match.group(1)) * scale:g}px",
        qss,
    )


_original_set_style_sheet = QWidget.setStyleSheet


def _set_style_sheet(self: QWidget, style: str) -> None:
    original = style if isinstance(style, str) else ""
    setattr(self, _ORIGINAL_QSS, original)
    _original_set_style_sheet(self, _scale_fonts(original, _SCALE))


QWidget.setStyleSheet = _set_style_sheet  # type: ignore[assignment]


def text_scale() -> float:
    return _SCALE


def set_text_scale(scale: float) -> None:
    global _SCALE
    _SCALE = min(_MAX_SCALE, max(_MIN_SCALE, float(scale)))
    app = QApplication.instance()
    if app is None:
        return
    for widget in app.allWidgets():
        original = getattr(widget, _ORIGINAL_QSS, None)
        if original is not None:
            QWidget.setStyleSheet(widget, original)
