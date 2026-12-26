"""Chat bubbles for the HUD transcript: user turns, streaming assistant turns,
attachment thumbnails, and inline tool-activity status.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.config_manager import UIConfig
from ui.components.markdown_view import MarkdownView

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


class ChatBubble(QFrame):
    def __init__(self, role: str, ui_cfg: UIConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.role = role
        self._ui = ui_cfg
        self._buffer = ""
        self._render_pending = False
        self.setObjectName("userBubble" if role == "user" else "assistantBubble")
        if role == "user":
            bubble_style = """
            QFrame#userBubble {
                background: rgba(122, 162, 247, 0.13);
                border: none;
                border-radius: 11px;
            }
            """
        else:
            bubble_style = """
            QFrame#assistantBubble {
                background: rgba(255, 255, 255, 0.04);
                border: none;
                border-radius: 11px;
            }
            """
        self.setStyleSheet(
            f"""
            {bubble_style}
            QLabel {{ background: transparent; border: none; }}
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(4)

        header = QHBoxLayout()
        title = QLabel("You" if role == "user" else "Hero")
        title.setStyleSheet(
            f"color: {ui_cfg.accent if role == 'assistant' else ui_cfg.muted_text};"
            "font-size: 11px; font-weight: 600;"
        )
        header.addWidget(title)
        header.addStretch(1)
        self._meta = QLabel()
        self._meta.setStyleSheet(
            f"color: {ui_cfg.muted_text}; font-size: 10px; font-family: Consolas, monospace;"
        )
        header.addWidget(self._meta)
        self._status = QLabel()
        self._status.setStyleSheet(f"color: {ui_cfg.muted_text}; font-size: 11px;")
        header.addWidget(self._status)
        if role == "assistant":
            self._copy_btn = QPushButton("Copy")
            self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._copy_btn.setToolTip("Copy full reply")
            self._copy_btn.setStyleSheet(
                "QPushButton { background: transparent; border: none; color: #6e78a0;"
                " font-size: 10px; padding: 1px 5px; border-radius: 5px; }"
                "QPushButton:hover { background: rgba(255,255,255,0.08); color: #eef2ff; }"
            )
            self._copy_btn.clicked.connect(self._copy_all)
            self._copy_btn.hide()
            header.addWidget(self._copy_btn)
        else:
            self._copy_btn = None
        layout.addLayout(header)

        self._attachments = QHBoxLayout()
        self._attachments.setSpacing(6)
        self._attachment_wrap = QWidget()
        self._attachment_wrap.setLayout(self._attachments)
        self._attachment_wrap.hide()
        layout.addWidget(self._attachment_wrap)

        if role == "user":
            self._body = QLabel()
            self._body.setWordWrap(True)
            self._body.setMinimumWidth(0)
            self._body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self._body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._body.setStyleSheet(f"color: {ui_cfg.text}; font-size: 13px;")
            self._markdown = None
        else:
            self._body = None
            self._markdown = MarkdownView(ui_cfg, self)
            self._markdown.copied.connect(
                lambda lang: self._status.setText(f"Copied {lang} block")
            )
        if self._body is not None:
            layout.addWidget(self._body)
        else:
            layout.addWidget(self._markdown)

        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(75)
        self._flush_timer.timeout.connect(self._flush)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)

    def set_text(self, text: str) -> None:
        if self._body is not None:
            self._body.setText(text)

    def add_attachment(self, path: str) -> None:
        chip = QLabel()
        chip.setStyleSheet(
            f"border: 1px solid {self._ui.border}; border-radius: 6px;"
        )
        file = Path(path)
        if file.suffix.lower() in _IMAGE_SUFFIXES and file.exists():
            pixmap = QPixmap(str(file))
            if not pixmap.isNull():
                chip.setPixmap(
                    pixmap.scaled(
                        56, 56, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        else:
            chip.setText(f"  {file.name[:24]}  ")
            chip.setStyleSheet(f"color: {self._ui.muted_text}; font-size: 11px;")
        chip.setToolTip(str(file))
        self._attachments.addWidget(chip)
        self._attachment_wrap.show()

    def append_delta(self, delta: str) -> None:
        if self._markdown is None:
            return
        self._buffer += delta
        if not self._render_pending:
            self._render_pending = True
            self._flush_timer.start()

    def finish(self, full_text: str | None = None) -> None:
        if self._markdown is None:
            return
        if full_text is not None:
            self._buffer = full_text
        self._flush_timer.stop()
        self._flush()

    def set_status(self, text: str, error: bool = False) -> None:
        color = "#f7768e" if error else self._ui.muted_text
        self._status.setStyleSheet(f"color: {color}; font-size: 11px;")
        self._status.setText(text)

    def set_meta(self, text: str) -> None:
        self._meta.setText(text)

    def _flush(self) -> None:
        self._render_pending = False
        if self._markdown is not None:
            self._markdown.set_markdown(self._buffer or "…")
        if getattr(self, "_copy_btn", None) is not None:
            self._copy_btn.setVisible(bool(self._buffer.strip()))

    def _copy_all(self) -> None:
        if not self._buffer:
            return
        app = QApplication.instance()
        if app is not None:
            app.clipboard().setText(self._buffer)
            self.set_status("Copied")