"""Spotlight-style floating HUD: frameless, glass, animated, hotkey-driven.

Owns the transcript, attachment chips, input composer, live system readout and
toast banners. All AI work happens elsewhere; this widget only renders signals
and emits user intents.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import random
import tempfile
import time
from pathlib import Path

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QIcon,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPixmap,
    QShortcut,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QProgressBar,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSizeGrip,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.config_manager import UIConfig
from ui.components.chat_bubble import ChatBubble
from ui.components.markdown_view import MarkdownView
from ui.components.hud_widgets import (
    EqualizerBars,
    GlowOrb,
    StatsChip,
    apply_windows_glass,
)
from ui.components.toast_notification import ToastNotification
from ui.text_scale import set_text_scale

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

# (label, prompt) shortcuts rendered as pills in the empty state.
_SUGGESTIONS: tuple[tuple[str, str], ...] = (
    ("Check PC health", "Check my PC health and report CPU, RAM and disk usage."),
    ("Find a file", "Help me find a file on this computer."),
    ("Explain this code", "Explain the code in my clipboard."),
)

_STARTUP_LINES: tuple[str, ...] = (
    "How is your day today?",
    "Use me! I'm ready when you are.",
    "Got an idea? Let's build it together.",
    "Text me anything — big or small.",
    "Let's have some fun!",
    "Bored? Try a wild idea.",
    "Tell me what to open, fix, or create.",
    "What are we tackling today?",
    "Kick back — I can handle the clicks.",
    "Feeling creative? Let's make something cool.",
    "Hey! Need a hand with anything?",
    "Challenge me with a multitask chain.",
    "Speak, snip, or type — your call.",
    "Ready to crush your to-do list?",
    "Quick break? Ask me a random fact.",
    "You think it, I'll try it.",
    "Fact: Honey never spoils — ever.",
    "Fact: Octopuses have three hearts.",
    "Fact: A day on Venus is longer than its year.",
    "Fact: Sharks existed before trees.",
    "Fact: Space is completely silent.",
    "Fact: Bananas are berries, strawberries aren't.",
    "Fact: Wombat poop is cube-shaped.",
    "Fact: Butterflies taste with their feet.",
    "Fact: Hot water can freeze faster than cold.",
    "Fact: A group of flamingos is a flamboyance.",
    "Fact: Your brain uses ~20% of your energy.",
    "Fact: One lightning bolt heats air hotter than the sun.",
    "Fact: The first computer bug was a real moth.",
    "Fact: Sea otters hold hands while sleeping.",
)

_THEME_PRESETS: tuple[dict[str, str], ...] = (
    {"name": "Midnight", "background": "#16161e", "border": "#292e42", "accent": "#7aa2f7", "text": "#c0caf5", "muted_text": "#565f89"},
    {"name": "Onyx", "background": "#0d0f14", "border": "#252836", "accent": "#7dcfff", "text": "#eaf0ff", "muted_text": "#6c7393"},
    {"name": "Amber", "background": "#171412", "border": "#352d26", "accent": "#e0af68", "text": "#f5ead9", "muted_text": "#8c7d6b"},
    {"name": "Emerald", "background": "#0f1814", "border": "#233b30", "accent": "#9ece6a", "text": "#e2f7ec", "muted_text": "#6b907c"},
    {"name": "Violet", "background": "#16121f", "border": "#322846", "accent": "#bb9af7", "text": "#eee7ff", "muted_text": "#7c6f9c"},
    {"name": "Rose", "background": "#1a1216", "border": "#3a2630", "accent": "#f7768e", "text": "#fce6eb", "muted_text": "#916b78"},
)


def _color_dot_icon(hex_color: str, size: int = 12) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    col = QColor(hex_color)
    if not col.isValid():
        col = QColor("#7aa2f7")
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(col)
    p.setPen(QColor(255, 255, 255, 90))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pix)


def _kbd_chip(text: str) -> QLabel:
    """Small keyboard-hint chip used in the footer legend."""
    chip = QLabel(text)
    chip.setStyleSheet(
        "color: #7a86b8; background: rgba(122,162,247,0.07);"
        "border: 1px solid rgba(122,162,247,0.20); border-radius: 5px;"
        "padding: 1px 6px; font-size: 10px;"
    )
    return chip


class _AutoFitStack(QStackedWidget):
    """QStackedWidget sized strictly to its visible tab page so tabs have no bottom gap."""

    def sizeHint(self):
        cur = self.currentWidget()
        return cur.sizeHint() if cur is not None else super().sizeHint()

    def minimumSizeHint(self):
        cur = self.currentWidget()
        return cur.minimumSizeHint() if cur is not None else super().minimumSizeHint()


class InputEdit(QTextEdit):
    submitted = pyqtSignal()
    escape_pressed = pyqtSignal()
    image_pasted = pyqtSignal(str)

    def __init__(self, ui_cfg: UIConfig, parent=None) -> None:
        super().__init__(parent)
        self._ui = ui_cfg
        self._history: list[str] = []
        self._hist_idx: int = -1
        self._saved_draft: str = ""
        self.setPlaceholderText("Ask Hero anything…")
        self.setAcceptRichText(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(26)
        self.document().setDocumentMargin(2)
        self.setStyleSheet(
            f"""
            QTextEdit {{
                background: transparent;
                color: #f2f6ff;
                border: none;
                border-radius: 8px;
                padding: 3px 6px;
                font-size: 12.5px;
                font-weight: 500;
                selection-background-color: {ui_cfg.accent};
                selection-color: #0b0d14;
            }}
            """
        )
        self.textChanged.connect(self._expand)

    def _expand(self) -> None:
        doc_height = self.document().documentLayout().documentSize().height()
        self.setFixedHeight(max(26, min(72, int(doc_height) + 8)))

    def record_history(self, text: str) -> None:
        clean = (text or "").strip()
        if clean and (not self._history or self._history[-1] != clean):
            self._history.append(clean)
            if len(self._history) > 50:
                del self._history[:-50]
        self._hist_idx = -1
        self._saved_draft = ""

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self.submitted.emit()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            return
        if event.key() == Qt.Key.Key_Up and self._history and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            cur = self.textCursor()
            if cur.blockNumber() == 0 and (self._hist_idx >= 0 or not self.toPlainText().strip()):
                if self._hist_idx < 0:
                    self._saved_draft = self.toPlainText()
                    self._hist_idx = len(self._history) - 1
                elif self._hist_idx > 0:
                    self._hist_idx -= 1
                self.setPlainText(self._history[self._hist_idx])
                end = self.textCursor()
                end.movePosition(QTextCursor.MoveOperation.End)
                self.setTextCursor(end)
                return
        if event.key() == Qt.Key.Key_Down and self._hist_idx >= 0 and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            cur = self.textCursor()
            if cur.blockNumber() >= self.document().blockCount() - 1:
                if self._hist_idx < len(self._history) - 1:
                    self._hist_idx += 1
                    self.setPlainText(self._history[self._hist_idx])
                else:
                    self._hist_idx = -1
                    self.setPlainText(self._saved_draft)
                end = self.textCursor()
                end.movePosition(QTextCursor.MoveOperation.End)
                self.setTextCursor(end)
                return
        super().keyPressEvent(event)

    def canInsertFromMimeData(self, source) -> bool:
        return source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        if source.hasImage() and not source.hasText():
            image = QImage(source.imageData())
            if not image.isNull():
                handle = tempfile.NamedTemporaryFile(
                    prefix="hero-clipboard-", suffix=".png", delete=False
                )
                path = handle.name
                handle.close()
                image.save(path, "PNG")
                self.image_pasted.emit(path)
                return
        super().insertFromMimeData(source)


class SpotlightWindow(QWidget):
    submitted = pyqtSignal(str, list)
    snip_requested = pyqtSignal()
    read_screen_requested = pyqtSignal()
    attach_requested = pyqtSignal()
    retry_offline_requested = pyqtSignal()
    retry_requested = pyqtSignal()
    mic_requested = pyqtSignal()
    wake_toggled = pyqtSignal(bool)
    voice_cancel_requested = pyqtSignal()
    voice_discard_requested = pyqtSignal()
    microphone_selected = pyqtSignal(str)
    new_chat_requested = pyqtSignal()
    terminate_requested = pyqtSignal()
    chat_history_requested = pyqtSignal()
    chat_session_selected = pyqtSignal(str)
    chat_session_deleted = pyqtSignal(str)
    settings_requested = pyqtSignal()
    apps_dot_requested = pyqtSignal()
    inline_app_selected = pyqtSignal(int)
    settings_saved = pyqtSignal(dict)
    open_config_requested = pyqtSignal()
    test_voice_requested = pyqtSignal(str, str)
    create_shortcut_requested = pyqtSignal()
    open_data_dir_requested = pyqtSignal()
    open_log_requested = pyqtSignal()
    memory_fact_added = pyqtSignal(str, str)
    memory_fact_deleted = pyqtSignal(str)
    clear_all_history_requested = pyqtSignal()
    trim_ram_requested = pyqtSignal()
    rebuild_index_requested = pyqtSignal()
    timer_cancel_requested = pyqtSignal()
    macro_added = pyqtSignal(str, str)
    macro_deleted = pyqtSignal(str)
    hud_hidden = pyqtSignal()
    hud_shown = pyqtSignal()
    notch_position_committed = pyqtSignal(int, int)
    live_talk_toggled = pyqtSignal(bool)
    export_chat_requested = pyqtSignal()

    def __init__(self, ui_cfg: UIConfig) -> None:
        super().__init__(None)
        set_text_scale(float(getattr(ui_cfg, "text_scale", 1.0)))
        self._ui = ui_cfg
        self._base_opacity = float(getattr(ui_cfg, "opacity", 1.0))
        self._drag_offset = None
        self._notch_drag_press: QPoint | None = None
        self._notch_win_press: QPoint | None = None
        self._notch_dragged = False
        self._hiding = False
        self._notch_rect: QRect | None = None
        self._notch_hit_test = None
        self.target_hwnd: int | None = None
        self._attachments: list[str] = []
        self._bubbles: list[ChatBubble] = []
        self._current: ChatBubble | None = None
        self._busy = False
        self._suppress_hide = False
        self._turn_started = 0.0
        self._last_latency = 0.0
        self._voice_state = "idle"
        self._voice_insert: QTextCursor | None = None
        self._history_sessions_cache: list[dict] = []
        self._custom_macros_cache: dict[str, str] = {}
        self.setWindowTitle("Hero")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self._container = QFrame()
        self._container.setObjectName("hudContainer")
        self._container.installEventFilter(self)
        self._bg_source_pixmap: QPixmap | None = None
        self._bg_image_label = QLabel(self._container)
        self._bg_image_label.setGeometry(self._container.rect())
        self._bg_image_label.setScaledContents(False)
        self._bg_image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._bg_opacity = QGraphicsOpacityEffect(self._bg_image_label)
        self._bg_image_label.setGraphicsEffect(self._bg_opacity)
        self._bg_image_label.lower()
        self._bg_image_label.hide()
        self._outer_layout = QVBoxLayout(self)
        self._shadow_effect: QGraphicsDropShadowEffect | None = None
        self._outer_layout.addWidget(self._container)

        root = QVBoxLayout(self._container)
        self._root_layout = root
        self._apply_dock_appearance(self._is_right_docked())
        docked = self._is_right_docked()
        compact = self._is_compact()

        # ---------------------------------------------------------------- header
        header = QHBoxLayout()
        header.setSpacing(5 if (docked or compact) else 6)
        self._header_layout = header
        self._drag_handle = QLabel("⠿")
        self._drag_handle.setCursor(Qt.CursorShape.SizeAllCursor)
        self._drag_handle.setStyleSheet(
            f"color: {ui_cfg.muted_text}; font-size: 12px; padding: 0 2px;"
        )
        self._drag_handle.installEventFilter(self)
        self._drag_handle_in_layout = False
        self._orb = GlowOrb(22 if (docked or compact) else 26)
        header.addWidget(self._orb)
        title = QLabel("HERO")
        title.setStyleSheet(
            "color: #38bdf8;"
            " font-family: 'Agency FB', 'Bahnschrift', 'Consolas', sans-serif;"
            " font-size: 18px; font-weight: 800; letter-spacing: 3.0px;"
            " padding-left: 2px;"
        )
        header.addWidget(title)
        self._provider_badge = QLabel()
        self._provider_badge.setStyleSheet(
            "color: #b7c8f8; font-size: 10px; font-weight: 600;"
            " background: rgba(125, 207, 255, 0.10);"
            " border: 1px solid rgba(125, 207, 255, 0.22);"
            " border-radius: 9px; padding: 2px 7px;"
        )
        if compact:
            self._provider_badge.setMaximumWidth(96)
        elif docked:
            self._provider_badge.setMaximumWidth(104)
        header.addWidget(self._provider_badge)
        header.addStretch(1)

        header_btn_css = (
            "QPushButton { background: rgba(255, 255, 255, 0.055); color: #cbd6f8;"
            " border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 8px;"
            " padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(125, 207, 255, 0.20);"
            " border-color: rgba(125, 207, 255, 0.50); color: #ffffff; }"
            "QPushButton:pressed { background: rgba(125, 207, 255, 0.30); }"
            "QPushButton:checked { background: rgba(122, 162, 247, 0.28);"
            " border-color: rgba(125, 207, 255, 0.58); color: #e8f1ff; }"
        )
        self._info_btn = QPushButton("?")
        self._info_btn.setFixedSize(22, 22)
        self._info_btn.setToolTip("Hero Guide — Requirements, How to Use, Commands & Settings")
        self._info_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._info_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #cbd6f8;"
            " border: none; border-radius: 11px;"
            " font-size: 13px; font-weight: 600; padding: 0; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255, 255, 255, 0.10); }"
        )
        self._info_btn.clicked.connect(self._open_info_guide)
        header.addWidget(self._info_btn)

        self._history_btn = QPushButton("History")
        self._history_btn.setCheckable(True)
        self._history_btn.setToolTip("Browse past chat sessions (Ctrl+H)")
        self._history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._history_btn.setStyleSheet(header_btn_css)
        self._history_btn.clicked.connect(self._toggle_history_panel)
        header.addWidget(self._history_btn)

        self._new_chat_btn = QPushButton("+ New" if (docked or compact) else "+ New Chat")
        self._new_chat_btn.setToolTip("Start a new chat session (Ctrl+N)")
        self._new_chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._new_chat_btn.setStyleSheet(header_btn_css)
        self._new_chat_btn.clicked.connect(self._on_new_chat_clicked)
        header.addWidget(self._new_chat_btn)

        self._terminate_btn = QPushButton("Stop" if (docked or compact) else "⏹ Terminate")
        self._terminate_btn.setToolTip("Terminate currently running command or voice (Ctrl+C / Esc)")
        self._terminate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._terminate_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(255, 255, 255, 0.03);
                color: #6b7499;
                border: 1px solid rgba(255, 255, 255, 0.07);
                border-radius: 7px;
                padding: 3px 8px;
                font-size: 11px;
                font-weight: 500;
            }
            QPushButton:hover:enabled {
                background: rgba(247, 118, 142, 0.30);
                color: #ffffff;
                border-color: #f7768e;
            }
            QPushButton:disabled {
                color: #414868;
                border-color: rgba(255, 255, 255, 0.03);
                background: transparent;
            }
            """
        )
        self._terminate_btn.setEnabled(False)
        if compact:
            self._terminate_btn.hide()
        self._terminate_btn.clicked.connect(self.terminate_requested.emit)
        header.addWidget(self._terminate_btn)

        self._timer_chip = QPushButton("")
        self._timer_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self._timer_chip.setToolTip("Active timer running — click to cancel")
        self._timer_chip.setStyleSheet(
            "QPushButton { background: rgba(122, 162, 247, 0.16); color: #dce6ff;"
            " border: 1px solid rgba(122, 162, 247, 0.38); border-radius: 7px;"
            " padding: 3px 7px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(247, 118, 142, 0.28);"
            " border-color: rgba(247, 118, 142, 0.65); color: #ffffff; }"
        )
        self._timer_chip.hide()
        self._timer_chip.clicked.connect(self.timer_cancel_requested.emit)
        header.addWidget(self._timer_chip)

        self._stats = StatsChip()
        if docked or compact:
            self._stats.hide()
        header.addWidget(self._stats)

        self._settings_btn = QPushButton("⚙")
        self._settings_btn.setFixedSize(24, 24)
        self._settings_btn.setCheckable(True)
        self._settings_btn.setToolTip("Settings (Ctrl+,)")
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.setStyleSheet(
            "QPushButton { background: transparent; color: rgba(190, 202, 232, 0.56);"
            " border: none; border-radius: 6px; padding: 0; margin: 0; font-size: 13px; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.08); color: #ffffff; }"
            "QPushButton:checked { background: rgba(122, 162, 247, 0.18); color: #c0d6ff; }"
            if compact else
            "QPushButton { background: rgba(255, 255, 255, 0.04); color: #9aa5ce;"
            " border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 7px;"
            " padding: 0; margin: 0; font-size: 13px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(122, 162, 247, 0.18);"
            " border-color: rgba(122, 162, 247, 0.40); color: #ffffff; }"
            "QPushButton:checked { background: rgba(122, 162, 247, 0.22);"
            " border-color: rgba(122, 162, 247, 0.48); color: #c0d6ff; }"
        )
        self._settings_btn.clicked.connect(self._toggle_settings_panel)
        header.addWidget(self._settings_btn)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 24)
        close_btn.setToolTip("Hide (Esc)")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #7e88b2;"
            " border: none; border-radius: 12px; padding: 0; margin: 0; font-size: 16px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(247, 118, 142, 0.28); color: #ffffff; }"
        )
        close_btn.clicked.connect(self.hide_animated)
        header.addWidget(close_btn)
        root.addLayout(header)

        # ------------------------------------------------------------- hero area
        self._empty_hint = QWidget()
        self._empty_hint.setObjectName("hero")
        hero = QVBoxLayout(self._empty_hint)
        hero.setContentsMargins(6 if compact else 8, 56 if compact else (22 if docked else 14), 6 if compact else 8, 2 if compact else 8)
        hero.setSpacing(3 if compact else 8)
        hero.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hero_layout = hero

        hero_orb = GlowOrb(20 if compact else (34 if docked else 44))
        hero_orb.setObjectName("heroOrb")
        self._hero_orb = hero_orb
        if compact:
            hero_orb.hide()
        hero_orb_row = QHBoxLayout()
        hero_orb_row.addStretch(1)
        hero_orb_row.addWidget(hero_orb)
        hero_orb_row.addStretch(1)
        hero.addLayout(hero_orb_row)

        hero_title = QLabel(random.choice(_STARTUP_LINES))
        hero_title.setWordWrap(True)
        hero_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hero_title = hero_title
        self._apply_startup_text_style()
        hero.addWidget(hero_title)

        tagline = QLabel("Type, snip, or speak a command.")
        tagline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tagline.setStyleSheet(f"color: {ui_cfg.muted_text}; font-size: 11px;")
        self._hero_tagline = tagline
        if compact:
            tagline.hide()
        hero.addWidget(tagline)

        pills = QHBoxLayout()
        pills.setSpacing(6)
        pills.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill_css = (
            "QPushButton { background: rgba(255, 255, 255, 0.04); color: rgba(200, 212, 240, 0.68);"
            " border: none; border-radius: 9px;"
            " padding: 3px 10px; font-size: 10px; font-weight: 500; }"
            if compact else
            "QPushButton { background: rgba(255, 255, 255, 0.04); color: #9aa5ce;"
            " border: 1px solid rgba(255, 255, 255, 0.09); border-radius: 11px;"
            " padding: 4px 10px; font-size: 11px; font-weight: 500; }"
        ) + (
            "QPushButton:hover { background: rgba(122, 162, 247, 0.16); color: #ffffff; }"
        )
        self._pills_layout = pills
        self._pill_css = pill_css
        self._docked_pills = docked or compact
        self._rebuild_empty_pills()
        hero.addLayout(pills)

        # ------------------------------------------------------------- transcript
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setMinimumHeight(44 if compact else 64)
        self._transcript = QWidget()
        self._transcript.setMinimumWidth(0)
        self._transcript.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._transcript.setStyleSheet(
            "QScrollArea, QWidget { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 5px; margin: 2px 1px; }"
            "QScrollBar::handle:vertical { background: rgba(125, 207, 255, 0.24); border-radius: 2px; min-height: 24px; }"
            "QScrollBar::handle:vertical:hover { background: rgba(125, 207, 255, 0.48); }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }"
        )
        self._transcript_layout = QVBoxLayout(self._transcript)
        self._transcript_layout.setContentsMargins(0, 0, 2, 0)
        self._transcript_layout.setSpacing(6)
        self._transcript_layout.addStretch(1)
        self._transcript_layout.addWidget(self._empty_hint)
        self._transcript_layout.addStretch(1)
        self._transcript_top_idx = 0
        self._transcript_bottom_idx = 2
        self._scroll.setWidget(self._transcript)
        root.addWidget(self._scroll, 1)

        # ----------------------------------------------------------- chat history
        self._history_panel = QWidget()
        self._history_panel.setObjectName("historyPanel")
        history_layout = QVBoxLayout(self._history_panel)
        history_layout.setContentsMargins(0, 2, 0, 2)
        history_layout.setSpacing(6)
        hist_bar = QHBoxLayout()
        hist_title = QLabel("Recent Chats")
        hist_title.setStyleSheet(f"color: {ui_cfg.text}; font-size: 12px; font-weight: 600;")
        hist_bar.addWidget(hist_title)
        hist_bar.addStretch(1)
        hist_export = QPushButton("Export")
        hist_export.setCursor(Qt.CursorShape.PointingHandCursor)
        hist_export.setToolTip("Export active chat to Markdown")
        hist_export.setStyleSheet(header_btn_css)
        hist_export.clicked.connect(self.export_chat_requested.emit)
        hist_bar.addWidget(hist_export)
        hist_back = QPushButton("Back")
        hist_back.setCursor(Qt.CursorShape.PointingHandCursor)
        hist_back.setStyleSheet(header_btn_css)
        hist_back.clicked.connect(lambda: self.show_history_panel(False))
        hist_bar.addWidget(hist_back)
        history_layout.addLayout(hist_bar)

        self._history_search = QLineEdit()
        self._history_search.setPlaceholderText("Search past chats…")
        self._history_search.setClearButtonEnabled(True)
        self._history_search.setStyleSheet(
            "QLineEdit { background: rgba(255, 255, 255, 0.04); color: #e4ebff;"
            " border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 7px;"
            " padding: 4px 8px; font-size: 11px; }"
            "QLineEdit:focus { border-color: rgba(122, 162, 247, 0.55); }"
        )
        self._history_search.textChanged.connect(self._render_chat_history)
        history_layout.addWidget(self._history_search)

        self._history_scroll = QScrollArea()
        self._history_scroll.setWidgetResizable(True)
        self._history_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._history_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._history_list = QWidget()
        self._history_list.setStyleSheet("background: transparent;")
        self._history_list_layout = QVBoxLayout(self._history_list)
        self._history_list_layout.setContentsMargins(0, 0, 2, 0)
        self._history_list_layout.setSpacing(5)
        self._history_list_layout.addStretch(1)
        self._history_scroll.setWidget(self._history_list)
        history_layout.addWidget(self._history_scroll, 1)
        self._history_panel.hide()
        root.addWidget(self._history_panel, 1)

        # --------------------------------------------------------------- settings
        self._settings_panel = self._build_settings_panel(header_btn_css)
        self._settings_panel.hide()
        root.addWidget(self._settings_panel, 1)

        # --------------------------------------------------------- attachment bar
        self._attachment_bar = QWidget()
        self._attachment_layout = QHBoxLayout(self._attachment_bar)
        self._attachment_layout.setContentsMargins(0, 0, 0, 0)
        self._attachment_layout.setSpacing(6)
        self._attachment_layout.addStretch(1)
        self._attachment_bar.hide()
        root.addWidget(self._attachment_bar)

        # --------------------------------------------------------- voice review
        self._voice_review = QWidget()
        review_row = QHBoxLayout(self._voice_review)
        review_row.setContentsMargins(2, 0, 2, 0)
        review_hint = QLabel("Transcript ready — edit below, then Send.")
        review_hint.setStyleSheet("color: #7dcfff; font-size: 11px;")
        review_row.addWidget(review_hint, 1)
        discard = QPushButton("Discard voice")
        discard.clicked.connect(self.voice_discard_requested.emit)
        review_row.addWidget(discard)
        self._voice_review.hide()
        root.addWidget(self._voice_review)

        # ------------------------------------------ inline warning confirmation
        self._confirm_future: asyncio.Future | None = None
        self._inline_confirm = QFrame()
        self._inline_confirm.setObjectName("inlineConfirm")
        self._inline_confirm.setStyleSheet(
            "QFrame#inlineConfirm { background: rgba(224, 175, 104, 0.12);"
            " border: 1px solid rgba(224, 175, 104, 0.42); border-radius: 10px; }"
        )
        conf_lay = QHBoxLayout(self._inline_confirm)
        conf_lay.setContentsMargins(10, 6, 8, 6)
        conf_lay.setSpacing(6)
        self._confirm_label = QLabel()
        self._confirm_label.setWordWrap(True)
        self._confirm_label.setStyleSheet("color: #f7e4be; font-size: 11px; background: transparent; border: none;")
        conf_lay.addWidget(self._confirm_label, 1)
        allow_btn = QPushButton("Allow")
        allow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        allow_btn.setStyleSheet(
            "QPushButton { background: rgba(158, 206, 106, 0.24); color: #e2f7ec;"
            " border: 1px solid rgba(158, 206, 106, 0.55); border-radius: 7px;"
            " padding: 3px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(158, 206, 106, 0.42); color: #ffffff; }"
        )
        allow_btn.clicked.connect(lambda: self._resolve_inline_confirm(True))
        conf_lay.addWidget(allow_btn)
        deny_btn = QPushButton("Deny")
        deny_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        deny_btn.setStyleSheet(
            "QPushButton { background: rgba(247, 118, 142, 0.18); color: #ffd4dc;"
            " border: 1px solid rgba(247, 118, 142, 0.45); border-radius: 7px;"
            " padding: 3px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(247, 118, 142, 0.36); color: #ffffff; }"
        )
        deny_btn.clicked.connect(lambda: self._resolve_inline_confirm(False))
        conf_lay.addWidget(deny_btn)
        self._inline_confirm.hide()
        root.addWidget(self._inline_confirm)

        # ------------------------------------------ inline status/error notice
        self._notice_callback = None
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._hide_inline_notice)
        self._inline_notice = QFrame()
        self._inline_notice.setObjectName("inlineNotice")
        self._inline_notice.setStyleSheet(
            "QFrame#inlineNotice { background: rgba(122, 162, 247, 0.10);"
            " border: 1px solid rgba(122, 162, 247, 0.28); border-radius: 9px; }"
        )
        not_lay = QHBoxLayout(self._inline_notice)
        not_lay.setContentsMargins(9, 5, 6, 5)
        not_lay.setSpacing(6)
        self._notice_label = QLabel()
        self._notice_label.setWordWrap(True)
        self._notice_label.setStyleSheet("color: #d8e2ff; font-size: 11px; background: transparent; border: none;")
        not_lay.addWidget(self._notice_label, 1)
        self._notice_action_btn = QPushButton()
        self._notice_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._notice_action_btn.setStyleSheet(
            "QPushButton { background: rgba(122, 162, 247, 0.22); color: #e8f0ff;"
            " border: none; border-radius: 6px; padding: 2px 8px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(122, 162, 247, 0.42); color: #ffffff; }"
        )
        self._notice_action_btn.clicked.connect(self._trigger_notice_action)
        self._notice_action_btn.hide()
        not_lay.addWidget(self._notice_action_btn)
        not_close = QPushButton("×")
        not_close.setFixedSize(18, 18)
        not_close.setCursor(Qt.CursorShape.PointingHandCursor)
        not_close.setStyleSheet(
            "QPushButton { background: transparent; color: #8c96bd; border: none; border-radius: 9px; font-size: 12px; padding: 0; }"
            "QPushButton:hover { background: rgba(255,255,255,0.10); color: #ffffff; }"
        )
        not_close.clicked.connect(self._hide_inline_notice)
        not_lay.addWidget(not_close)
        self._inline_notice.hide()
        root.addWidget(self._inline_notice)

        # ------------------------------------------ inline running apps switcher
        self._live_apps_cache: list[dict] = []
        self._inline_apps_panel = QFrame()
        self._inline_apps_panel.setObjectName("inlineAppsPanel")
        self._inline_apps_panel.setStyleSheet(
            "QFrame#inlineAppsPanel { background: rgba(255, 255, 255, 0.04);"
            " border: none; border-radius: 9px; }"
        )
        iap_lay = QHBoxLayout(self._inline_apps_panel)
        iap_lay.setContentsMargins(8, 4, 6, 4)
        iap_lay.setSpacing(5)
        self._inline_apps_row = QHBoxLayout()
        self._inline_apps_row.setContentsMargins(0, 0, 0, 0)
        self._inline_apps_row.setSpacing(4)
        iap_lay.addLayout(self._inline_apps_row, 1)
        iap_close = QPushButton("×")
        iap_close.setFixedSize(18, 18)
        iap_close.setCursor(Qt.CursorShape.PointingHandCursor)
        iap_close.setStyleSheet(
            "QPushButton { background: transparent; color: #8c96bd; border: none; border-radius: 9px; font-size: 12px; padding: 0; }"
            "QPushButton:hover { background: rgba(255,255,255,0.10); color: #ffffff; }"
        )
        iap_close.clicked.connect(self._inline_apps_panel.hide)
        iap_lay.addWidget(iap_close)
        self._inline_apps_panel.hide()
        root.addWidget(self._inline_apps_panel)

        # ----------------------------------------------------- unified composer
        self._composer_card = QFrame()
        self._composer_card.setObjectName("composerCard")
        self._composer_card.setStyleSheet(
            """
            QFrame#composerCard {
                background: rgba(18, 24, 42, 0.72);
                border: 1px solid rgba(125, 207, 255, 0.20);
                border-radius: 14px;
            }
            QFrame#composerCard:hover {
                background: rgba(22, 30, 52, 0.84);
                border: 1px solid rgba(125, 207, 255, 0.55);
            }
            """
        )
        card_layout = QVBoxLayout(self._composer_card)
        card_layout.setContentsMargins(8, 3, 8, 4)
        card_layout.setSpacing(2)

        self._input = InputEdit(ui_cfg)
        self._input.submitted.connect(self._submit)
        self._input.escape_pressed.connect(self._escape)
        self._input.image_pasted.connect(self.add_attachment)
        card_layout.addWidget(self._input)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(4)
        ghost_btn_css = (
            "QPushButton { background: transparent; color: #8c99c8;"
            " border: none; border-radius: 7px; padding: 3px 7px; font-size: 11px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(125, 207, 255, 0.14); color: #f4f7ff; }"
            "QPushButton:pressed { background: rgba(125, 207, 255, 0.24); color: #ffffff; }"
            "QPushButton:disabled { color: #454c6b; background: transparent; }"
        )
        self._apps_dot_btn = QPushButton()
        self._apps_dot_btn.setFixedSize(18, 18)
        self._apps_dot_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apps_dot_btn.setToolTip("Running apps · Click to view & prepare Hero")
        self._apps_dot_btn.setIcon(_color_dot_icon("#9ece6a", 10))
        self._apps_dot_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.05); border: none; border-radius: 9px; padding: 0; }"
            "QPushButton:hover { background: rgba(158, 206, 106, 0.22); }"
        )
        self._apps_dot_btn.clicked.connect(self._on_apps_dot_clicked)
        toolbar.addWidget(self._apps_dot_btn)

        self._attach_btn = QPushButton("Attach")
        self._attach_btn.setToolTip("Attach an image or file")
        self._attach_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._attach_btn.setStyleSheet(ghost_btn_css)
        self._attach_btn.clicked.connect(self.attach_requested)
        toolbar.addWidget(self._attach_btn)

        self._snip_btn = QPushButton("Snip")
        self._snip_btn.setToolTip("Snip a screen region (attached to your message)")
        self._snip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._snip_btn.setStyleSheet(ghost_btn_css)
        self._snip_btn.clicked.connect(self.snip_requested)
        toolbar.addWidget(self._snip_btn)

        self._read_btn = QPushButton("Read")
        self._read_btn.setToolTip("Snip a screen region and read its text aloud (screen reader)")
        self._read_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._read_btn.setStyleSheet(ghost_btn_css)
        self._read_btn.clicked.connect(self.read_screen_requested)
        toolbar.addWidget(self._read_btn)

        self._mic_btn = QPushButton("Mic")
        self._mic_btn.setToolTip("Record with Gemini; pause to finish. Hold Ctrl+Shift+V for push-to-talk.")
        self._mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mic_btn.setStyleSheet(ghost_btn_css)
        self._mic_btn.clicked.connect(self.mic_requested.emit)
        toolbar.addWidget(self._mic_btn)

        self._wake_btn = QPushButton("Wake: off")
        self._wake_btn.setCheckable(True)
        self._wake_btn.setToolTip(
            "Opt in to local 'hey hero' detection. Only activated recordings go to Gemini."
        )
        self._wake_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._wake_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.03); color: #95a4d4;"
            " border: 1px solid rgba(255,255,255,0.07); border-radius: 8px; padding: 3px 8px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(125,207,255,0.16); border-color: rgba(125,207,255,0.40); color: #ffffff; }"
            "QPushButton:checked { color: #9ce6ff; background: rgba(125,207,255,0.22); border-color: rgba(125,207,255,0.55); }"
            "QPushButton:disabled { color: #454c6b; background: transparent; border-color: transparent; }"
        )
        self._wake_btn.toggled.connect(self.wake_toggled.emit)
        toolbar.addWidget(self._wake_btn)

        self._live_btn = QPushButton("Live")
        self._live_btn.setCheckable(True)
        self._live_btn.setToolTip("Live Talk: auto-listen for follow-ups after Hero replies")
        self._live_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._live_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.03); color: #95a4d4;"
            " border: 1px solid rgba(255,255,255,0.07); border-radius: 8px; padding: 3px 8px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(158,206,106,0.18); border-color: rgba(158,206,106,0.45); color: #ffffff; }"
            "QPushButton:checked { color: #c7f29b; background: rgba(158,206,106,0.24); border-color: rgba(158,206,106,0.58); }"
            "QPushButton:disabled { color: #454c6b; background: transparent; border-color: transparent; }"
        )
        self._live_btn.toggled.connect(self.live_talk_toggled.emit)
        toolbar.addWidget(self._live_btn)

        toolbar.addStretch(1)

        self._send_btn = QPushButton("Send  ↵")
        self._send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_accent_styles(ui_cfg.accent)
        self._send_btn.clicked.connect(self._submit)
        toolbar.addWidget(self._send_btn)
        card_layout.addLayout(toolbar)
        root.addWidget(self._composer_card)

        # ------------------------------------------------------ slim status row
        self._footer_bar = QWidget()
        footer = QHBoxLayout(self._footer_bar)
        footer.setContentsMargins(2, 0, 2, 0)
        footer.setSpacing(6)
        self._mic_device = QComboBox()
        self._mic_device.setMaximumWidth(96 if compact else (104 if docked else 160))
        self._mic_device.setToolTip("Select the actual microphone, not Stereo Mix (PC playback).")
        self._mic_device.setStyleSheet(
            "QComboBox { color: #6b769e; background: transparent; border: none;"
            " padding: 1px 4px; font-size: 10px; }"
            "QComboBox::drop-down { border: none; width: 14px; }"
            "QComboBox QAbstractItemView { color: #c0caf5; background: #151a2b;"
            " border: 1px solid rgba(255,255,255,0.12); selection-background-color: #2c3554; }"
        )
        self._mic_device.currentIndexChanged.connect(self._select_microphone)
        footer.addWidget(self._mic_device)

        self._voice_cancel_btn = QPushButton("Cancel")
        self._voice_cancel_btn.setStyleSheet(
            "QPushButton { color: #f7768e; background: rgba(247,118,142,0.12);"
            " border: none; border-radius: 5px; padding: 1px 6px; font-size: 10px; }"
            "QPushButton:hover { background: rgba(247,118,142,0.25); color: #ffffff; }"
        )
        self._voice_cancel_btn.clicked.connect(self.voice_cancel_requested.emit)
        self._voice_cancel_btn.hide()
        footer.addWidget(self._voice_cancel_btn)

        self._voice_meter = QProgressBar()
        self._voice_meter.setRange(0, 100)
        self._voice_meter.setTextVisible(False)
        self._voice_meter.setFixedSize(40, 4)
        self._voice_meter.setStyleSheet(
            "QProgressBar { border: none; background: #292e42; border-radius: 2px; }"
            "QProgressBar::chunk { background: #7dcfff; border-radius: 2px; }"
        )
        self._voice_meter.hide()
        footer.addWidget(self._voice_meter)

        self._equalizer = EqualizerBars()
        footer.addWidget(self._equalizer)
        self._rec_label = QLabel("REC")
        self._rec_label.setStyleSheet(
            "color: #f7768e; font-size: 10px; font-weight: 700;"
        )
        self._rec_label.hide()
        footer.addWidget(self._rec_label)

        self._voice_label = QLabel("Cloud voice · wake off")
        self._voice_label.setWordWrap(True)
        self._voice_label.setStyleSheet("color: #5e698e; font-size: 10px;")
        footer.addWidget(self._voice_label, 1)

        self._status = QLabel()
        self._status.setStyleSheet("color: #5e698e; font-size: 10px;")
        footer.addWidget(self._status)
        root.addWidget(self._footer_bar)
        self._sync_footer_visibility()

        self._toast = ToastNotification(self._container, ui_cfg.accent)
        self._size_grip = QSizeGrip(self._container)
        self._size_grip.setVisible(self._is_manual())
        self._size_grip_in_layout = False
        self._grip_row = QHBoxLayout()
        self._grip_row.addStretch(1)
        self._grip_row.addWidget(self._size_grip)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(max(120, int(ui_cfg.fade_ms)))
        self._fade.setEasingCurve(QEasingCurve.Type.OutExpo)
        self._fade.finished.connect(self._fade_done)

        self._slide_anim = QPropertyAnimation(self, b"pos", self)
        self._slide_anim.setDuration(max(150, int(ui_cfg.fade_ms) + 30))
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutExpo)

        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self._escape)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._on_new_chat_clicked)
        QShortcut(QKeySequence("Ctrl+H"), self, activated=self._toggle_history_panel)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self._toggle_settings_panel)
        self.installEventFilter(self)
        self._set_provider_badge("#7dcfff", "Connecting…")
        self._orb.set_mode("idle")
        QTimer.singleShot(0, self._sync_height)
        self._apply_window_mode()
        self._apply_opacity(self._base_opacity)
        self._apply_background()

    # ------------------------------------------------------------------ helpers
    def _use_suggestion(self, prompt: str) -> None:
        self._input.setPlainText(prompt)
        self._submit()

    def _focus_input(self, *, force: bool = False) -> None:
        if not self.isVisible() or QApplication.activeModalWidget() is not None:
            return
        try:
            if self._mic_device.view().isVisible():
                return
        except Exception:
            pass
        fw = QApplication.focusWidget()
        if not force and isinstance(fw, (QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox)):
            return
        if fw is not self._input or force:
            self._input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
            try:
                cur = self._input.textCursor()
                cur.movePosition(cur.MoveOperation.End)
                self._input.setTextCursor(cur)
            except Exception:
                pass

    def eventFilter(self, obj, event) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.WindowActivate, QEvent.Type.Show) and obj is self:
            QTimer.singleShot(0, self._focus_input)
        elif etype == QEvent.Type.WindowDeactivate and obj is self:
            if callable(self._notch_hit_test) and self._notch_hit_test():
                return super().eventFilter(obj, event)
            if (
                getattr(self._ui, "auto_hide", True)
                and not self._suppress_hide
                and self._voice_state not in ("recording", "transcribing")
                and QApplication.activeModalWidget() is None
                and self.isVisible()
            ):
                self.hide_animated()
        if obj is getattr(self, "_container", None) and etype == QEvent.Type.Resize:
            self._layout_bg_image()
        if obj is getattr(self, "_container", None) and not self._is_manual() and not self._is_right_docked():
            if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if event.position().y() <= 44:
                    self._notch_drag_press = event.globalPosition().toPoint()
                    self._notch_win_press = self.pos()
                    self._notch_dragged = False
                    return True
            elif (
                etype == QEvent.Type.MouseMove
                and self._notch_drag_press is not None
                and self._notch_win_press is not None
                and (event.buttons() & Qt.MouseButton.LeftButton)
            ):
                cur = event.globalPosition().toPoint()
                delta = cur - self._notch_drag_press
                if delta.manhattanLength() >= 6:
                    self._notch_dragged = True
                if self._notch_dragged:
                    scr = QGuiApplication.screenAt(cur) or QGuiApplication.primaryScreen()
                    if scr is not None:
                        geo = scr.availableGeometry()
                        scr_geo = scr.geometry()
                        nx = max(geo.left(), min(geo.right() - self.width() + 1, self._notch_win_press.x() + delta.x()))
                        center_x = geo.center().x() - self.width() // 2
                        if abs(nx - center_x) <= 22:
                            nx = center_x
                        self.move(nx, scr_geo.top())
                return True
            elif etype == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton and self._notch_drag_press is not None:
                was_drag = self._notch_dragged
                self._notch_drag_press = None
                self._notch_win_press = None
                self._notch_dragged = False
                if was_drag:
                    scr = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
                    if scr is not None:
                        geo = scr.availableGeometry()
                        center_x = geo.center().x() - self.width() // 2
                        if abs(self.x() - center_x) <= 22:
                            self.notch_position_committed.emit(-1, -1)
                        else:
                            self.notch_position_committed.emit(self.geometry().center().x(), 0)
                else:
                    self.hide_animated()
                return True
        if obj is getattr(self, "_drag_handle", None) and self._is_manual():
            if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if etype == QEvent.Type.MouseMove and (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                return True
            if etype == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                return True
        return super().eventFilter(obj, event)

    def suppress_hide(self, flag: bool) -> None:
        self._suppress_hide = flag

    def toggle(self) -> None:
        if self.isVisible() and not self._hiding and self.isActiveWindow():
            self.hide_animated()
        else:
            self.show_animated()

    def remember_target_window(self, hwnd: int) -> None:
        """Remember only external app windows; rejected handles keep the old target."""
        if not isinstance(hwnd, int) or isinstance(hwnd, bool) or hwnd <= 0:
            return
        try:
            import win32gui
            import win32process

            if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                return
            _, process_id = win32process.GetWindowThreadProcessId(hwnd)
            if not process_id or process_id == os.getpid():
                return
            if hwnd == win32gui.GetDesktopWindow() or win32gui.GetClassName(hwnd) in {
                "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
            }:
                return
        except Exception:
            # A disappearing foreground window must not break HUD activation.
            return
        self.target_hwnd = hwnd

    def _sync_footer_visibility(self) -> None:
        if not hasattr(self, "_footer_bar"):
            return
        if self._is_compact():
            active_voice = self._voice_state not in ("idle", "")
            self._footer_bar.setVisible(active_voice)
            self._terminate_btn.setVisible(self._busy or self._voice_state in ("recording", "transcribing"))
        else:
            self._footer_bar.setVisible(True)
            self._terminate_btn.setVisible(True)

    def _is_manual(self) -> bool:
        return bool(getattr(self._ui, "manual_window", False))

    def _is_right_docked(self) -> bool:
        return (not self._is_manual()) and getattr(self._ui, "dock_side", "center") == "right"

    def _is_compact(self) -> bool:
        return (
            not self._is_manual()
            and not self._is_right_docked()
            and (int(getattr(self._ui, "width", 760)) <= 560 or int(getattr(self._ui, "max_height", 600)) <= 420)
        )

    def set_notch_hit_test(self, fn) -> None:
        self._notch_hit_test = fn

    def set_notch_anchor(self, rect: QRect | None) -> None:
        self._notch_rect = QRect(rect) if rect is not None else None

    def follow_notch(self, rect: QRect) -> None:
        self.set_notch_anchor(rect)
        if self.isVisible() and not self._hiding and not self._is_manual() and not self._is_right_docked():
            self._slide_anim.stop()
            self.move(self._notch_dropdown_pos())

    def _notch_dropdown_pos(self, screen=None) -> QPoint:
        scr = screen
        if scr is None and self._notch_rect is not None and not self._notch_rect.isNull():
            scr = QGuiApplication.screenAt(self._notch_rect.center())
        if scr is None:
            scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        geo = scr.availableGeometry()
        scr_geo = scr.geometry()
        if self._notch_rect is not None and not self._notch_rect.isNull():
            anchor_cx = self._notch_rect.center().x()
        else:
            anchor_cx = geo.center().x()
        x = max(geo.left(), min(geo.right() - self.width() + 1, anchor_cx - self.width() // 2))
        y = scr_geo.top()
        return QPoint(x, y)

    def _dock_geometry(self, screen=None) -> QRect:
        scr = screen or QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        geo = scr.availableGeometry()
        ratio = float(getattr(self._ui, "dock_width_ratio", 0.29))
        top_off = max(0, int(getattr(self._ui, "dock_top_offset", 42)))
        top_off = min(top_off, max(0, geo.height() - 360))
        width = min(geo.width(), max(420, int(round(geo.width() * ratio))))
        height = max(360, geo.height() - top_off)
        return QRect(geo.right() - width + 1, geo.top() + top_off, width, height)

    def show_animated(self) -> None:
        # Capture before show/raise/activate (including hotkey, tray and voice).
        try:
            import win32gui

            self.remember_target_window(win32gui.GetForegroundWindow())
        except Exception:
            pass
        self._hiding = False
        self._fade.setEasingCurve(QEasingCurve.Type.OutExpo)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutExpo)
        self._fade.stop()
        self._slide_anim.stop()
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        notch_target_pos: QPoint | None = None
        if self._is_manual():
            saved_w = int(getattr(self._ui, "manual_width", 0) or 0)
            saved_h = int(getattr(self._ui, "manual_height", 0) or 0)
            saved_x = int(getattr(self._ui, "manual_x", 0) or 0)
            saved_y = int(getattr(self._ui, "manual_y", 0) or 0)
            if saved_w > 0 and saved_h > 0:
                self.resize(saved_w, saved_h)
            else:
                self.resize(520, 640)
            if saved_x > 0 or saved_y > 0:
                self.move(saved_x, saved_y)
            else:
                geo = screen.availableGeometry()
                self.move(geo.center().x() - self.width() // 2, geo.top() + int(geo.height() * 0.18))
            self._sync_height(screen)
        elif self._is_right_docked():
            dock_rect = self._dock_geometry(screen)
            self.setFixedSize(dock_rect.width(), dock_rect.height())
            self._sync_height(screen)
            self.move(dock_rect.topLeft())
        else:
            self._sync_height(screen)
            notch_target_pos = self._notch_dropdown_pos(screen)
            if int(getattr(self._ui, "fade_ms", 0)) > 0:
                self.move(notch_target_pos.x(), notch_target_pos.y() - 22)
            else:
                self.move(notch_target_pos)
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self.activateWindow()
        try:
            import ctypes
            import win32gui
            import win32process

            hwnd = int(self.winId())
            fg = win32gui.GetForegroundWindow()
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
            attached = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, True))
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, False)
        except Exception:
            pass
        self._focus_input(force=True)
        QTimer.singleShot(30, lambda: self._focus_input(force=True))
        QTimer.singleShot(max(90, int(getattr(self._ui, "fade_ms", 140) or 0) + 30), lambda: self._focus_input(force=True))
        apply_windows_glass(int(self.winId()))
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(self._base_opacity)
        self._fade.start()
        if notch_target_pos is not None and int(getattr(self._ui, "fade_ms", 0)) > 0:
            self._slide_anim.setDuration(int(getattr(self._ui, "fade_ms", 130)))
            self._slide_anim.setStartValue(QPoint(notch_target_pos.x(), notch_target_pos.y() - 22))
            self._slide_anim.setEndValue(notch_target_pos)
            self._slide_anim.start()
        self.hud_shown.emit()

    def hide_animated(self) -> None:
        if not self.isVisible() or self._hiding:
            return
        self._hiding = True
        self._resolve_inline_confirm(False)
        if self._voice_state in ("recording", "transcribing"):
            self.voice_cancel_requested.emit()
        self._fade.stop()
        self._slide_anim.stop()
        self._fade.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _fade_done(self) -> None:
        if self._hiding or self.windowOpacity() <= 0.01:
            self._hiding = False
            self.hide()
            self.setWindowOpacity(self._base_opacity)
            self.hud_hidden.emit()

    # ------------------------------------------------------------------- turns
    def _submit(self) -> None:
        if self._busy or self._voice_state in ("recording", "transcribing"):
            return
        text = self._input.toPlainText().strip()
        if not text and not self._attachments:
            return
        attachments = list(self._attachments)
        self._voice_insert = None
        if text:
            self._input.record_history(text)
        self._input.clear()
        self.clear_attachments()
        self.add_user_message(text, attachments)
        self._turn_started = time.monotonic()
        self.submitted.emit(text or "(see attached media)", attachments)

    def submit_text(self, text: str) -> None:
        self._input.setPlainText(text)
        self._submit()

    def add_user_message(self, text: str, attachments: list[str]) -> None:
        self._empty_hint.hide()
        bubble = ChatBubble("user", self._ui)
        bubble.set_text(text)
        for path in attachments:
            bubble.add_attachment(path)
        self._add_bubble(bubble)

    def begin_assistant(self) -> ChatBubble:
        bubble = ChatBubble("assistant", self._ui)
        bubble.set_status("Thinking…")
        self._current = bubble
        self._orb.set_mode("thinking")
        self._add_bubble(bubble)
        return bubble

    def on_text_delta(self, delta: str) -> None:
        if self._current is None:
            self.begin_assistant()
        self._orb.set_mode("streaming")
        self._current.append_delta(delta)
        self._scroll_bottom_soon()

    def on_restart_stream(self) -> None:
        if self._current is not None:
            self._transcript_layout.removeWidget(self._current)
            self._current.deleteLater()
            self._bubbles.remove(self._current)
            self._current = None
        self.begin_assistant()

    def on_finished(self, full_text: str) -> None:
        if self._current is not None:
            self._current.finish(full_text)
            self._current.set_status("")
            if self._turn_started:
                self._last_latency = time.monotonic() - self._turn_started
                self._current.set_meta(f"{self._last_latency:.1f}s")
        self.set_busy(False)
        self._orb.set_mode("idle")
        self._scroll_bottom_soon()

    def on_tool_start(self, name: str, summary: str) -> None:
        if self._current is not None:
            friendly = {
                "type_text": "Typing…",
                "type_keys": "Pressing key…",
                "launch_application": "Opening app…",
                "open_item": "Opening…",
                "control_system": "Updating setting…",
                "control_window": "Adjusting window…",
                "send_shortcut": "Running shortcut…",
                "click_object": "Clicking…",
                "mouse_click": "Clicking…",
                "capture_screen": "Taking screenshot…",
                "timer_reminder": "Setting timer…",
                "web_search": "Searching…",
                "web_research": "Searching web…",
                "calculator_convert": "Calculating…",
                "project_summary": "Inspecting folder…",
                "record_screen": "Recording screen…",
                "pick_color": "Picking color…",
                "media_toolkit": "Converting media…",
                "qr_tool": "Processing QR…",
                "translate_screen_or_text": "Translating…",
                "manage_files": "Managing files…",
                "send_hotkey": "Sending hotkey…",
                "launch_workspace": "Launching workspace…",
                "save_screen_image": "Downloading image…",
                "bluetooth_devices": "Checking Bluetooth…",
                "wifi_devices": "Checking Wi-Fi…",
                "audio_devices": "Switching audio…",
                "schedule_action": "Scheduling action…",
                "inspect_pc": "Inspecting PC…",
                "pc_control": "Adjusting PC…",
                "skydive_pilot": "Piloting screen…",
                "skydive_overlay": "Pointing on screen…",
                "coding_sessions": "Checking coding sessions…",
            }.get(name, f"Working on {name.replace('_', ' ')}…")
            self._current.set_status(friendly)
        self._orb.set_mode("thinking")

    def on_tool_done(self, name: str, ok: bool, summary: str) -> None:
        if self._current is not None:
            self._current.set_status("" if ok else "Couldn't complete that", error=not ok)

    def on_error(self, message: str, offer_retry: bool) -> None:
        if self._current is not None:
            self._current.finish()
            self._current.set_status("request failed", error=True)
        self.set_busy(False)
        self._orb.set_mode("idle")
        first_line = message.splitlines()[0] if message else "Request failed."
        if offer_retry:
            label, action = "Retry with Offline Model", self.retry_offline_requested.emit
        else:
            label, action = "Retry", self.retry_requested.emit
        self._show_inline_notice(
            first_line[:220], action_label=label, callback=action, timeout_ms=12000
        )

    def _show_inline_notice(
        self,
        text: str,
        action_label: str | None = None,
        callback=None,
        timeout_ms: int = 4000,
    ) -> None:
        self._notice_timer.stop()
        self._notice_label.setText(str(text or ""))
        self._notice_callback = callback
        if action_label:
            self._notice_action_btn.setText(action_label)
            self._notice_action_btn.show()
        else:
            self._notice_action_btn.hide()
        self._inline_notice.show()
        self._sync_height_soon()
        if timeout_ms > 0:
            self._notice_timer.start(timeout_ms)

    def _trigger_notice_action(self) -> None:
        cb = self._notice_callback
        self._hide_inline_notice()
        if callable(cb):
            cb()

    def _hide_inline_notice(self) -> None:
        self._notice_timer.stop()
        self._notice_callback = None
        if not self._inline_notice.isHidden():
            self._inline_notice.hide()
            self._sync_height_soon()

    def _resolve_inline_confirm(self, allowed: bool) -> None:
        fut = getattr(self, "_confirm_future", None)
        self._confirm_future = None
        if hasattr(self, "_inline_confirm") and not self._inline_confirm.isHidden():
            self._inline_confirm.hide()
            self._sync_height_soon()
        if fut is not None and not fut.done():
            fut.set_result(bool(allowed))

    async def confirm_inline(self, title: str, message: str) -> bool:
        """Ask for permission cleanly inside Hero's HUD with no modal popup window."""
        self._resolve_inline_confirm(False)
        clean_title = (title or "").strip()
        clean_msg = (message or "").strip()
        prompt = f"{clean_title}: {clean_msg}" if (clean_title and clean_msg) else (clean_msg or clean_title or "Allow action?")
        self._confirm_label.setText(prompt)
        self._inline_confirm.show()
        if not self.isVisible():
            self.show_animated()
        self._sync_height_soon()
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._confirm_future = fut
        try:
            return bool(await fut)
        finally:
            if self._confirm_future is fut:
                self._confirm_future = None
            if not self._inline_confirm.isHidden():
                self._inline_confirm.hide()
                self._sync_height_soon()

    def _on_apps_dot_clicked(self) -> None:
        self.apps_dot_requested.emit()
        if hasattr(self, "_inline_apps_panel"):
            if self._inline_apps_panel.isVisible():
                self._inline_apps_panel.hide()
            else:
                self._render_inline_apps()
                self._inline_apps_panel.show()
            self._sync_height_soon()

    def set_apps_dot_visible(self, visible: bool) -> None:
        if hasattr(self, "_apps_dot_btn"):
            self._apps_dot_btn.setVisible(bool(visible))
        if not visible and hasattr(self, "_inline_apps_panel") and not self._inline_apps_panel.isHidden():
            self._inline_apps_panel.hide()

    def set_live_apps(self, apps: list[dict]) -> None:
        self._live_apps_cache = list(apps or [])
        has_active = any(a.get("is_active") for a in self._live_apps_cache)
        col = "#9ece6a" if has_active else "#7dcfff"
        if hasattr(self, "_apps_dot_btn"):
            self._apps_dot_btn.setIcon(_color_dot_icon(col, 10))
            active = next((a for a in self._live_apps_cache if a.get("is_active")), self._live_apps_cache[0] if self._live_apps_cache else None)
            if active:
                self._apps_dot_btn.setToolTip(f"Live: {active.get('name')} ({len(self._live_apps_cache)} running) · Click to switch")
            else:
                self._apps_dot_btn.setToolTip("Running apps · Click to view")
        if hasattr(self, "_inline_apps_panel") and self._inline_apps_panel.isVisible():
            self._render_inline_apps()

    def _render_inline_apps(self) -> None:
        while self._inline_apps_row.count():
            it = self._inline_apps_row.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not self._live_apps_cache:
            empty = QLabel("No desktop apps open")
            empty.setStyleSheet("color: #7e89b3; font-size: 10px;")
            self._inline_apps_row.addWidget(empty)
            self._inline_apps_row.addStretch(1)
            return
        for app in self._live_apps_cache[:5]:
            hwnd = int(app.get("hwnd") or 0)
            name = str(app.get("name") or "App")
            if len(name) > 13:
                name = name[:12].rstrip() + "…"
            is_act = bool(app.get("is_active"))
            btn = QPushButton(name)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(str(app.get("title") or name))
            btn.setStyleSheet(
                f"QPushButton {{ background: {'rgba(158, 206, 106, 0.18)' if is_act else 'rgba(255,255,255,0.06)'};"
                f" color: {'#e2f7ec' if is_act else '#cfd8f6'}; border: none; border-radius: 6px;"
                " padding: 2px 7px; font-size: 10px; font-weight: 500; }"
                "QPushButton:hover { background: rgba(122, 162, 247, 0.28); color: #ffffff; }"
            )
            btn.clicked.connect(lambda _=False, h=hwnd: (self._inline_apps_panel.hide(), self.inline_app_selected.emit(h), self._sync_height_soon()))
            self._inline_apps_row.addWidget(btn)
        self._inline_apps_row.addStretch(1)

    def set_active_app_label(self, app_name: str, category: str = "") -> None:
        clean = (app_name or "").strip()
        if hasattr(self, "_input"):
            self._input.setPlaceholderText(f"Ask Hero ({clean})…" if clean else "Ask Hero anything…")
        if hasattr(self, "_provider_badge"):
            self._provider_badge.setToolTip(
                f"Prepared for {clean} ({category or 'app'})" if clean else ""
            )

    def show_toast(self, text: str) -> None:
        self._show_inline_notice(text, timeout_ms=4000)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._send_btn.setEnabled(not busy and self._voice_state not in ("recording", "transcribing"))
        self._mic_btn.setEnabled(not busy and self._voice_state != "transcribing")
        self._terminate_btn.setEnabled(busy or self._voice_state in ("recording", "transcribing"))
        self._sync_footer_visibility()
        if busy:
            self._terminate_btn.setStyleSheet(
                """
                QPushButton {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                        stop:0 rgba(247, 118, 142, 0.35),
                        stop:1 rgba(247, 118, 142, 0.18));
                    color: #ff8fa3;
                    border: 1px solid #f7768e;
                    border-top: 1px solid #ffa5b6;
                    border-radius: 9px;
                    padding: 4px 12px;
                    font-size: 11px;
                    font-weight: 700;
                }
                QPushButton:hover {
                    background: rgba(247, 118, 142, 0.50);
                    color: #ffffff;
                }
                """
            )
            self._status.setText("Working…")
            self._orb.set_mode("thinking")
        else:
            self._orb.set_mode("streaming" if self._voice_state in ("recording", "transcribing") else "idle")
            self._terminate_btn.setStyleSheet(
                """
                QPushButton {
                    background: rgba(255, 255, 255, 0.03);
                    color: #6b7499;
                    border: 1px solid rgba(255, 255, 255, 0.07);
                    border-radius: 7px;
                    padding: 3px 8px;
                    font-size: 11px;
                    font-weight: 500;
                }
                QPushButton:hover:enabled {
                    background: rgba(247, 118, 142, 0.30);
                    color: #ffffff;
                    border-color: #f7768e;
                }
                QPushButton:disabled {
                    color: #414868;
                    border-color: rgba(255, 255, 255, 0.03);
                    background: transparent;
                }
                """
            )
            self._status.setText(
                f"{self._last_latency:.1f}s" if self._last_latency else ""
            )

    def _escape(self) -> None:
        if self._voice_state in ("recording", "transcribing"):
            self.voice_cancel_requested.emit()
        else:
            self.hide_animated()

    def _select_microphone(self, index: int) -> None:
        name = self._mic_device.itemData(index)
        if name is not None:
            self.microphone_selected.emit(str(name))

    def configure_microphones(self, names: list[str], selected: str, enabled: bool = True) -> None:
        self._mic_device.blockSignals(True)
        self._mic_device.clear()
        self._mic_device.addItem("Auto microphone", "")
        for name in names:
            self._mic_device.addItem(name, name)
        self._mic_device.setCurrentIndex(max(0, self._mic_device.findData(selected)))
        self._mic_device.blockSignals(False)
        self._mic_device.setEnabled(enabled)
        self._mic_btn.setEnabled(enabled)
        self._wake_btn.setEnabled(enabled)

    def set_wake_enabled(self, enabled: bool) -> None:
        self._wake_btn.blockSignals(True)
        self._wake_btn.setChecked(enabled)
        self._wake_btn.setText("Wake: on" if enabled else "Wake: off")
        self._wake_btn.blockSignals(False)

    def set_live_talk_enabled(self, enabled: bool) -> None:
        self._live_btn.blockSignals(True)
        self._live_btn.setChecked(enabled)
        self._live_btn.setText("Live: on" if enabled else "Live")
        self._live_btn.blockSignals(False)

    def set_voice_state(self, state: str) -> None:
        self._voice_state = state
        active = state in ("recording", "transcribing")
        self._voice_review.setVisible(state == "review")
        self._voice_cancel_btn.setVisible(active)
        self._voice_meter.setVisible(state == "recording")
        self._mic_device.setEnabled(not active)
        self._mic_btn.setText("Stop" if state == "recording" else "Mic")
        self._mic_btn.setEnabled(not self._busy and state != "transcribing")
        self._send_btn.setEnabled(not self._busy and not active)
        self._terminate_btn.setEnabled(self._busy or active)
        labels = {
            "idle": "Cloud voice · wake off",
            "arming": "Starting local wake listener…",
            "listening": "Say hey hero · local listening",
            "paused": "Wake paused while replying",
            "recording": "Recording · pause to finish",
            "transcribing": "Transcribing with Gemini…",
            "review": "Review first · nothing sent to chat",
        }
        self._voice_label.setText(labels.get(state, state))
        self.set_recording(state == "recording")
        if state in ("recording", "transcribing"):
            self._orb.set_mode("streaming")
        elif self._busy:
            self._orb.set_mode("thinking")
        else:
            self._orb.set_mode("idle")
        self._sync_footer_visibility()
        self._sync_height_soon()

    def set_voice_level(self, level: float) -> None:
        self._voice_meter.setValue(int(max(0, min(1, level)) * 100))

    def set_voice_duration(self, seconds: float) -> None:
        if self._voice_state == "recording":
            self._rec_label.setText(f"REC {seconds:.1f}s")

    def draft_text(self) -> str:
        return self._input.toPlainText()

    def set_draft_text(self, text: str) -> None:
        self._voice_insert = None
        self._input.setPlainText(text)
        cursor = self._input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self._input.setTextCursor(cursor)
        self._input.setFocus()

    def insert_voice_transcript(self, text: str) -> None:
        # Append to the *current* document, never an old recording snapshot.
        cursor = self._input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        start = cursor.position()
        prefix = "\n" if self._input.toPlainText() else ""
        cursor.insertText(prefix + text)
        end = cursor.position()
        selection = QTextCursor(self._input.document())
        selection.setPosition(start)
        selection.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        selection.setKeepPositionOnInsert(True)
        self._voice_insert = selection
        self._input.setTextCursor(cursor)
        self._input.setFocus()

    def discard_voice_transcript(self) -> None:
        if self._voice_insert is not None:
            self._voice_insert.removeSelectedText()
            self._voice_insert = None

    def set_recording(self, recording: bool) -> None:
        self._rec_label.setVisible(recording)
        self._equalizer.set_active(recording)
        if not recording:
            self._rec_label.setText("REC")

    def set_provider(self, label: str) -> None:
        docked = self._is_right_docked()
        if label.startswith("gemini"):
            model = label.split(":", 1)[1] if ":" in label else "gemini"
            if docked and model.startswith("gemini-"):
                model = model[len("gemini-"):]
            self._set_provider_badge("#9ece6a", model if docked else f"Gemini · {model}")
        elif label.startswith("ollama"):
            model = label.split(":", 1)[1] if ":" in label else "local"
            self._set_provider_badge("#e0af68", f"Offline · {model}")
        else:
            self._set_provider_badge("#f7768e", "Offline" if docked else "No provider configured")

    def _set_provider_badge(self, color: str, text: str) -> None:
        self._provider_badge.setText(
            f'<span style="color:{color};">●</span> {text}'
        )

    def set_status(self, text: str) -> None:
        self._status.setText(text)

    # ------------------------------------------------------------- attachments
    def add_attachment(self, path: str) -> None:
        if path in self._attachments:
            return
        self._attachments.append(path)
        chip = QFrame()
        chip.setStyleSheet(
            "QFrame { background: rgba(30,34,54,0.9);"
            f" border: 1px solid {self._ui.border}; border-radius: 8px; }}"
        )
        row = QHBoxLayout(chip)
        row.setContentsMargins(6, 4, 4, 4)
        row.setSpacing(6)
        file = Path(path)
        thumb = QLabel()
        has_thumb = False
        if file.suffix.lower() in _IMAGE_SUFFIXES:
            pixmap = QPixmap(path)
            if not pixmap.isNull():
                has_thumb = True
                thumb.setPixmap(
                    pixmap.scaled(
                        36, 36,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        if not has_thumb:
            thumb.setText(file.suffix.upper() or "FILE")
            thumb.setStyleSheet(f"color: {self._ui.accent}; font-size: 9px;")
        row.addWidget(thumb)
        name = QLabel(file.name[:22] + ("…" if len(file.name) > 22 else ""))
        name.setStyleSheet(f"color: {self._ui.text}; font-size: 11px;")
        name.setToolTip(path)
        row.addWidget(name)
        remove = QPushButton("×")
        remove.setFixedSize(20, 20)
        remove.setStyleSheet("padding: 0; border: none;")
        remove.clicked.connect(lambda: self._remove_attachment(path, chip))
        row.addWidget(remove)
        self._attachment_layout.insertWidget(self._attachment_layout.count() - 1, chip)
        self._attachment_bar.show()
        self._sync_height_soon()

    def _remove_attachment(self, path: str, chip: QFrame) -> None:
        if path in self._attachments:
            self._attachments.remove(path)
        chip.deleteLater()
        if not self._attachments:
            self._attachment_bar.hide()
        self._sync_height_soon()

    def clear_attachments(self) -> None:
        self._attachments.clear()
        while self._attachment_layout.count() > 1:
            item = self._attachment_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._attachment_bar.hide()

    # ------------------------------------------------------------ appearance & layout
    def _apply_dock_appearance(self, docked: bool) -> None:
        if docked:
            dock_rect = self._dock_geometry()
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setFixedSize(dock_rect.width(), dock_rect.height())
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
            radius_css = (
                "background: #0e1017;"
                " border: 1px solid rgba(255, 255, 255, 0.08); border-right: none;"
                " border-top-left-radius: 12px; border-bottom-left-radius: 12px;"
                " border-top-right-radius: 0px; border-bottom-right-radius: 0px;"
            )
            btn_css = (
                "QPushButton { background: transparent; color: #8c96bd;"
                " border: none; border-radius: 7px;"
                " padding: 4px 7px; font-size: 11px; font-weight: 500; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 0.07); color: #eef2ff; }"
                "QPushButton:pressed { background: rgba(122, 162, 247, 0.18); }"
                "QPushButton:disabled { color: #454c6b; background: transparent; }"
            )
            self._container.setGraphicsEffect(None)
            self._shadow_effect = None
        else:
            combined_notch = not self._is_manual()
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setFixedWidth(self._ui.width + 28)
            self.setMaximumHeight(self._ui.max_height + (14 if combined_notch else 28))
            self._outer_layout.setContentsMargins(14, 0 if combined_notch else 14, 14, 14)
            bg_raw = str(getattr(self._ui, "background", "#16161e") or "#16161e").strip()
            bg_col = QColor(bg_raw) if bg_raw.lower() != "#16161e" else QColor(9, 11, 18)
            if not bg_col.isValid():
                bg_col = QColor(9, 11, 18)
            if combined_notch:
                radius_css = (
                    f"background: rgba({bg_col.red()}, {bg_col.green()}, {bg_col.blue()}, 245);"
                    " border: none;"
                    " border-top-left-radius: 0px; border-top-right-radius: 0px;"
                    " border-bottom-left-radius: 18px; border-bottom-right-radius: 18px;"
                )
            else:
                bd_raw = str(getattr(self._ui, "border", "") or "").strip()
                bd_col = QColor(bd_raw)
                bd_css = (
                    f"rgba({bd_col.red()}, {bd_col.green()}, {bd_col.blue()}, 190)"
                    if bd_col.isValid() and bd_raw.lower() != "#292e42"
                    else "rgba(255, 255, 255, 0.10)"
                )
                bg_f = QColor(bg_raw) if bg_raw.lower() != "#16161e" else QColor(15, 18, 28)
                if not bg_f.isValid():
                    bg_f = QColor(15, 18, 28)
                radius_css = (
                    f"background: rgba({bg_f.red()}, {bg_f.green()}, {bg_f.blue()}, 240);"
                    f" border: 1px solid {bd_css};"
                    " border-radius: 16px;"
                )
            btn_css = (
                "QPushButton { background: rgba(255, 255, 255, 0.04); color: #9aa5ce;"
                " border: 1px solid rgba(255, 255, 255, 0.07); border-radius: 8px;"
                " padding: 4px 10px; font-size: 11px; font-weight: 500; }"
                "QPushButton:hover { background: rgba(122, 162, 247, 0.16);"
                " border-color: rgba(122, 162, 247, 0.40); color: #ffffff; }"
                "QPushButton:pressed { background: rgba(122, 162, 247, 0.28); }"
                "QPushButton:disabled { color: #4a5275; border-color: rgba(255, 255, 255, 0.03); background: transparent; }"
            )
            if combined_notch:
                self._container.setGraphicsEffect(None)
                self._shadow_effect = None
            else:
                shadow = QGraphicsDropShadowEffect(self)
                shadow.setBlurRadius(20)
                shadow.setOffset(0, 4)
                shadow.setColor(QColor(0, 0, 0, 180))
                self._container.setGraphicsEffect(shadow)
                self._shadow_effect = shadow
        self._container.setStyleSheet(
            f"""
            QFrame#hudContainer {{
                {radius_css}
            }}
            QLabel {{ background: transparent; border: none; }}
            {btn_css}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollArea > QWidget > QWidget {{ background: transparent; }}
            QScrollBar:vertical {{
                background: transparent; width: 6px; margin: 4px 0;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(122, 162, 247, 0.30); border-radius: 3px;
                min-height: 28px;
            }}
            QScrollBar::handle:vertical:hover {{ background: rgba(122, 162, 247, 0.65); }}
            QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
            QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
            """
        )
        compact = self._is_compact() and not docked
        self._root_layout.setContentsMargins(
            12 if (docked or compact) else 16,
            8 if compact else 10,
            12 if (docked or compact) else 16,
            8 if compact else 10,
        )
        self._root_layout.setSpacing(5 if compact else (6 if docked else 8))

    def _apply_accent_styles(self, accent: str) -> None:
        col = accent if (isinstance(accent, str) and accent.startswith("#") and len(accent) in (4, 7)) else "#4f8cff"
        end_raw = getattr(self._ui, "accent_end", "#7c5cff") if hasattr(self, "_ui") else "#7c5cff"
        col_end = end_raw if (isinstance(end_raw, str) and end_raw.startswith("#") and len(end_raw) in (4, 7)) else "#7c5cff"
        use_grad = bool(getattr(self._ui, "gradient_enabled", True)) if hasattr(self, "_ui") else True
        bg_css = (
            f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {col}, stop:1 {col_end})"
            if use_grad else col
        )
        self._send_btn.setStyleSheet(
            f"""
            QPushButton {{
                background: {bg_css};
                color: #ffffff;
                border: 1px solid rgba(173, 210, 255, 0.45);
                border-radius: 10px;
                padding: 5px 15px; font-weight: 700; font-size: 11.5px;
            }}
            QPushButton:hover {{
                background: {bg_css};
                border-color: rgba(255, 255, 255, 0.80);
            }}
            QPushButton:pressed {{
                background: {col};
            }}
            QPushButton:disabled {{
                background: rgba(255, 255, 255, 0.07);
                color: #556085;
                border-color: rgba(255, 255, 255, 0.06);
            }}
            """
        )

    def _apply_text_scale(self, scale: float) -> None:
        scale = min(2.0, max(0.8, float(scale)))
        set_text_scale(scale)
        for widget in self.findChildren(MarkdownView):
            widget.set_text_scale(scale)

    def _on_text_scale_changed(self, _percent: int = 0) -> None:
        self._apply_text_scale(self._set_text_size.value() / 100.0)

    def _apply_window_mode(self) -> None:
        if self._is_manual():
            self.setMinimumSize(320, 220)
            self.setMaximumSize(16777215, 16777215)
            if hasattr(self, "_drag_handle") and not getattr(self, "_drag_handle_in_layout", False):
                self._header_layout.insertWidget(0, self._drag_handle)
                self._drag_handle_in_layout = True
            if hasattr(self, "_drag_handle"):
                self._drag_handle.setVisible(True)
            if hasattr(self, "_size_grip") and not getattr(self, "_size_grip_in_layout", False):
                self._root_layout.addLayout(self._grip_row)
                self._size_grip_in_layout = True
            if hasattr(self, "_size_grip"):
                self._size_grip.setVisible(True)
        else:
            if hasattr(self, "_drag_handle") and getattr(self, "_drag_handle_in_layout", False):
                self._header_layout.removeWidget(self._drag_handle)
                self._drag_handle_in_layout = False
            if hasattr(self, "_drag_handle"):
                self._drag_handle.setVisible(False)
            if hasattr(self, "_size_grip") and getattr(self, "_size_grip_in_layout", False):
                self._root_layout.removeItem(self._grip_row)
                self._size_grip_in_layout = False
            if hasattr(self, "_size_grip"):
                self._size_grip.setVisible(False)

    def _apply_opacity(self, opacity: float | None = None) -> None:
        if opacity is None:
            opacity = float(getattr(self._ui, "opacity", 1.0))
        self._base_opacity = min(1.0, max(0.3, float(opacity)))
        self.setWindowOpacity(self._base_opacity)
        if self._is_manual():
            self.setMinimumSize(320, 220)
            self.setMaximumSize(16777215, 16777215)
            if hasattr(self, "_drag_handle") and not getattr(self, "_drag_handle_in_layout", False):
                self._header_layout.insertWidget(0, self._drag_handle)
                self._drag_handle_in_layout = True
            if hasattr(self, "_drag_handle"):
                self._drag_handle.setVisible(True)
            if hasattr(self, "_size_grip") and not getattr(self, "_size_grip_in_layout", False):
                self._root_layout.addLayout(self._grip_row)
                self._size_grip_in_layout = True
            if hasattr(self, "_size_grip"):
                self._size_grip.setVisible(True)
        else:
            if hasattr(self, "_drag_handle") and getattr(self, "_drag_handle_in_layout", False):
                self._header_layout.removeWidget(self._drag_handle)
                self._drag_handle_in_layout = False
            if hasattr(self, "_drag_handle"):
                self._drag_handle.setVisible(False)
            if hasattr(self, "_size_grip") and getattr(self, "_size_grip_in_layout", False):
                self._root_layout.removeItem(self._grip_row)
                self._size_grip_in_layout = False
            if hasattr(self, "_size_grip"):
                self._size_grip.setVisible(False)

    def _apply_background(
        self,
        path: str | None = None,
        opacity: float | None = None,
    ) -> None:
        if path is None:
            path = str(getattr(self._ui, "bg_image", "") or "").strip()
        else:
            path = str(path or "").strip()
        if opacity is None:
            raw_op = getattr(self._ui, "bg_image_opacity", 0.35)
            opacity = 0.35 if raw_op is None else float(raw_op)
        else:
            opacity = float(opacity)
        opacity = min(1.0, max(0.0, opacity))
        if not path:
            self._bg_source_pixmap = None
            self._bg_image_label.hide()
            if hasattr(self, "_ui"):
                self._ui.bg_image = ""
                self._ui.bg_image_opacity = opacity
            return
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        img = reader.read()
        pixmap = QPixmap.fromImage(img) if not img.isNull() else QPixmap(path)
        if pixmap.isNull():
            self._bg_source_pixmap = None
            self._bg_image_label.hide()
            if hasattr(self, "_ui"):
                self._ui.bg_image = path
                self._ui.bg_image_opacity = opacity
            return
        self._bg_source_pixmap = pixmap
        self._bg_opacity.setOpacity(opacity)
        self._layout_bg_image()
        self._bg_image_label.show()
        self._bg_image_label.lower()
        if hasattr(self, "_ui"):
            self._ui.bg_image = path
            self._ui.bg_image_opacity = opacity

    def _apply_startup_text_style(self, opacity: float | None = None) -> None:
        if not hasattr(self, "_hero_title"):
            return
        if opacity is None:
            raw = getattr(self._ui, "startup_text_opacity", 0.78)
            opacity = 0.78 if raw is None else float(raw)
        opacity = max(0.1, min(1.0, float(opacity)))
        self._ui.startup_text_opacity = opacity
        sz = 16 if self._is_compact() else 18
        self._hero_title.setStyleSheet(
            f"color: rgba(228, 235, 255, {opacity:.2f}); font-size: {sz}px; font-weight: 700;"
        )

    def _layout_bg_image(self) -> None:
        if not hasattr(self, "_bg_image_label") or not hasattr(self, "_container"):
            return
        rect = self._container.rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        self._bg_image_label.setGeometry(rect)
        src = getattr(self, "_bg_source_pixmap", None)
        if src is None or src.isNull():
            return
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        tw = max(1, int(round(rect.width() * dpr)))
        th = max(1, int(round(rect.height() * dpr)))
        scaled = src.scaled(
            tw,
            th,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        sx = max(0, (scaled.width() - tw) // 2)
        sy = max(0, (scaled.height() - th) // 2)
        cropped = scaled.copy(sx, sy, min(tw, scaled.width()), min(th, scaled.height()))
        canvas = QPixmap(tw, th)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        if self._is_right_docked():
            r = 12.0 * dpr
            clip.moveTo(tw, 0.0)
            clip.lineTo(r, 0.0)
            clip.quadTo(0.0, 0.0, 0.0, r)
            clip.lineTo(0.0, th - r)
            clip.quadTo(0.0, th, r, th)
            clip.lineTo(tw, th)
            clip.closeSubpath()
        else:
            r = 16.0 * dpr
            clip.addRoundedRect(QRectF(0.0, 0.0, float(tw), float(th)), r, r)
        painter.setClipPath(clip)
        painter.drawPixmap(0, 0, cropped)
        painter.end()
        canvas.setDevicePixelRatio(dpr)
        self._bg_image_label.setPixmap(canvas)
        self._bg_image_label.lower()

    def _browse_bg_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Background image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self._set_bg_image.setText(path)

    def _clear_bg_image(self) -> None:
        self._set_bg_image.clear()
        self._apply_background(path="", opacity=self._set_bg_opacity.value() / 100.0)

    def _on_bg_image_changed(self, text: str) -> None:
        opacity = (
            self._set_bg_opacity.value() / 100.0
            if hasattr(self, "_set_bg_opacity")
            else None
        )
        self._apply_background(path=text.strip(), opacity=opacity)

    def _apply_background_opacity(self, opacity: float) -> None:
        path = self._set_bg_image.text().strip() if hasattr(self, "_set_bg_image") else None
        self._apply_background(path=path, opacity=opacity)

    @staticmethod
    def _update_swatch_btn(btn: QPushButton | None, hex_value: str) -> None:
        if btn is None:
            return
        col = QColor(hex_value)
        bg = col.name() if col.isValid() else "#16161e"
        btn.setStyleSheet(
            f"QPushButton {{ background: {bg}; border: 1px solid rgba(255, 255, 255, 0.35);"
            " border-radius: 6px; padding: 0; }}"
            "QPushButton:hover { border: 2px solid #ffffff; }"
        )

    def _pick_theme_color(self, attr: str) -> None:
        if not hasattr(self, "_inline_color_panel"):
            return
        if self._inline_color_panel.isVisible() and getattr(self, "_active_color_attr", None) == attr:
            self._inline_color_panel.hide()
            self._active_color_attr = None
            self._sync_height_soon()
            return
        self._active_color_attr = attr
        self._inline_color_title.setText(f"Picking: {attr.replace('_', ' ').title()}")
        edit = getattr(self, f"_set_color_{attr}", None)
        col = QColor(edit.text().strip() if edit is not None else "#7aa2f7")
        if not col.isValid():
            col = QColor("#7aa2f7")
        self._sync_inline_sliders_from_color(col)
        self._inline_color_panel.show()
        self._sync_height_soon()

    def _sync_inline_sliders_from_color(self, col: QColor) -> None:
        h, s, v, _ = col.getHsv()
        for slider, val in (
            (self._cp_hue, max(0, h)),
            (self._cp_sat, s),
            (self._cp_val, max(15, v)),
        ):
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
        self._cp_preview.setStyleSheet(
            f"background: {col.name()}; border: 1px solid rgba(255,255,255,0.32); border-radius: 6px;"
        )

    def _on_inline_slider_changed(self) -> None:
        attr = getattr(self, "_active_color_attr", None)
        if not attr:
            return
        col = QColor.fromHsv(self._cp_hue.value(), self._cp_sat.value(), self._cp_val.value())
        if not col.isValid():
            return
        self._cp_preview.setStyleSheet(
            f"background: {col.name()}; border: 1px solid rgba(255,255,255,0.32); border-radius: 6px;"
        )
        edit = getattr(self, f"_set_color_{attr}", None)
        if edit is not None:
            edit.setText(col.name())

    def _set_active_inline_color(self, hex_value: str) -> None:
        attr = getattr(self, "_active_color_attr", None) or "accent"
        col = QColor(hex_value)
        if not col.isValid():
            return
        self._sync_inline_sliders_from_color(col)
        edit = getattr(self, f"_set_color_{attr}", None)
        if edit is not None:
            edit.setText(col.name())

    def _apply_theme_preset(self, preset: dict[str, str]) -> None:
        for attr in ("background", "border", "accent", "text", "muted_text"):
            val = preset.get(attr)
            edit = getattr(self, f"_set_color_{attr}", None)
            if val and edit is not None:
                edit.setText(val)

    def _apply_theme_color(self, attr: str) -> None:
        if not hasattr(self, "_ui"):
            return
        edit = getattr(self, f"_set_color_{attr}", None)
        if edit is None:
            return
        value = edit.text().strip()
        if not value or not QColor(value).isValid():
            return
        self._update_swatch_btn(getattr(self, f"_set_color_swatch_{attr}", None), value)
        setattr(self._ui, attr, value)
        if attr == "accent":
            self._apply_accent_styles(value)
            if hasattr(self, "_set_accent"):
                self._set_accent.blockSignals(True)
                a_idx = self._set_accent.findData(value)
                if a_idx >= 0:
                    self._set_accent.setCurrentIndex(a_idx)
                else:
                    self._set_accent.setCurrentText(value)
                self._set_accent.blockSignals(False)
        elif attr in ("background", "border"):
            self._apply_dock_appearance(self._is_right_docked())
        self._apply_background()

    def apply_ui_config(self, ui_cfg: UIConfig) -> None:
        self._ui = ui_cfg
        self._apply_text_scale(float(getattr(ui_cfg, "text_scale", 1.0)))
        self._apply_window_mode()
        opacity = float(getattr(ui_cfg, "opacity", 1.0))
        bg_path = str(getattr(ui_cfg, "bg_image", "") or "").strip()
        raw_bg_op = getattr(ui_cfg, "bg_image_opacity", 0.35)
        bg_opacity = 0.35 if raw_bg_op is None else float(raw_bg_op)
        if hasattr(self, "_set_opacity"):
            self._set_opacity.blockSignals(True)
            self._set_opacity.setValue(int(round(opacity * 100)))
            self._set_opacity.blockSignals(False)
        if hasattr(self, "_set_bg_image"):
            self._set_bg_image.blockSignals(True)
            self._set_bg_image.setText(bg_path)
            self._set_bg_image.blockSignals(False)
        if hasattr(self, "_set_bg_opacity"):
            self._set_bg_opacity.blockSignals(True)
            self._set_bg_opacity.setValue(int(round(bg_opacity * 100)))
            self._set_bg_opacity.blockSignals(False)
        raw_st_op = getattr(ui_cfg, "startup_text_opacity", 0.78)
        st_opacity = 0.78 if raw_st_op is None else float(raw_st_op)
        if hasattr(self, "_set_startup_opacity"):
            self._set_startup_opacity.blockSignals(True)
            self._set_startup_opacity.setValue(int(round(st_opacity * 100)))
            self._set_startup_opacity.blockSignals(False)
        self._apply_opacity(opacity)
        self._apply_background(path=bg_path, opacity=bg_opacity)
        self._apply_startup_text_style(st_opacity)
        docked = self._is_right_docked()
        compact = self._is_compact()
        self._provider_badge.setMaximumWidth(96 if compact else (104 if docked else 16777215))
        self._new_chat_btn.setText("+ New" if (docked or compact) else "+ New Chat")
        self._terminate_btn.setText("Stop" if (docked or compact) else "⏹ Terminate")
        self._stats.setVisible(not (docked or compact))
        self._mic_device.setMaximumWidth(96 if compact else (104 if docked else 160))
        self._apply_accent_styles(ui_cfg.accent)
        self._apply_dock_appearance(docked)
        self._docked_pills = docked or compact
        if hasattr(self, "_hero_orb"):
            self._hero_orb.setVisible(not compact)
        if hasattr(self, "_hero_title"):
            self._hero_title.setText("How can I help?" if compact else "Ask Hero")
        if hasattr(self, "_hero_tagline"):
            self._hero_tagline.setVisible(not compact)
        self._sync_footer_visibility()
        self._rebuild_empty_pills()
        if not docked:
            min_h = 54 if compact else 76
            self._scroll.setMinimumHeight(min_h)
            self._history_panel.setMinimumHeight(min_h)
            self._settings_panel.setMinimumHeight(min_h)
        self._sync_height()
        if self.isVisible():
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            if docked:
                self.move(self._dock_geometry(screen).topLeft())
            else:
                self.move(self._notch_dropdown_pos(screen))

    # ------------------------------------------------------------ transcript & history
    def _on_new_chat_clicked(self) -> None:
        self.show_history_panel(False)
        self.show_settings_panel(False)
        self.new_chat_requested.emit()

    def _open_info_guide(self) -> None:
        from pathlib import Path
        import webbrowser

        guide = Path(__file__).resolve().parents[1] / "hero_guide.html"
        if guide.is_file():
            webbrowser.open(guide.as_uri())

    def _toggle_history_panel(self) -> None:
        want_show = self._history_panel.isHidden()
        if want_show:
            self.chat_history_requested.emit()
        self.show_history_panel(want_show)

    def show_history_panel(self, visible: bool) -> None:
        if visible:
            self._settings_panel.hide()
            self._settings_btn.blockSignals(True)
            self._settings_btn.setChecked(False)
            self._settings_btn.blockSignals(False)
        self._history_panel.setVisible(visible)
        self._scroll.setVisible(not visible and self._settings_panel.isHidden())
        self._history_btn.blockSignals(True)
        self._history_btn.setChecked(visible)
        self._history_btn.blockSignals(False)
        self._sync_height_soon()

    # ------------------------------------------------------------------ settings
    def _build_settings_panel(self, header_btn_css: str) -> QWidget:
        panel = QWidget()
        panel.setObjectName("settingsPanel")
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 2, 0, 2)
        outer.setSpacing(6)

        top_bar = QHBoxLayout()
        top_title = QLabel("Settings")
        top_title.setStyleSheet(f"color: {self._ui.text}; font-size: 12px; font-weight: 600;")
        top_bar.addWidget(top_title)
        top_bar.addStretch(1)

        reset_btn = QPushButton("Reset")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.setToolTip("Reset form fields to Hero defaults")
        reset_btn.setStyleSheet(header_btn_css)
        reset_btn.clicked.connect(self._reset_settings_defaults)
        top_bar.addWidget(reset_btn)

        save_btn = QPushButton("Save")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(
            "QPushButton { background: #7aa2f7; color: #0b0d14; border: none;"
            " border-radius: 7px; padding: 3px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #8eb2ff; }"
        )
        save_btn.clicked.connect(self._emit_settings_save)
        top_bar.addWidget(save_btn)

        back_btn = QPushButton("Back")
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setStyleSheet(header_btn_css)
        back_btn.clicked.connect(lambda: self.show_settings_panel(False))
        top_bar.addWidget(back_btn)
        outer.addLayout(top_bar)

        # Category pills bar
        tab_bar = QHBoxLayout()
        tab_bar.setContentsMargins(0, 0, 0, 0)
        tab_bar.setSpacing(3)
        self._settings_tab_btns: list[QPushButton] = []
        self._settings_stack = _AutoFitStack()
        self._settings_stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        tab_btn_css = (
            "QPushButton { background: transparent; color: #7e89b3;"
            " border: 1px solid transparent; border-radius: 7px;"
            " padding: 3px 6px; font-size: 11px; font-weight: 500; }"
            "QPushButton:hover { color: #e4ebff; background: rgba(255,255,255,0.05); }"
            "QPushButton:checked { background: rgba(122,162,247,0.16);"
            " border-color: rgba(122,162,247,0.38); color: #ffffff; }"
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._settings_scroll = scroll

        body = QWidget()
        body.setStyleSheet(
            """
            QWidget { background: transparent; }
            QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit {
                background: rgba(255, 255, 255, 0.04);
                color: #e4ebff;
                border: 1px solid rgba(255, 255, 255, 0.09);
                border-radius: 7px;
                padding: 4px 8px;
                font-size: 11px;
            }
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {
                border-color: rgba(122, 162, 247, 0.55);
            }
            QComboBox QAbstractItemView {
                color: #e4ebff; background: #141826;
                border: 1px solid rgba(255,255,255,0.12);
                selection-background-color: #2b3556;
            }
            QCheckBox {
                color: #d5ddfa; font-size: 11px; spacing: 7px;
            }
            QCheckBox::indicator {
                width: 14px; height: 14px; border-radius: 4px;
                border: 1px solid rgba(255,255,255,0.22);
                background: rgba(255,255,255,0.03);
            }
            QCheckBox::indicator:checked {
                background: #7aa2f7; border-color: #7aa2f7;
            }
            """
        )
        self._settings_body = body
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 2, 4, 2)
        body_layout.setSpacing(4)
        body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        body_layout.addWidget(self._settings_stack)

        def _lbl(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setStyleSheet("color: #9aa5ce; font-size: 11px;")
            return lab

        def _make_card(parent_layout: QVBoxLayout, heading: str = "") -> QFormLayout:
            if heading:
                h = QLabel(heading.upper())
                h.setStyleSheet("color: #7aa2f7; font-size: 10px; font-weight: 700; padding-top: 4px;")
                parent_layout.addWidget(h)
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background: rgba(255, 255, 255, 0.025);"
                " border: 1px solid rgba(255, 255, 255, 0.06); border-radius: 10px; }"
            )
            fl = QFormLayout(card)
            fl.setContentsMargins(10, 8, 10, 8)
            fl.setSpacing(6)
            fl.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            parent_layout.addWidget(card)
            return fl

        def _make_tab(name: str) -> QVBoxLayout:
            idx = len(self._settings_tab_btns)
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(tab_btn_css)
            btn.clicked.connect(lambda _=False, i=idx: self._switch_settings_tab(i))
            self._settings_tab_btns.append(btn)
            tab_bar.addWidget(btn)
            page = QWidget()
            page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
            pl = QVBoxLayout(page)
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(6)
            pl.setAlignment(Qt.AlignmentFlag.AlignTop)
            self._settings_stack.addWidget(page)
            return pl

        # ---------------- Tab 0: General
        p_gen = _make_tab("General")
        f_ui = _make_card(p_gen, "Window & Dock")
        self._set_dock_side = QComboBox()
        self._set_dock_side.addItem("Top Notch Dropdown", "center")
        f_ui.addRow(_lbl("Layout"), self._set_dock_side)

        self._set_text_size = QSpinBox()
        self._set_text_size.setRange(80, 200)
        self._set_text_size.setSingleStep(5)
        self._set_text_size.setSuffix(" %")
        self._set_text_size.setValue(
            int(round(float(getattr(self._ui, "text_scale", 1.0)) * 100))
        )
        self._set_text_size.valueChanged.connect(self._on_text_scale_changed)
        f_ui.addRow(_lbl("Text size"), self._set_text_size)

        self._set_manual_window = QCheckBox("Manual move/resize")
        self._set_manual_window.toggled.connect(lambda: self._apply_window_mode())
        f_ui.addRow(_lbl("Manual window"), self._set_manual_window)

        self._set_opacity = QSpinBox()
        self._set_opacity.setRange(30, 100)
        self._set_opacity.setSuffix(" %")
        self._set_opacity.setValue(int(round(float(getattr(self._ui, "opacity", 1.0)) * 100)))
        self._set_opacity.valueChanged.connect(
            lambda v: self._apply_opacity(v / 100.0)
        )
        f_ui.addRow(_lbl("Opacity"), self._set_opacity)

        bg_row = QHBoxLayout()
        self._set_bg_image = QLineEdit()
        self._set_bg_image.setPlaceholderText("Path to background image (optional)")
        self._set_bg_image.setText(str(getattr(self._ui, "bg_image", "") or ""))
        self._set_bg_image.textChanged.connect(self._on_bg_image_changed)
        bg_browse = QPushButton("Browse…")
        bg_browse.clicked.connect(self._browse_bg_image)
        bg_clear = QPushButton("Clear")
        bg_clear.setToolTip("Remove background image")
        bg_clear.clicked.connect(self._clear_bg_image)
        bg_row.addWidget(self._set_bg_image, 1)
        bg_row.addWidget(bg_browse)
        bg_row.addWidget(bg_clear)
        f_ui.addRow(_lbl("Background image"), bg_row)

        self._set_bg_opacity = QSpinBox()
        self._set_bg_opacity.setRange(0, 100)
        self._set_bg_opacity.setSuffix(" %")
        self._set_bg_opacity.setToolTip("Background image visibility / transparency (0% = transparent, 100% = solid)")
        raw_bg_op = getattr(self._ui, "bg_image_opacity", 0.35)
        self._set_bg_opacity.setValue(int(round((0.35 if raw_bg_op is None else float(raw_bg_op)) * 100)))
        self._set_bg_opacity.valueChanged.connect(
            lambda v: self._apply_background_opacity(v / 100.0)
        )
        f_ui.addRow(_lbl("BG image opacity"), self._set_bg_opacity)

        self._set_startup_opacity = QSpinBox()
        self._set_startup_opacity.setRange(10, 100)
        self._set_startup_opacity.setSuffix(" %")
        self._set_startup_opacity.setToolTip("Startup greeting & facts text opacity (10% = faint, 100% = solid)")
        raw_st_op = getattr(self._ui, "startup_text_opacity", 0.78)
        self._set_startup_opacity.setValue(int(round((0.78 if raw_st_op is None else float(raw_st_op)) * 100)))
        self._set_startup_opacity.valueChanged.connect(
            lambda v: self._apply_startup_text_style(v / 100.0)
        )
        f_ui.addRow(_lbl("Startup text opacity"), self._set_startup_opacity)

        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(0, 0, 0, 0)
        theme_row.setSpacing(4)
        for preset in _THEME_PRESETS:
            t_btn = QPushButton(preset["name"])
            t_btn.setIcon(_color_dot_icon(preset["accent"], 10))
            t_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            t_btn.setToolTip(f"Apply {preset['name']} theme palette")
            t_btn.setStyleSheet(
                f"QPushButton {{ background: {preset['background']}; color: {preset['text']};"
                f" border: 1px solid {preset['border']}; border-radius: 7px;"
                " padding: 3px 7px; font-size: 10px; font-weight: 500; }"
                f"QPushButton:hover {{ border-color: {preset['accent']}; color: #ffffff; }}"
            )
            t_btn.clicked.connect(lambda _=False, p=preset: self._apply_theme_preset(p))
            theme_row.addWidget(t_btn)
        theme_row.addStretch(1)
        f_ui.addRow(_lbl("Themes"), theme_row)

        quick_dots: dict[str, tuple[str, ...]] = {
            "background": ("#0b0d14", "#16161e", "#0f1814", "#16121f", "#1a1216"),
            "accent": ("#7aa2f7", "#7dcfff", "#bb9af7", "#9ece6a", "#e0af68", "#f7768e"),
        }
        for attr, label in (
            ("background", "Background"),
            ("border", "Border"),
            ("accent", "Accent"),
            ("text", "Text"),
            ("muted_text", "Muted text"),
        ):
            cur_val = str(getattr(self._ui, attr, "") or "")
            c_row = QHBoxLayout()
            c_row.setContentsMargins(0, 0, 0, 0)
            c_row.setSpacing(5)

            swatch = QPushButton()
            swatch.setFixedSize(28, 22)
            swatch.setCursor(Qt.CursorShape.PointingHandCursor)
            swatch.setToolTip(f"Click to pick {label.lower()} color visually")
            self._update_swatch_btn(swatch, cur_val)
            swatch.clicked.connect(lambda _=False, a=attr: self._pick_theme_color(a))
            setattr(self, f"_set_color_swatch_{attr}", swatch)
            c_row.addWidget(swatch)

            edit = QLineEdit(cur_val)
            edit.setPlaceholderText("#rrggbb")
            edit.setMaximumWidth(84)
            setattr(self, f"_set_color_{attr}", edit)
            edit.textChanged.connect(lambda _=None, a=attr: self._apply_theme_color(a))
            c_row.addWidget(edit)

            for dot_hex in quick_dots.get(attr, ()):
                dot = QPushButton()
                dot.setFixedSize(16, 16)
                dot.setCursor(Qt.CursorShape.PointingHandCursor)
                dot.setToolTip(dot_hex)
                dot.setStyleSheet(
                    f"QPushButton {{ background: {dot_hex}; border: 1px solid rgba(255,255,255,0.28);"
                    " border-radius: 8px; padding: 0; }}"
                    "QPushButton:hover { border: 2px solid #ffffff; }"
                )
                dot.clicked.connect(lambda _=False, e=edit, hx=dot_hex: e.setText(hx))
                c_row.addWidget(dot)

            c_row.addStretch(1)
            f_ui.addRow(_lbl(label), c_row)

        # Inline visual color picker embedded inside Settings (no popup window)
        self._active_color_attr: str | None = None
        self._inline_color_panel = QFrame()
        self._inline_color_panel.setObjectName("inlineColorPanel")
        self._inline_color_panel.setStyleSheet(
            "QFrame#inlineColorPanel { background: rgba(255, 255, 255, 0.04);"
            " border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 10px; }"
        )
        cp_root = QVBoxLayout(self._inline_color_panel)
        cp_root.setContentsMargins(8, 7, 8, 8)
        cp_root.setSpacing(6)

        cp_hdr = QHBoxLayout()
        cp_hdr.setSpacing(6)
        self._inline_color_title = QLabel("Pick a color")
        self._inline_color_title.setStyleSheet("color: #dfe6ff; font-size: 11px; font-weight: 600;")
        cp_hdr.addWidget(self._inline_color_title)
        self._cp_preview = QLabel()
        self._cp_preview.setFixedSize(28, 16)
        cp_hdr.addWidget(self._cp_preview)
        cp_hdr.addStretch(1)
        cp_done = QPushButton("Done")
        cp_done.setCursor(Qt.CursorShape.PointingHandCursor)
        cp_done.setStyleSheet(header_btn_css)
        cp_done.clicked.connect(lambda: (self._inline_color_panel.hide(), setattr(self, "_active_color_attr", None), self._sync_height_soon()))
        cp_hdr.addWidget(cp_done)
        cp_root.addLayout(cp_hdr)

        palette_grid = QGridLayout()
        palette_grid.setSpacing(4)
        swatches = (
            "#090b12", "#0f1420", "#16161e", "#1e2233", "#292e42", "#3b4261",
            "#1a1216", "#171412", "#0f1814", "#16121f", "#142029", "#24293b",
            "#7aa2f7", "#7dcfff", "#bb9af7", "#9ece6a", "#e0af68", "#f7768e",
            "#ff9e64", "#73daca", "#c0caf5", "#eaf0ff", "#9aa5ce", "#565f89",
        )
        for idx_c, hx in enumerate(swatches):
            tile = QPushButton()
            tile.setFixedSize(20, 18)
            tile.setCursor(Qt.CursorShape.PointingHandCursor)
            tile.setToolTip(hx)
            tile.setStyleSheet(
                f"QPushButton {{ background: {hx}; border: 1px solid rgba(255,255,255,0.25);"
                " border-radius: 5px; padding: 0; }}"
                "QPushButton:hover { border: 2px solid #ffffff; }"
            )
            tile.clicked.connect(lambda _=False, c=hx: self._set_active_inline_color(c))
            palette_grid.addWidget(tile, idx_c // 12, idx_c % 12)
        cp_root.addLayout(palette_grid)

        self._cp_hue = QSlider(Qt.Orientation.Horizontal)
        self._cp_hue.setRange(0, 359)
        self._cp_hue.setStyleSheet(
            "QSlider::groove:horizontal { height: 7px; border-radius: 3px;"
            " background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            " stop:0 #ff0000, stop:0.17 #ffff00, stop:0.33 #00ff00,"
            " stop:0.5 #00ffff, stop:0.67 #0000ff, stop:0.83 #ff00ff, stop:1 #ff0000); }"
            "QSlider::handle:horizontal { width: 12px; height: 12px; margin: -3px 0;"
            " border-radius: 6px; background: #ffffff; border: 1px solid #16161e; }"
        )
        self._cp_hue.valueChanged.connect(self._on_inline_slider_changed)

        self._cp_sat = QSlider(Qt.Orientation.Horizontal)
        self._cp_sat.setRange(0, 255)
        self._cp_sat.valueChanged.connect(self._on_inline_slider_changed)

        self._cp_val = QSlider(Qt.Orientation.Horizontal)
        self._cp_val.setRange(15, 255)
        self._cp_val.valueChanged.connect(self._on_inline_slider_changed)

        slider_form = QFormLayout()
        slider_form.setContentsMargins(0, 2, 0, 0)
        slider_form.setSpacing(4)
        slider_form.addRow(_lbl("Hue"), self._cp_hue)
        slider_form.addRow(_lbl("Richness"), self._cp_sat)
        slider_form.addRow(_lbl("Bright"), self._cp_val)
        cp_root.addLayout(slider_form)

        self._inline_color_panel.hide()
        f_ui.addRow("", self._inline_color_panel)

        self._set_width_pct = QSpinBox()
        self._set_width_pct.setRange(20, 50)
        self._set_width_pct.setSuffix("%")
        f_ui.addRow(_lbl("Sidebar width"), self._set_width_pct)

        self._set_top_offset = QSpinBox()
        self._set_top_offset.setRange(0, 200)
        self._set_top_offset.setSuffix(" px")
        f_ui.addRow(_lbl("Top gap"), self._set_top_offset)

        self._set_float_width = QSpinBox()
        self._set_float_width.setRange(420, 1600)
        self._set_float_width.setSuffix(" px")
        self._set_float_width.setValue(int(getattr(self._ui, "width", 760)))
        f_ui.addRow(_lbl("Dropdown width"), self._set_float_width)

        self._set_float_height = QSpinBox()
        self._set_float_height.setRange(220, 1400)
        self._set_float_height.setSuffix(" px")
        self._set_float_height.setValue(int(getattr(self._ui, "max_height", 600)))
        f_ui.addRow(_lbl("Dropdown height"), self._set_float_height)

        self._set_fade_ms = QSpinBox()
        self._set_fade_ms.setRange(0, 1000)
        self._set_fade_ms.setSingleStep(20)
        self._set_fade_ms.setSuffix(" ms")
        f_ui.addRow(_lbl("Fade speed"), self._set_fade_ms)

        self._set_accent = QComboBox()
        self._set_accent.setEditable(True)
        for label, hexcol in (
            ("Hero Blue (#7aa2f7)", "#7aa2f7"),
            ("Cyber Cyan (#7dcfff)", "#7dcfff"),
            ("Lavender (#bb9af7)", "#bb9af7"),
            ("Emerald (#9ece6a)", "#9ece6a"),
            ("Amber (#e0af68)", "#e0af68"),
            ("Rose (#f7768e)", "#f7768e"),
        ):
            self._set_accent.addItem(_color_dot_icon(hexcol), label, hexcol)

        def _on_accent_combo_changed(_idx: int = -1) -> None:
            val = self._set_accent.currentData()
            if not val:
                raw_t = self._set_accent.currentText().strip()
                if raw_t.startswith("#") and QColor(raw_t).isValid():
                    val = raw_t
            if val and hasattr(self, "_set_color_accent"):
                self._set_color_accent.setText(str(val))

        self._set_accent.currentIndexChanged.connect(_on_accent_combo_changed)
        self._set_accent.editTextChanged.connect(lambda _t: _on_accent_combo_changed())
        f_ui.addRow(_lbl("Accent preset"), self._set_accent)

        def _make_color_picker_row(default_hex: str) -> tuple[QHBoxLayout, QLineEdit]:
            row = QHBoxLayout()
            row.setSpacing(5)
            edit = QLineEdit(default_hex)
            edit.setPlaceholderText("#RRGGBB")
            pick = QPushButton("Pick")
            pick.setFixedWidth(48)
            pick.setCursor(Qt.CursorShape.PointingHandCursor)
            pick.setStyleSheet(header_btn_css)
            def _pick(_checked=False, target=edit):
                from PyQt6.QtWidgets import QColorDialog
                cur = QColor(target.text().strip()) if QColor(target.text().strip()).isValid() else QColor(default_hex)
                chosen = QColorDialog.getColor(cur, self, "Pick gradient color")
                if chosen.isValid():
                    target.setText(chosen.name())
            pick.clicked.connect(_pick)
            row.addWidget(edit, 1)
            row.addWidget(pick)
            return row, edit

        self._set_grad_enabled = QCheckBox("Enable gradient color across Hero UI")
        f_ui.addRow("", self._set_grad_enabled)
        grad_end_row, self._set_accent_end = _make_color_picker_row("#7c5cff")
        f_ui.addRow(_lbl("Gradient end"), grad_end_row)

        self._set_notch_grad_enabled = QCheckBox("Dynamic Island gradient color")
        f_ui.addRow("", self._set_notch_grad_enabled)
        n_start_row, self._set_notch_grad_start = _make_color_picker_row("#0b1224")
        f_ui.addRow(_lbl("Island start"), n_start_row)
        n_end_row, self._set_notch_grad_end = _make_color_picker_row("#1a1438")
        f_ui.addRow(_lbl("Island end"), n_end_row)

        self._set_hotkey = QLineEdit()
        self._set_hotkey.setPlaceholderText("ctrl+space")
        f_ui.addRow(_lbl("Summon hotkey"), self._set_hotkey)

        self._set_auto_hide = QCheckBox("Auto-hide when unfocused")
        f_ui.addRow("", self._set_auto_hide)

        gen_actions = QHBoxLayout()
        gen_actions.setSpacing(6)
        shortcut_btn = QPushButton("Desktop Shortcut")
        shortcut_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        shortcut_btn.setStyleSheet(header_btn_css)
        shortcut_btn.setToolTip("Create/repair the single Desktop toggle shortcut (Hero.lnk)")
        shortcut_btn.clicked.connect(self.create_shortcut_requested.emit)
        gen_actions.addWidget(shortcut_btn)

        data_btn = QPushButton("Data Folder")
        data_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        data_btn.setStyleSheet(header_btn_css)
        data_btn.clicked.connect(self.open_data_dir_requested.emit)
        gen_actions.addWidget(data_btn)

        cfg_btn = QPushButton("config.json")
        cfg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cfg_btn.setStyleSheet(header_btn_css)
        cfg_btn.clicked.connect(self.open_config_requested.emit)
        gen_actions.addWidget(cfg_btn)
        gen_actions.addStretch(1)
        p_gen.addLayout(gen_actions)

        # ---------------- Tab 1: AI
        p_ai = _make_tab("AI")
        f_gem = _make_card(p_ai, "Gemini Cloud")
        self._set_gemini_model = QComboBox()
        self._set_gemini_model.setEditable(True)
        for m in ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.7-flash"):
            self._set_gemini_model.addItem(m)
        f_gem.addRow(_lbl("Model"), self._set_gemini_model)

        self._set_thinking = QComboBox()
        for lvl in ("none", "minimal", "low", "medium", "high"):
            self._set_thinking.addItem(lvl, lvl)
        f_gem.addRow(_lbl("Thinking level"), self._set_thinking)

        self._set_fallbacks = QLineEdit()
        self._set_fallbacks.setPlaceholderText("gemini-3.5-flash, gemini-3.6-flash")
        f_gem.addRow(_lbl("Fallbacks"), self._set_fallbacks)

        self._set_req_timeout = QDoubleSpinBox()
        self._set_req_timeout.setRange(5.0, 300.0)
        self._set_req_timeout.setSuffix(" s")
        f_gem.addRow(_lbl("Timeout"), self._set_req_timeout)

        self._set_max_rounds = QSpinBox()
        self._set_max_rounds.setRange(1, 25)
        f_gem.addRow(_lbl("Max tool steps"), self._set_max_rounds)

        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(4)
        self._set_api_key = QLineEdit()
        self._set_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._set_api_key.setPlaceholderText("Gemini API key…")
        key_row.addWidget(self._set_api_key, 1)
        reveal_btn = QPushButton("Show")
        reveal_btn.setCheckable(True)
        reveal_btn.setStyleSheet(header_btn_css)
        reveal_btn.toggled.connect(
            lambda checked, b=reveal_btn: (
                self._set_api_key.setEchoMode(
                    QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
                ),
                b.setText("Hide" if checked else "Show"),
            )
        )
        key_row.addWidget(reveal_btn)
        key_wrap = QWidget()
        key_wrap.setLayout(key_row)
        f_gem.addRow(_lbl("API key"), key_wrap)

        f_oll = _make_card(p_ai, "Local Ollama")
        self._set_ollama_enabled = QCheckBox("Enable offline Ollama fallback")
        f_oll.addRow("", self._set_ollama_enabled)

        self._set_ollama_model = QLineEdit()
        self._set_ollama_model.setPlaceholderText("qwen2.5:1.5b")
        f_oll.addRow(_lbl("Ollama model"), self._set_ollama_model)

        self._set_ollama_host = QLineEdit()
        self._set_ollama_host.setPlaceholderText("http://127.0.0.1:11434")
        f_oll.addRow(_lbl("Ollama host"), self._set_ollama_host)

        from core.compat_client import COMPAT_PROVIDER_PRESETS

        f_comp = _make_card(p_ai, "Free AI Presets & OpenAI-Compatible Fallback")
        self._set_compat_enabled = QCheckBox("Enable free / OpenAI-compatible AI fallback")
        f_comp.addRow("", self._set_compat_enabled)

        self._set_compat_preset = QComboBox()
        self._set_compat_preset.addItem("Custom endpoint", "")
        for p in COMPAT_PROVIDER_PRESETS:
            self._set_compat_preset.addItem(p["name"], p["id"])
        f_comp.addRow(_lbl("Free preset"), self._set_compat_preset)

        self._set_compat_hint = QLabel("Pick a free preset (Groq, OpenRouter, Cerebras, etc.) to auto-fill URL & model.")
        self._set_compat_hint.setWordWrap(True)
        self._set_compat_hint.setStyleSheet("color: #7e89b3; font-size: 10px;")
        f_comp.addRow("", self._set_compat_hint)

        self._set_compat_base_url = QLineEdit()
        self._set_compat_base_url.setPlaceholderText("https://api.groq.com/openai/v1 or https://openrouter.ai/api/v1")
        f_comp.addRow(_lbl("Base URL"), self._set_compat_base_url)

        self._set_compat_model = QLineEdit()
        self._set_compat_model.setPlaceholderText("Comma-separated models for fallback (e.g. openrouter/free)")
        f_comp.addRow(_lbl("Model(s)"), self._set_compat_model)

        comp_key_row = QHBoxLayout()
        comp_key_row.setContentsMargins(0, 0, 0, 0)
        comp_key_row.setSpacing(4)
        self._set_compat_key = QLineEdit()
        self._set_compat_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._set_compat_key.setPlaceholderText("API key (or comma-separated keys; blank for local LM Studio)")
        comp_key_row.addWidget(self._set_compat_key, 1)
        comp_reveal_btn = QPushButton("Show")
        comp_reveal_btn.setCheckable(True)
        comp_reveal_btn.setStyleSheet(header_btn_css)
        comp_reveal_btn.toggled.connect(
            lambda checked, b=comp_reveal_btn: (
                self._set_compat_key.setEchoMode(
                    QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
                ),
                b.setText("Hide" if checked else "Show"),
            )
        )
        comp_key_row.addWidget(comp_reveal_btn)
        comp_key_wrap = QWidget()
        comp_key_wrap.setLayout(comp_key_row)
        f_comp.addRow(_lbl("API key(s)"), comp_key_wrap)

        def _on_compat_preset_changed(_idx: int) -> None:
            pid = self._set_compat_preset.currentData()
            preset = next((item for item in COMPAT_PROVIDER_PRESETS if item["id"] == pid), None)
            if preset is None:
                self._set_compat_hint.setText("Custom OpenAI-compatible Base URL & model.")
                return
            self._set_compat_base_url.setText(preset["base_url"])
            self._set_compat_model.setText(preset["model"])
            self._set_compat_hint.setText(preset["hint"])
            self._set_compat_enabled.setChecked(True)

        self._set_compat_preset.currentIndexChanged.connect(_on_compat_preset_changed)

        # ---------------- Tab 2: Voice
        p_voice = _make_tab("Voice")
        f_in = _make_card(p_voice, "Speech Input")
        self._set_voice_enabled = QCheckBox("Enable voice input & hotkeys")
        f_in.addRow("", self._set_voice_enabled)

        self._set_ptt_hotkey = QLineEdit()
        self._set_ptt_hotkey.setPlaceholderText("ctrl+shift+v")
        f_in.addRow(_lbl("Push-to-talk"), self._set_ptt_hotkey)

        self._set_wake_phrase = QLineEdit()
        self._set_wake_phrase.setPlaceholderText("hey hero")
        f_in.addRow(_lbl("Wake phrase"), self._set_wake_phrase)

        self._set_voice_lang = QComboBox()
        self._set_voice_lang.setEditable(True)
        for lang in ("auto", "en", "ta", "hi", "es", "fr", "de", "ja"):
            self._set_voice_lang.addItem(lang)
        f_in.addRow(_lbl("Language"), self._set_voice_lang)

        self._set_silence_sec = QDoubleSpinBox()
        self._set_silence_sec.setRange(0.4, 10.0)
        self._set_silence_sec.setSingleStep(0.2)
        self._set_silence_sec.setSuffix(" s")
        f_in.addRow(_lbl("Silence pause"), self._set_silence_sec)

        self._set_auto_submit = QCheckBox("Auto-send wake phrase commands")
        f_in.addRow("", self._set_auto_submit)

        f_tts = _make_card(p_voice, "Voice Readback (TTS)")
        self._set_tts_enabled = QCheckBox("Speak replies aloud")
        f_tts.addRow("", self._set_tts_enabled)

        self._set_offline_tts = QCheckBox("Windows offline SAPI fallback")
        f_tts.addRow("", self._set_offline_tts)

        voice_row = QHBoxLayout()
        voice_row.setContentsMargins(0, 0, 0, 0)
        voice_row.setSpacing(4)
        self._set_tts_voice = QComboBox()
        self._set_tts_voice.setEditable(True)
        for v in (
            "en-US-ChristopherNeural",
            "en-US-AriaNeural",
            "en-US-GuyNeural",
            "en-GB-RyanNeural",
            "en-IN-NeerjaNeural",
        ):
            self._set_tts_voice.addItem(v)
        voice_row.addWidget(self._set_tts_voice, 1)
        test_voice_btn = QPushButton("Test")
        test_voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_voice_btn.setStyleSheet(header_btn_css)
        test_voice_btn.setToolTip("Preview this voice aloud")
        test_voice_btn.clicked.connect(
            lambda: self.test_voice_requested.emit(
                self._set_tts_voice.currentText().strip() or "en-US-ChristopherNeural",
                self._set_tts_rate.currentData() or "+0%",
            )
        )
        voice_row.addWidget(test_voice_btn)
        voice_wrap = QWidget()
        voice_wrap.setLayout(voice_row)
        f_tts.addRow(_lbl("Voice"), voice_wrap)

        self._set_tts_rate = QComboBox()
        for r in ("-20%", "-10%", "+0%", "+15%", "+30%"):
            self._set_tts_rate.addItem(r, r)
        f_tts.addRow(_lbl("Speech speed"), self._set_tts_rate)

        # ---------------- Tab 3: Memory & Facts
        p_mem = _make_tab("Memory")
        f_mem = _make_card(p_mem, "Chat Memory")
        self._set_mem_enabled = QCheckBox("Save chat history & semantic memory")
        f_mem.addRow("", self._set_mem_enabled)

        self._set_embed_backend = QComboBox()
        for label, val in (
            ("ONNX int8 (fast, low RAM)", "onnx"),
            ("SentenceTransformers", "sbert"),
            ("Auto", "auto"),
            ("Off (keyword only)", "off"),
        ):
            self._set_embed_backend.addItem(label, val)
        f_mem.addRow(_lbl("Recall engine"), self._set_embed_backend)

        self._set_recall_k = QSpinBox()
        self._set_recall_k.setRange(0, 20)
        f_mem.addRow(_lbl("Recall items"), self._set_recall_k)

        self._set_max_hist = QSpinBox()
        self._set_max_hist.setRange(4, 500)
        f_mem.addRow(_lbl("Context messages"), self._set_max_hist)

        facts_hdr = QLabel("SAVED FACTS & PERMANENT RULES")
        facts_hdr.setStyleSheet("color: #7aa2f7; font-size: 10px; font-weight: 700; padding-top: 4px;")
        p_mem.addWidget(facts_hdr)

        add_fact_row = QHBoxLayout()
        add_fact_row.setSpacing(4)
        self._fact_key_in = QLineEdit()
        self._fact_key_in.setPlaceholderText("key (e.g. shortcut)")
        self._fact_key_in.setMaximumWidth(120)
        self._fact_val_in = QLineEdit()
        self._fact_val_in.setPlaceholderText("permanent fact or rule…")
        add_fact_btn = QPushButton("+ Add")
        add_fact_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_fact_btn.setStyleSheet(header_btn_css)
        add_fact_btn.clicked.connect(self._on_add_fact_clicked)
        add_fact_row.addWidget(self._fact_key_in)
        add_fact_row.addWidget(self._fact_val_in, 1)
        add_fact_row.addWidget(add_fact_btn)
        p_mem.addLayout(add_fact_row)

        self._facts_list_wrap = QWidget()
        self._facts_list_layout = QVBoxLayout(self._facts_list_wrap)
        self._facts_list_layout.setContentsMargins(0, 2, 0, 2)
        self._facts_list_layout.setSpacing(4)
        self._facts_list_layout.addStretch(1)
        p_mem.addWidget(self._facts_list_wrap)

        clear_hist_btn = QPushButton("Clear All Chat History")
        clear_hist_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_hist_btn.setStyleSheet(
            "QPushButton { background: rgba(247,118,142,0.10); color: #ff8fa3;"
            " border: 1px solid rgba(247,118,142,0.28); border-radius: 7px;"
            " padding: 4px 10px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(247,118,142,0.25); color: #ffffff; }"
        )
        clear_hist_btn.clicked.connect(self.clear_all_history_requested.emit)
        p_mem.addWidget(clear_hist_btn)

        # ---------------- Tab 4: Tools & Maintenance
        p_tools = _make_tab("Tools")
        f_tools = _make_card(p_tools, "Execution & Search")
        self._set_confirm_cmds = QCheckBox("Confirm sensitive commands before running")
        f_tools.addRow("", self._set_confirm_cmds)

        self._set_cmd_timeout = QDoubleSpinBox()
        self._set_cmd_timeout.setRange(5.0, 300.0)
        self._set_cmd_timeout.setSuffix(" s")
        f_tools.addRow(_lbl("Command timeout"), self._set_cmd_timeout)

        self._set_max_results = QSpinBox()
        self._set_max_results.setRange(1, 200)
        f_tools.addRow(_lbl("Max search hits"), self._set_max_results)

        tess_row = QHBoxLayout()
        tess_row.setContentsMargins(0, 0, 0, 0)
        tess_row.setSpacing(4)
        self._set_tesseract = QLineEdit()
        self._set_tesseract.setPlaceholderText("Auto / path to tesseract.exe")
        tess_row.addWidget(self._set_tesseract, 1)
        tess_browse = QPushButton("Browse")
        tess_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        tess_browse.setStyleSheet(header_btn_css)
        tess_browse.clicked.connect(self._browse_tesseract)
        tess_row.addWidget(tess_browse)
        tess_wrap = QWidget()
        tess_wrap.setLayout(tess_row)
        f_tools.addRow(_lbl("Tesseract OCR"), tess_wrap)

        roots_hdr = QHBoxLayout()
        roots_lbl = QLabel("INDEXED FOLDERS")
        roots_lbl.setStyleSheet("color: #7aa2f7; font-size: 10px; font-weight: 700;")
        roots_hdr.addWidget(roots_lbl)
        roots_hdr.addStretch(1)
        add_root_btn = QPushButton("+ Folder")
        add_root_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_root_btn.setStyleSheet(header_btn_css)
        add_root_btn.clicked.connect(self._browse_search_root)
        roots_hdr.addWidget(add_root_btn)
        p_tools.addLayout(roots_hdr)

        self._set_search_roots = QTextEdit()
        self._set_search_roots.setAcceptRichText(False)
        self._set_search_roots.setPlaceholderText("One folder path per line…")
        self._set_search_roots.setFixedHeight(84)
        p_tools.addWidget(self._set_search_roots)

        maint_row = QHBoxLayout()
        maint_row.setSpacing(6)
        ram_btn = QPushButton("Clean RAM")
        ram_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ram_btn.setStyleSheet(header_btn_css)
        ram_btn.clicked.connect(self.trim_ram_requested.emit)
        maint_row.addWidget(ram_btn)

        idx_btn = QPushButton("Re-index Files")
        idx_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        idx_btn.setStyleSheet(header_btn_css)
        idx_btn.clicked.connect(self.rebuild_index_requested.emit)
        maint_row.addWidget(idx_btn)

        log_btn = QPushButton("View Log")
        log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        log_btn.setStyleSheet(header_btn_css)
        log_btn.clicked.connect(self.open_log_requested.emit)
        maint_row.addWidget(log_btn)
        maint_row.addStretch(1)
        p_tools.addLayout(maint_row)

        # ---------------- Tab 5: Everyday Features & Custom Macros
        p_feat = _make_tab("Features")
        f_feat = _make_card(p_feat, "Feature Toggles (On / Off)")
        self._set_feat_live_talk = QCheckBox("Live Talk continuous voice loop after reply")
        f_feat.addRow("", self._set_feat_live_talk)
        self._set_feat_dictate_app = QCheckBox("Dictate straight into active app")
        f_feat.addRow("", self._set_feat_dictate_app)
        self._set_feat_notch = QCheckBox("Dynamic Notch Bar (top edge)")
        f_feat.addRow("", self._set_feat_notch)
        self._set_feat_live_apps_dot = QCheckBox("Live Running Apps dot (bottom-left)")
        f_feat.addRow("", self._set_feat_live_apps_dot)
        self._set_feat_mini_orb = QCheckBox("Floating Mini Edge Orb when hidden")
        f_feat.addRow("", self._set_feat_mini_orb)
        self._set_feat_autostart = QCheckBox("Start Hero automatically with Windows")
        f_feat.addRow("", self._set_feat_autostart)

        macros_hdr = QLabel("CUSTOM COMMAND MACROS")
        macros_hdr.setStyleSheet("color: #7aa2f7; font-size: 10px; font-weight: 700; padding-top: 4px;")
        p_feat.addWidget(macros_hdr)

        add_macro_row = QHBoxLayout()
        add_macro_row.setSpacing(4)
        self._macro_trig_in = QLineEdit()
        self._macro_trig_in.setPlaceholderText("trigger (e.g. standup)")
        self._macro_trig_in.setMaximumWidth(120)
        self._macro_cmd_in = QLineEdit()
        self._macro_cmd_in.setPlaceholderText("target command or prompt…")
        add_macro_btn = QPushButton("+ Add")
        add_macro_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_macro_btn.setStyleSheet(header_btn_css)
        add_macro_btn.clicked.connect(self._on_add_macro_clicked)
        add_macro_row.addWidget(self._macro_trig_in)
        add_macro_row.addWidget(self._macro_cmd_in, 1)
        add_macro_row.addWidget(add_macro_btn)
        p_feat.addLayout(add_macro_row)

        self._macros_list_wrap = QWidget()
        self._macros_list_layout = QVBoxLayout(self._macros_list_wrap)
        self._macros_list_layout.setContentsMargins(0, 2, 0, 2)
        self._macros_list_layout.setSpacing(4)
        self._macros_list_layout.addStretch(1)
        p_feat.addWidget(self._macros_list_wrap)

        # ---------------- Tab 6: Advanced Settings
        p_adv = _make_tab("Advanced")
        f_adv = _make_card(p_adv, "Advanced Controls")
        self._set_feat_self_training = QCheckBox("Self-training (learn habits automatically)")
        f_adv.addRow("", self._set_feat_self_training)
        self._set_feat_smart_alerts = QCheckBox("Low battery & high RAM smart alerts")
        f_adv.addRow("", self._set_feat_smart_alerts)
        self._set_feat_idle_unload = QCheckBox("Unload vector memory when idle (lowest RAM)")
        f_adv.addRow("", self._set_feat_idle_unload)
        self._set_feat_confirm_typing = QCheckBox("Confirm before typing text into apps")
        f_adv.addRow("", self._set_feat_confirm_typing)
        self._set_feat_safety_guards = QCheckBox("Strict safety guards")
        f_adv.addRow("", self._set_feat_safety_guards)
        self._set_feat_offline_math = QCheckBox("Instant offline math & unit converter")
        f_adv.addRow("", self._set_feat_offline_math)
        self._set_feat_clipboard_ai = QCheckBox("Quick clipboard fix / translate commands")
        f_adv.addRow("", self._set_feat_clipboard_ai)
        self._set_feat_doc_auto_extract = QCheckBox("Auto-extract attached PDF / DOCX text")
        f_adv.addRow("", self._set_feat_doc_auto_extract)
        self._set_feat_arduino = QCheckBox("Arduino & COM serial port helper")
        f_adv.addRow("", self._set_feat_arduino)

        tab_bar.addStretch(1)
        outer.addLayout(tab_bar)
        self._switch_settings_tab(0)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        return panel

    def _switch_settings_tab(self, index: int) -> None:
        self._settings_stack.setCurrentIndex(index)
        for i in range(self._settings_stack.count()):
            page = self._settings_stack.widget(i)
            if page is not None:
                page.setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Maximum if i == index else QSizePolicy.Policy.Ignored,
                )
        for idx, btn in enumerate(self._settings_tab_btns):
            btn.blockSignals(True)
            btn.setChecked(idx == index)
            btn.blockSignals(False)
        self._settings_stack.updateGeometry()
        self._settings_body.adjustSize()
        if hasattr(self, "_settings_scroll"):
            self._settings_scroll.verticalScrollBar().setValue(0)
        self._sync_height_soon()

    def _on_add_fact_clicked(self) -> None:
        key = self._fact_key_in.text().strip()
        val = self._fact_val_in.text().strip()
        if not key or not val:
            self.show_toast("Enter both a fact key and value.")
            return
        self._fact_key_in.clear()
        self._fact_val_in.clear()
        self.memory_fact_added.emit(key, val)

    def _browse_tesseract(self) -> None:
        self.suppress_hide(True)
        path, _ = QFileDialog.getOpenFileName(
            self, "Select tesseract.exe", str(Path.home()), "Executables (*.exe);;All files (*.*)"
        )
        self.suppress_hide(False)
        if path:
            self._set_tesseract.setText(path)

    def _browse_search_root(self) -> None:
        self.suppress_hide(True)
        folder = QFileDialog.getExistingDirectory(self, "Add indexed folder", str(Path.home()))
        self.suppress_hide(False)
        if folder:
            existing = [ln.strip() for ln in self._set_search_roots.toPlainText().splitlines() if ln.strip()]
            if folder not in existing:
                existing.append(folder)
                self._set_search_roots.setPlainText("\n".join(existing))

    def set_memory_facts(self, facts: dict[str, str]) -> None:
        while self._facts_list_layout.count() > 1:
            item = self._facts_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not facts:
            none_lbl = QLabel("No saved permanent facts yet.")
            none_lbl.setStyleSheet("color: #6b769e; font-size: 11px; padding: 6px;")
            self._facts_list_layout.insertWidget(0, none_lbl)
            return
        for key, value in sorted(facts.items()):
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background: rgba(255,255,255,0.03);"
                " border: 1px solid rgba(255,255,255,0.07); border-radius: 7px; }"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(8, 4, 4, 4)
            row.setSpacing(6)
            short_val = " ".join(str(value).split())
            if len(short_val) > 64:
                short_val = short_val[:61] + "…"
            txt = QLabel(f"{key}: {short_val}")
            txt.setToolTip(f"{key}: {value}")
            txt.setWordWrap(True)
            txt.setStyleSheet("color: #cbd4f7; font-size: 10px;")
            row.addWidget(txt, 1)
            del_b = QPushButton("×")
            del_b.setFixedSize(20, 20)
            del_b.setCursor(Qt.CursorShape.PointingHandCursor)
            del_b.setStyleSheet(
                "QPushButton { background: transparent; border: none; color: #6e78a0;"
                " border-radius: 10px; font-size: 13px; padding: 0; }"
                "QPushButton:hover { background: rgba(247,118,142,0.22); color: #ff8fa3; }"
            )
            del_b.clicked.connect(lambda _=False, k=key: self.memory_fact_deleted.emit(k))
            row.addWidget(del_b)
            self._facts_list_layout.insertWidget(self._facts_list_layout.count() - 1, card)

    def _on_add_macro_clicked(self) -> None:
        trigger = self._macro_trig_in.text().strip()
        cmd = self._macro_cmd_in.text().strip()
        if not trigger or not cmd:
            self.show_toast("Enter both a macro trigger and command.")
            return
        self._macro_trig_in.clear()
        self._macro_cmd_in.clear()
        self.macro_added.emit(trigger, cmd)

    def set_macros(self, macros: dict[str, str]) -> None:
        while self._macros_list_layout.count() > 1:
            item = self._macros_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not macros:
            none_lbl = QLabel("No custom macros saved yet.")
            none_lbl.setStyleSheet("color: #6b769e; font-size: 11px; padding: 6px;")
            self._macros_list_layout.insertWidget(0, none_lbl)
            return
        for trig, cmd in sorted(macros.items()):
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background: rgba(255,255,255,0.03);"
                " border: 1px solid rgba(255,255,255,0.07); border-radius: 7px; }"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(8, 4, 4, 4)
            row.setSpacing(6)
            short_cmd = " ".join(str(cmd).split())
            if len(short_cmd) > 64:
                short_cmd = short_cmd[:61] + "…"
            txt = QLabel(f"{trig} -> {short_cmd}")
            txt.setToolTip(f"{trig} -> {cmd}")
            txt.setWordWrap(True)
            txt.setStyleSheet("color: #cbd4f7; font-size: 10px;")
            row.addWidget(txt, 1)
            del_b = QPushButton("×")
            del_b.setFixedSize(20, 20)
            del_b.setCursor(Qt.CursorShape.PointingHandCursor)
            del_b.setStyleSheet(
                "QPushButton { background: transparent; border: none; color: #6e78a0;"
                " border-radius: 10px; font-size: 13px; padding: 0; }"
                "QPushButton:hover { background: rgba(247,118,142,0.22); color: #ff8fa3; }"
            )
            del_b.clicked.connect(lambda _=False, t=trig: self.macro_deleted.emit(t))
            row.addWidget(del_b)
            self._macros_list_layout.insertWidget(self._macros_list_layout.count() - 1, card)

    def set_active_timer(self, remaining_s: int | None, label: str = "") -> None:
        if remaining_s is None or remaining_s < 0:
            self._timer_chip.hide()
            self._timer_chip.setText("")
            return
        mins, secs = divmod(int(remaining_s), 60)
        hrs, mins = divmod(mins, 60)
        stamp = f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins:02d}:{secs:02d}"
        self._timer_chip.setText(f"⏱ {stamp}")
        tip = f"{label} ({stamp}) — click to cancel" if label else f"Timer {stamp} — click to cancel"
        self._timer_chip.setToolTip(tip)
        if self._timer_chip.isHidden():
            self._timer_chip.show()

    def open_settings(self) -> None:
        self.settings_requested.emit()
        self.show_settings_panel(True)

    def _toggle_settings_panel(self) -> None:
        want_show = self._settings_panel.isHidden()
        if want_show:
            self.settings_requested.emit()
        self.show_settings_panel(want_show)

    def show_settings_panel(self, visible: bool) -> None:
        if visible:
            self._history_panel.hide()
            self._history_btn.blockSignals(True)
            self._history_btn.setChecked(False)
            self._history_btn.blockSignals(False)
        self._settings_panel.setVisible(visible)
        self._scroll.setVisible(not visible and self._history_panel.isHidden())
        self._settings_btn.blockSignals(True)
        self._settings_btn.setChecked(visible)
        self._settings_btn.blockSignals(False)
        self._sync_height_soon()

    def set_settings_values(self, data: dict) -> None:
        ui = data.get("ui", {})
        gem = data.get("gemini", {})
        oll = data.get("ollama", {})
        compat = data.get("compat", {})
        voice = data.get("voice", {})
        mem = data.get("memory", {})
        tools = data.get("tools", {})
        feat = data.get("features", {})

        idx = self._set_dock_side.findData(ui.get("dock_side", "center"))
        if idx >= 0:
            self._set_dock_side.setCurrentIndex(idx)
        self._set_text_size.setValue(int(round(float(ui.get("text_scale", 1.0)) * 100)))
        self._set_manual_window.setChecked(bool(ui.get("manual_window", False)))
        self._set_opacity.setValue(int(round(float(ui.get("opacity", 1.0)) * 100)))
        self._set_bg_image.setText(str(ui.get("bg_image", "") or ""))
        self._set_bg_opacity.setValue(int(round(float(ui.get("bg_image_opacity", 0.35)) * 100)))
        if hasattr(self, "_set_startup_opacity"):
            self._set_startup_opacity.setValue(int(round(float(ui.get("startup_text_opacity", 0.78)) * 100)))
        for attr in ("background", "border", "accent", "text", "muted_text"):
            col_val = str(ui.get(attr, getattr(self._ui, attr, "")))
            edit = getattr(self, f"_set_color_{attr}")
            edit.blockSignals(True)
            edit.setText(col_val)
            edit.blockSignals(False)
            self._update_swatch_btn(getattr(self, f"_set_color_swatch_{attr}", None), col_val)
        self._set_width_pct.setValue(int(round(float(ui.get("dock_width_ratio", 0.29)) * 100)))
        self._set_top_offset.setValue(int(ui.get("dock_top_offset", 42)))
        self._set_float_width.setValue(int(ui.get("width", 760)))
        self._set_float_height.setValue(int(ui.get("max_height", 600)))
        self._set_fade_ms.setValue(int(ui.get("fade_ms", 140)))
        acc = str(ui.get("accent", "#7aa2f7"))
        self._set_accent.blockSignals(True)
        a_idx = self._set_accent.findData(acc)
        if a_idx >= 0:
            self._set_accent.setCurrentIndex(a_idx)
        else:
            self._set_accent.setCurrentText(acc)
        self._set_accent.blockSignals(False)
        if hasattr(self, "_set_grad_enabled"):
            self._set_grad_enabled.setChecked(bool(ui.get("gradient_enabled", True)))
            self._set_accent_end.setText(str(ui.get("accent_end", "#7c5cff")))
            self._set_notch_grad_enabled.setChecked(bool(ui.get("notch_grad_enabled", True)))
            self._set_notch_grad_start.setText(str(ui.get("notch_grad_start", "#0b1224")))
            self._set_notch_grad_end.setText(str(ui.get("notch_grad_end", "#1a1438")))
        self._set_hotkey.setText(str(ui.get("hotkey", "ctrl+space")))
        self._set_auto_hide.setChecked(bool(ui.get("auto_hide", True)))

        self._set_gemini_model.setCurrentText(str(gem.get("model", "gemini-3.5-flash-lite")))
        t_idx = self._set_thinking.findData(gem.get("thinking_level", "none"))
        if t_idx >= 0:
            self._set_thinking.setCurrentIndex(t_idx)
        self._set_fallbacks.setText(", ".join(gem.get("fallback_models") or []))
        self._set_req_timeout.setValue(float(gem.get("request_timeout", 60.0)))
        self._set_max_rounds.setValue(int(gem.get("max_tool_rounds", 6)))
        self._set_api_key.setText(str(gem.get("api_key", "")))

        self._set_ollama_enabled.setChecked(bool(oll.get("enabled", True)))
        self._set_ollama_model.setText(str(oll.get("model", "qwen2.5:1.5b")))
        self._set_ollama_host.setText(str(oll.get("host", "http://127.0.0.1:11434")))

        from core.compat_client import COMPAT_PROVIDER_PRESETS

        self._set_compat_enabled.setChecked(bool(compat.get("enabled", False)))
        compat_url = str(compat.get("base_url", "https://openrouter.ai/api/v1"))
        self._set_compat_base_url.setText(compat_url)
        self._set_compat_model.setText(str(compat.get("model", "openai/gpt-4o-mini")))
        self._set_compat_key.setText(str(compat.get("api_key", "")))
        matched_preset = next(
            (p for p in COMPAT_PROVIDER_PRESETS if p["base_url"].rstrip("/").lower() == compat_url.strip().rstrip("/").lower()),
            None,
        )
        self._set_compat_preset.blockSignals(True)
        p_idx = self._set_compat_preset.findData(matched_preset["id"] if matched_preset else "")
        self._set_compat_preset.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self._set_compat_preset.blockSignals(False)
        self._set_compat_hint.setText(
            matched_preset["hint"] if matched_preset else "Pick a free preset (Groq, OpenRouter, Cerebras, etc.) to auto-fill URL & model."
        )

        self._set_voice_enabled.setChecked(bool(voice.get("enabled", True)))
        self._set_ptt_hotkey.setText(str(voice.get("push_to_talk_hotkey", "ctrl+shift+v")))
        self._set_wake_phrase.setText(str(voice.get("wake_phrase", "hey hero")))
        self._set_voice_lang.setCurrentText(str(voice.get("language", "auto")))
        self._set_silence_sec.setValue(float(voice.get("silence_seconds", 1.5)))
        self._set_tts_enabled.setChecked(bool(voice.get("tts_enabled", False)))
        self._set_auto_submit.setChecked(bool(voice.get("auto_submit", False)))
        self._set_offline_tts.setChecked(bool(voice.get("offline_tts_fallback", False)))
        self._set_tts_voice.setCurrentText(str(voice.get("tts_voice", "en-US-ChristopherNeural")))
        r_idx = self._set_tts_rate.findData(voice.get("tts_rate", "+0%"))
        self._set_tts_rate.setCurrentIndex(r_idx if r_idx >= 0 else 2)

        self._set_mem_enabled.setChecked(bool(mem.get("enabled", True)))
        e_idx = self._set_embed_backend.findData(mem.get("embedding_backend", "onnx"))
        if e_idx >= 0:
            self._set_embed_backend.setCurrentIndex(e_idx)
        self._set_recall_k.setValue(int(mem.get("recall_top_k", 4)))
        self._set_max_hist.setValue(int(mem.get("max_history_messages", 40)))

        self._set_confirm_cmds.setChecked(bool(tools.get("confirm_mutating_commands", True)))
        self._set_cmd_timeout.setValue(float(tools.get("command_timeout", 30.0)))
        self._set_max_results.setValue(int(tools.get("max_search_results", 20)))
        self._set_tesseract.setText(str(tools.get("tesseract_cmd", "")))
        self._set_search_roots.setPlainText("\n".join(tools.get("search_roots") or []))

        self._set_feat_arduino.setChecked(bool(feat.get("arduino_helper", True)))
        self._set_feat_live_talk.setChecked(bool(feat.get("live_talk", False)))
        self._set_feat_autostart.setChecked(bool(feat.get("autostart_windows", True)))
        self._set_feat_confirm_typing.setChecked(bool(feat.get("confirm_before_typing", False)))
        self._set_feat_idle_unload.setChecked(bool(feat.get("idle_memory_unload", True)))
        self._set_feat_offline_math.setChecked(bool(feat.get("offline_math", True)))
        self._set_feat_clipboard_ai.setChecked(bool(feat.get("clipboard_ai", True)))
        self._set_feat_doc_auto_extract.setChecked(bool(feat.get("doc_auto_extract", True)))
        self._set_feat_smart_alerts.setChecked(bool(feat.get("smart_alerts", True)))
        self._set_feat_safety_guards.setChecked(bool(feat.get("safety_guards", False)))
        self._set_feat_mini_orb.setChecked(bool(feat.get("mini_orb", True)))
        self._set_feat_notch.setChecked(bool(feat.get("notch_island", True)))
        self._set_feat_dictate_app.setChecked(bool(feat.get("dictate_to_app", False)))
        self._set_feat_live_apps_dot.setChecked(bool(feat.get("live_apps_dot", True)))
        self._set_feat_self_training.setChecked(bool(feat.get("self_training", True)))

    def _collect_settings_values(self) -> dict:
        accent_edit = getattr(self, "_set_color_accent", None)
        accent_val = accent_edit.text().strip() if accent_edit is not None else ""
        if not accent_val or not QColor(accent_val).isValid():
            accent_val = self._set_accent.currentData()
            if not accent_val:
                raw_acc = self._set_accent.currentText().strip()
                accent_val = raw_acc if raw_acc.startswith("#") else "#7aa2f7"
        fallbacks = [m.strip() for m in self._set_fallbacks.text().split(",") if m.strip()]
        roots = [ln.strip() for ln in self._set_search_roots.toPlainText().splitlines() if ln.strip()]
        return {
            "ui": {
                "dock_side": self._set_dock_side.currentData() or "center",
                "text_scale": self._set_text_size.value() / 100.0,
                "manual_window": self._set_manual_window.isChecked(),
                "opacity": self._set_opacity.value() / 100.0,
                "bg_image": self._set_bg_image.text().strip(),
                "bg_image_opacity": self._set_bg_opacity.value() / 100.0,
                "startup_text_opacity": (
                    self._set_startup_opacity.value() / 100.0
                    if hasattr(self, "_set_startup_opacity")
                    else getattr(self._ui, "startup_text_opacity", 0.78)
                ),
                "background": getattr(self, "_set_color_background").text().strip() or getattr(self._ui, "background", ""),
                "border": getattr(self, "_set_color_border").text().strip() or getattr(self._ui, "border", ""),
                "accent": accent_val,
                "gradient_enabled": bool(self._set_grad_enabled.isChecked()) if hasattr(self, "_set_grad_enabled") else True,
                "accent_end": (self._set_accent_end.text().strip() if hasattr(self, "_set_accent_end") else "") or "#7c5cff",
                "notch_grad_enabled": bool(self._set_notch_grad_enabled.isChecked()) if hasattr(self, "_set_notch_grad_enabled") else True,
                "notch_grad_start": (self._set_notch_grad_start.text().strip() if hasattr(self, "_set_notch_grad_start") else "") or "#0b1224",
                "notch_grad_end": (self._set_notch_grad_end.text().strip() if hasattr(self, "_set_notch_grad_end") else "") or "#1a1438",
                "text": getattr(self, "_set_color_text").text().strip() or getattr(self._ui, "text", ""),
                "muted_text": getattr(self, "_set_color_muted_text").text().strip() or getattr(self._ui, "muted_text", ""),
                "manual_x": int(self.geometry().x()) if self._set_manual_window.isChecked() else int(getattr(self._ui, "manual_x", 0)),
                "manual_y": int(self.geometry().y()) if self._set_manual_window.isChecked() else int(getattr(self._ui, "manual_y", 0)),
                "manual_width": int(self.geometry().width()) if self._set_manual_window.isChecked() else int(getattr(self._ui, "manual_width", 0)),
                "manual_height": int(self.geometry().height()) if self._set_manual_window.isChecked() else int(getattr(self._ui, "manual_height", 0)),
                "notch_x": int(getattr(self._ui, "notch_x", -1)),
                "notch_y": int(getattr(self._ui, "notch_y", -1)),
                "dock_width_ratio": round(self._set_width_pct.value() / 100.0, 2),
                "dock_top_offset": int(self._set_top_offset.value()),
                "width": int(self._set_float_width.value()),
                "max_height": int(self._set_float_height.value()),
                "fade_ms": int(self._set_fade_ms.value()),
                "hotkey": self._set_hotkey.text().strip() or "ctrl+space",
                "auto_hide": self._set_auto_hide.isChecked(),
            },
            "gemini": {
                "model": self._set_gemini_model.currentText().strip() or "gemini-3.5-flash-lite",
                "thinking_level": self._set_thinking.currentData() or "none",
                "fallback_models": fallbacks or ["gemini-3.5-flash", "gemini-3.6-flash"],
                "request_timeout": float(self._set_req_timeout.value()),
                "max_tool_rounds": int(self._set_max_rounds.value()),
                "api_key": self._set_api_key.text().strip(),
            },
            "ollama": {
                "enabled": self._set_ollama_enabled.isChecked(),
                "model": self._set_ollama_model.text().strip() or "qwen2.5:1.5b",
                "host": self._set_ollama_host.text().strip() or "http://127.0.0.1:11434",
            },
            "compat": {
                "enabled": self._set_compat_enabled.isChecked(),
                "base_url": self._set_compat_base_url.text().strip() or "https://openrouter.ai/api/v1",
                "model": self._set_compat_model.text().strip() or "openai/gpt-4o-mini",
                "api_key": self._set_compat_key.text().strip(),
            },
            "voice": {
                "enabled": self._set_voice_enabled.isChecked(),
                "push_to_talk_hotkey": self._set_ptt_hotkey.text().strip() or "ctrl+shift+v",
                "wake_phrase": self._set_wake_phrase.text().strip() or "hey hero",
                "language": self._set_voice_lang.currentText().strip() or "auto",
                "silence_seconds": float(self._set_silence_sec.value()),
                "tts_enabled": self._set_tts_enabled.isChecked(),
                "auto_submit": self._set_auto_submit.isChecked(),
                "offline_tts_fallback": self._set_offline_tts.isChecked(),
                "tts_voice": self._set_tts_voice.currentText().strip() or "en-US-ChristopherNeural",
                "tts_rate": self._set_tts_rate.currentData() or "+0%",
            },
            "tools": {
                "confirm_mutating_commands": self._set_confirm_cmds.isChecked(),
                "command_timeout": float(self._set_cmd_timeout.value()),
                "max_search_results": int(self._set_max_results.value()),
                "tesseract_cmd": self._set_tesseract.text().strip(),
                "search_roots": roots,
            },
            "memory": {
                "enabled": self._set_mem_enabled.isChecked(),
                "embedding_backend": self._set_embed_backend.currentData() or "onnx",
                "recall_top_k": int(self._set_recall_k.value()),
                "max_history_messages": int(self._set_max_hist.value()),
            },
            "features": {
                "clipboard_history": True,
                "custom_macros": True,
                "timer_header_pill": True,
                "snip_explain": True,
                "doc_reader": True,
                "arduino_helper": self._set_feat_arduino.isChecked(),
                "live_talk": self._set_feat_live_talk.isChecked(),
                "autostart_windows": self._set_feat_autostart.isChecked(),
                "confirm_before_typing": self._set_feat_confirm_typing.isChecked(),
                "idle_memory_unload": self._set_feat_idle_unload.isChecked(),
                "offline_math": self._set_feat_offline_math.isChecked(),
                "clipboard_ai": self._set_feat_clipboard_ai.isChecked(),
                "doc_auto_extract": self._set_feat_doc_auto_extract.isChecked(),
                "smart_alerts": self._set_feat_smart_alerts.isChecked(),
                "safety_guards": self._set_feat_safety_guards.isChecked(),
                "mini_orb": self._set_feat_mini_orb.isChecked(),
                "skydive_overlay": False,
                "notch_island": self._set_feat_notch.isChecked(),
                "dictate_to_app": self._set_feat_dictate_app.isChecked(),
                "live_apps_dot": self._set_feat_live_apps_dot.isChecked(),
                "combine_ai": True,
                "self_training": self._set_feat_self_training.isChecked(),
            },
        }

    def _emit_settings_save(self) -> None:
        self.settings_saved.emit(self._collect_settings_values())
        self.show_settings_panel(False)

    def _reset_settings_defaults(self) -> None:
        from core.config_manager import ConfigModel

        defaults = ConfigModel()
        data = defaults.model_dump()
        data["gemini"]["api_key"] = self._set_api_key.text().strip()
        self.set_settings_values(data)

    def set_custom_macro_pills(self, macros: dict[str, str]) -> None:
        self._custom_macros_cache = dict(macros or {})
        self._rebuild_empty_pills()

    def _rebuild_empty_pills(self) -> None:
        while self._pills_layout.count():
            item = self._pills_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        docked = self._docked_pills
        max_total = 2 if docked else 4
        entries: list[tuple[str, str, str]] = []
        for trig, cmd in sorted(self._custom_macros_cache.items()):
            label = trig if len(trig) <= 18 else trig[:15] + "…"
            entries.append((label, trig, f"Macro -> {cmd}"))
        for label, prompt in _SUGGESTIONS:
            if len(entries) >= max_total:
                break
            entries.append((label, prompt, prompt))
        for label, prompt, tip in entries[:max_total]:
            pill = QPushButton(label)
            pill.setToolTip(tip)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.setStyleSheet(self._pill_css)
            pill.clicked.connect(lambda _=False, p=prompt: self._use_suggestion(p))
            self._pills_layout.addWidget(pill)
        snip_pill = QPushButton("Snip screen" if not docked else "Snip")
        snip_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        snip_pill.setStyleSheet(self._pill_css)
        snip_pill.clicked.connect(self.snip_requested.emit)
        self._pills_layout.addWidget(snip_pill)
        if not docked:
            read_pill = QPushButton("Read screen")
            read_pill.setCursor(Qt.CursorShape.PointingHandCursor)
            read_pill.setStyleSheet(self._pill_css)
            read_pill.setToolTip("Snip a region of the screen and read its text aloud")
            read_pill.clicked.connect(self.read_screen_requested.emit)
            self._pills_layout.addWidget(read_pill)

    def set_chat_history(self, sessions: list[dict]) -> None:
        self._history_sessions_cache = list(sessions or [])
        self._render_chat_history()

    def _render_chat_history(self) -> None:
        while self._history_list_layout.count() > 1:
            item = self._history_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        needle = self._history_search.text().strip().lower() if hasattr(self, "_history_search") else ""
        sessions = [
            s for s in self._history_sessions_cache
            if not needle or needle in str(s.get("title") or "").lower()
        ]
        if not sessions:
            msg = "No matching chats." if needle else "No past chats yet."
            empty = QLabel(msg)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {self._ui.muted_text}; font-size: 11px; padding: 24px 8px;")
            self._history_list_layout.insertWidget(0, empty)
            self._sync_height_soon()
            return
        for session in sessions:
            sid = str(session.get("id", ""))
            title = str(session.get("title") or "Untitled chat")
            count = int(session.get("message_count") or 0)
            ts = float(session.get("last_at") or session.get("started_at") or 0.0)
            when = datetime.datetime.fromtimestamp(ts).strftime("%b %d, %H:%M") if ts else ""
            active = bool(session.get("active"))

            card = QFrame()
            border_col = "rgba(122, 162, 247, 0.45)" if active else "rgba(255, 255, 255, 0.07)"
            bg_col = "rgba(122, 162, 247, 0.10)" if active else "rgba(255, 255, 255, 0.03)"
            card.setStyleSheet(
                f"QFrame {{ background: {bg_col}; border: 1px solid {border_col}; border-radius: 9px; }}"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(8, 6, 6, 6)
            row.setSpacing(6)

            open_btn = QPushButton(f"{title[:48]}{'…' if len(title) > 48 else ''}\n{count} msgs · {when}")
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.setStyleSheet(
                "QPushButton { text-align: left; background: transparent; border: none;"
                " color: #d5ddfa; font-size: 11px; padding: 0; }"
                "QPushButton:hover { color: #ffffff; }"
            )
            open_btn.clicked.connect(lambda _=False, s=sid: self._select_history_session(s))
            row.addWidget(open_btn, 1)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(22, 22)
            del_btn.setToolTip("Delete chat")
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                "QPushButton { background: transparent; border: none; color: #6e78a0;"
                " border-radius: 11px; font-size: 14px; padding: 0; }"
                "QPushButton:hover { background: rgba(247,118,142,0.22); color: #ff8fa3; }"
            )
            del_btn.clicked.connect(lambda _=False, s=sid: self.chat_session_deleted.emit(s))
            row.addWidget(del_btn)
            self._history_list_layout.insertWidget(self._history_list_layout.count() - 1, card)
        self._sync_height_soon()

    def _select_history_session(self, session_id: str) -> None:
        self.show_history_panel(False)
        self.chat_session_selected.emit(session_id)

    def render_restored_messages(self, messages: list[dict]) -> None:
        self.clear_transcript()
        self.show_history_panel(False)
        for msg in messages:
            role = msg.get("role")
            content = str(msg.get("content") or "")
            ts = float(msg.get("created_at") or 0.0)
            when = datetime.datetime.fromtimestamp(ts).strftime("%H:%M") if ts else ""
            if role == "user":
                self._empty_hint.hide()
                bubble = ChatBubble("user", self._ui)
                bubble.set_text(content)
                if when:
                    bubble.set_meta(when)
                self._add_bubble(bubble)
            elif role == "assistant":
                self._empty_hint.hide()
                bubble = ChatBubble("assistant", self._ui)
                bubble.finish(content)
                bubble.set_status("")
                if when:
                    bubble.set_meta(when)
                self._add_bubble(bubble)
        self._scroll_bottom_soon()

    def clear_transcript(self) -> None:
        for bubble in self._bubbles:
            self._transcript_layout.removeWidget(bubble)
            bubble.deleteLater()
        self._bubbles.clear()
        self._current = None
        if hasattr(self, "_hero_title"):
            self._hero_title.setText(random.choice(_STARTUP_LINES))
        if hasattr(self, "_transcript_bottom_idx"):
            self._transcript_layout.setStretch(self._transcript_bottom_idx, 1)
        self._empty_hint.show()
        self._orb.set_mode("idle")
        self._sync_height_soon()

    def _add_bubble(self, bubble: ChatBubble) -> None:
        self._bubbles.append(bubble)
        if hasattr(self, "_transcript_bottom_idx"):
            self._transcript_layout.setStretch(self._transcript_bottom_idx, 0)
        self._transcript_layout.addWidget(bubble)
        self._sync_height_soon()
        self._scroll_bottom_soon()

    def _sync_height_soon(self) -> None:
        QTimer.singleShot(0, self._sync_height)

    def _sync_height(self, screen=None) -> None:
        if self._is_manual():
            self._scroll.setMinimumHeight(120)
            self._scroll.setMaximumHeight(16777215)
            self._history_panel.setMinimumHeight(120)
            self._history_panel.setMaximumHeight(16777215)
            self._settings_panel.setMinimumHeight(120)
            self._settings_panel.setMaximumHeight(16777215)
            self._container.layout().activate()
            self._toast.hide()
            return
        if self._is_right_docked():
            dock_rect = self._dock_geometry(screen)
            self._scroll.setMinimumHeight(120)
            self._scroll.setMaximumHeight(16777215)
            self._history_panel.setMinimumHeight(120)
            self._history_panel.setMaximumHeight(16777215)
            self._settings_panel.setMinimumHeight(120)
            self._settings_panel.setMaximumHeight(16777215)
            self.setFixedSize(dock_rect.width(), dock_rect.height())
            self._container.layout().activate()
            self._layout_bg_image()
            self._toast.hide()
            return
        self._transcript_layout.activate()
        if not self._settings_panel.isHidden():
            content = self._settings_body.sizeHint().height() + 42
        elif not self._history_panel.isHidden():
            content = self._history_list.sizeHint().height() + 36
        else:
            content = self._transcript.sizeHint().height()
        review_space = 38 if not self._voice_review.isHidden() else 0
        confirm_space = (self._inline_confirm.sizeHint().height() + 6) if not self._inline_confirm.isHidden() else 0
        notice_space = (self._inline_notice.sizeHint().height() + 6) if not self._inline_notice.isHidden() else 0
        apps_space = (self._inline_apps_panel.sizeHint().height() + 6) if not self._inline_apps_panel.isHidden() else 0
        compact = self._is_compact()
        min_h = 60 if compact else 76
        chrome_est = 128 if compact else 290
        max_transcript = max(min_h, self._ui.max_height - chrome_est - review_space - confirm_space - notice_space - apps_space)
        target_h = max_transcript if compact else max(min_h, min(content, max_transcript))
        active_view = (
            self._settings_panel
            if not self._settings_panel.isHidden()
            else (self._history_panel if not self._history_panel.isHidden() else self._scroll)
        )
        active_view.setFixedHeight(target_h)
        self._container.layout().activate()
        m = self._outer_layout.contentsMargins()
        v_pad = m.top() + m.bottom()
        desired = self._container.sizeHint().height() + v_pad
        limit = self._ui.max_height + v_pad
        if desired > limit:
            active_view.setFixedHeight(max(min_h, active_view.height() - (desired - limit)))
            self._container.layout().activate()
            desired = self._container.sizeHint().height() + v_pad
        elif compact and desired < limit:
            active_view.setFixedHeight(active_view.height() + (limit - desired))
            self._container.layout().activate()
            desired = self._container.sizeHint().height() + v_pad
        self.setFixedHeight(min(desired, limit))
        self._layout_bg_image()
        self._toast.hide()

    def _scroll_bottom_soon(self) -> None:
        if not getattr(self, "_scroll_pending", False):
            self._scroll_pending = True
            QTimer.singleShot(40, self._scroll_bottom)

    def _scroll_bottom(self) -> None:
        self._scroll_pending = False
        hbar = self._scroll.horizontalScrollBar()
        if hbar is not None and hbar.value() != 0:
            hbar.setValue(0)
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_bg_image()
        self._toast.reposition()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.add_attachment(url.toLocalFile())
        event.acceptProposedAction()
