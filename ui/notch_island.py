"""Movable Windows Dynamic Notch Bar with glassmorphic UI, quick command bar & live telemetry."""

from __future__ import annotations

import math

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class TopNotchIsland(QWidget):
    """Top-edge movable Dynamic Notch bar anchored with Hero Chat below it."""

    open_hero_requested = pyqtSignal()
    toggle_hero_requested = pyqtSignal()
    dictate_requested = pyqtSignal()
    snip_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    focus_session_requested = pyqtSignal(int)
    command_submitted = pyqtSignal(str)
    position_changed = pyqtSignal(int, int)
    live_moved = pyqtSignal(int, int, int, int)
    files_dropped = pyqtSignal(list)

    _COLLAPSED_W = 264
    _COLLAPSED_H = 30
    _EXPANDED_W = 480
    _EXPANDED_H = 176

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._expanded = False
        self._chat_open = False
        self._pinned = False
        self._busy = False
        self._voice_state = "idle"
        self._voice_level = 0.0
        self._smooth_level = 0.0
        self._phase = 0.0
        self._status_text = "Hero"
        self._active_app_name = ""
        self._stats_text = ""
        self._sessions: list[dict] = []
        self._drag_hover = False
        self._press_pos: QPoint | None = None
        self._win_press_pos: QPoint | None = None
        self._dragged = False
        self._custom_pos: tuple[int, int] | None = None

        self.setWindowTitle("Hero Notch")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAcceptDrops(True)
        self.setToolTip("Drag along top edge · Tap to expand Notch Chat · Right-click to center")

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._on_hover_expand)

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._auto_collapse)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(75)
        self._anim_timer.timeout.connect(self._tick)

        self._build_ui()
        self.setFixedSize(self._COLLAPSED_W, self._COLLAPSED_H)
        self.snap_top_center(emit_signal=False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 4, 10, 4)
        root.setSpacing(6)
        self._root_layout = root

        # ---- Top Pill Bar (always visible)
        top_row = QHBoxLayout()
        top_row.setContentsMargins(20, 0, 22, 0)
        top_row.setSpacing(8)
        self._top_row = top_row

        self._grip_lbl = QLabel("⋮⋮")
        self._grip_lbl.setStyleSheet("color: #5d678c; font-size: 11px; font-weight: 700; background: transparent;")
        self._grip_lbl.setToolTip("Drag Notch horizontally along top edge")
        self._grip_lbl.hide()
        top_row.addWidget(self._grip_lbl)

        self._top_label = QLabel("Hero")
        self._top_label.setStyleSheet("color: #eaf0ff; font-size: 11px; font-weight: 600; background: transparent;")
        self._top_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._top_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top_row.addWidget(self._top_label, 1)

        self._stats_pill = QLabel("")
        self._stats_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self._stats_pill.setStyleSheet(
            "color: rgba(168, 182, 224, 0.72); background: transparent; border: none;"
            " padding: 0 2px; font-size: 10px; font-weight: 500;"
        )
        self._stats_pill.hide()
        top_row.addWidget(self._stats_pill)

        self._count_pill = QLabel("")
        self._count_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self._count_pill.setStyleSheet(
            "color: rgba(158, 206, 106, 0.85); background: transparent; border: none;"
            " padding: 0 2px; font-size: 10px; font-weight: 600;"
        )
        self._count_pill.hide()
        top_row.addWidget(self._count_pill)

        mini_btn_css = (
            "QPushButton { background: rgba(255, 255, 255, 0.06); color: #9aa8d4;"
            " border: 1px solid rgba(255, 255, 255, 0.09); border-radius: 6px;"
            " padding: 1px 5px; font-size: 10px; }"
            "QPushButton:hover { background: rgba(122, 162, 247, 0.24); color: #ffffff; }"
            "QPushButton:checked { background: rgba(122, 162, 247, 0.30); color: #ffffff; }"
        )
        self._pin_btn = QPushButton("Pin")
        self._pin_btn.setCheckable(True)
        self._pin_btn.setToolTip("Keep Notch Bar expanded")
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.setStyleSheet(mini_btn_css)
        self._pin_btn.toggled.connect(self._on_pin_toggled)
        self._pin_btn.hide()
        top_row.addWidget(self._pin_btn)

        self._snap_btn = QPushButton("Top")
        self._snap_btn.setToolTip("Snap back to Top-Center")
        self._snap_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._snap_btn.setStyleSheet(mini_btn_css)
        self._snap_btn.clicked.connect(lambda: self.snap_top_center(emit_signal=True))
        self._snap_btn.hide()
        top_row.addWidget(self._snap_btn)

        self._close_exp_btn = QPushButton("✕")
        self._close_exp_btn.setToolTip("Collapse Notch Bar")
        self._close_exp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_exp_btn.setStyleSheet(mini_btn_css)
        self._close_exp_btn.clicked.connect(self._force_collapse)
        self._close_exp_btn.hide()
        top_row.addWidget(self._close_exp_btn)

        root.addLayout(top_row)

        # ---- Expanded Glass Card Body
        self._drawer = QWidget(self)
        self._drawer.setStyleSheet("background: transparent;")
        d_lay = QVBoxLayout(self._drawer)
        d_lay.setContentsMargins(0, 2, 0, 0)
        d_lay.setSpacing(7)

        # Inline Quick Command Bar
        cmd_row = QHBoxLayout()
        cmd_row.setSpacing(6)
        self._cmd_input = QLineEdit()
        self._cmd_input.setPlaceholderText("Ask Hero or run any quick command…")
        self._cmd_input.setStyleSheet(
            "QLineEdit { background: rgba(255, 255, 255, 0.06); color: #f0f4ff;"
            " border: 1px solid rgba(122, 162, 247, 0.28); border-radius: 9px;"
            " padding: 6px 10px; font-size: 12px; }"
            "QLineEdit:focus { background: rgba(255, 255, 255, 0.09);"
            " border-color: rgba(125, 207, 255, 0.72); }"
        )
        self._cmd_input.returnPressed.connect(self._submit_cmd)
        cmd_row.addWidget(self._cmd_input, 1)

        go_btn = QPushButton("Run")
        go_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        go_btn.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #7aa2f7, stop:1 #7dcfff);"
            " color: #090b12; border: none; border-radius: 9px; padding: 6px 13px;"
            " font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #93b8ff; }"
        )
        go_btn.clicked.connect(self._submit_cmd)
        cmd_row.addWidget(go_btn)
        d_lay.addLayout(cmd_row)

        # Coding Sessions Row
        self._sessions_row = QHBoxLayout()
        self._sessions_row.setContentsMargins(0, 0, 0, 0)
        self._sessions_row.setSpacing(5)
        self._no_sessions_lbl = QLabel("No active AI coding sessions")
        self._no_sessions_lbl.setStyleSheet("color: #6b7699; font-size: 10px;")
        self._sessions_row.addWidget(self._no_sessions_lbl)
        self._sessions_row.addStretch(1)
        d_lay.addLayout(self._sessions_row)

        # Quick Actions Row
        btn_css = (
            "QPushButton { background: rgba(255, 255, 255, 0.07); color: #e4ebff;"
            " border: 1px solid rgba(255, 255, 255, 0.13); border-radius: 9px;"
            " padding: 5px 11px; font-size: 11px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(122, 162, 247, 0.25); border-color: rgba(122, 162, 247, 0.60); color: #ffffff; }"
        )
        actions = QHBoxLayout()
        actions.setSpacing(6)

        b_open = QPushButton("Open Hero")
        b_open.setStyleSheet(btn_css)
        b_open.setCursor(Qt.CursorShape.PointingHandCursor)
        b_open.clicked.connect(self._open_hero_from_drawer)
        actions.addWidget(b_open)

        b_dictate = QPushButton("Dictate")
        b_dictate.setToolTip("Speak and type straight into your active app")
        b_dictate.setStyleSheet(
            "QPushButton { background: rgba(158, 206, 106, 0.16); color: #d9f7b5;"
            " border: 1px solid rgba(158, 206, 106, 0.36); border-radius: 9px;"
            " padding: 5px 11px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(158, 206, 106, 0.30); color: #ffffff; }"
        )
        b_dictate.setCursor(Qt.CursorShape.PointingHandCursor)
        b_dictate.clicked.connect(self.dictate_requested.emit)
        actions.addWidget(b_dictate)

        b_snip = QPushButton("Snip")
        b_snip.setStyleSheet(btn_css)
        b_snip.setCursor(Qt.CursorShape.PointingHandCursor)
        b_snip.clicked.connect(self.snip_requested.emit)
        actions.addWidget(b_snip)

        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setStyleSheet(
            "QPushButton { background: rgba(247, 118, 142, 0.22); color: #ffd4dc;"
            " border: 1px solid rgba(247, 118, 142, 0.55); border-radius: 9px;"
            " padding: 5px 11px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(247, 118, 142, 0.42); color: #ffffff; }"
        )
        self._stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stop_btn.clicked.connect(self.stop_requested.emit)
        self._stop_btn.hide()
        actions.addWidget(self._stop_btn)

        actions.addStretch(1)
        d_lay.addLayout(actions)

        self._drawer.hide()
        root.addWidget(self._drawer)

    def _submit_cmd(self) -> None:
        text = self._cmd_input.text().strip()
        if not text:
            return
        self._cmd_input.clear()
        self.command_submitted.emit(text)

    def _on_pin_toggled(self, checked: bool) -> None:
        self._pinned = bool(checked)
        if checked:
            self._collapse_timer.stop()

    def _open_hero_from_drawer(self) -> None:
        self._hover_timer.stop()
        self._collapse()
        self.open_hero_requested.emit()

    def set_chat_open(self, flag: bool) -> None:
        self._chat_open = bool(flag)
        if self._chat_open:
            self._hover_timer.stop()
            self._collapse()
            self.hide()

    def _on_hover_expand(self) -> None:
        # Keep the compact Notch pill clean; main Hero chat opens on tap or file drop.
        return

    def _is_top_docked(self) -> bool:
        return True

    def _anchor_pos_for_size(self, w: int, h: int) -> None:
        scr = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.geometry()
        if self._custom_pos is None:
            x = geo.center().x() - (w // 2)
        else:
            cx, _ = self._custom_pos
            x = max(geo.left() + 6, min(geo.right() - w - 6, cx))
        y = geo.top()
        self.move(x, y)

    def snap_top_center(self, *, emit_signal: bool = False) -> None:
        self._custom_pos = None
        self._anchor_pos_for_size(self.width(), self.height())
        self.update()
        self.live_moved.emit(self.x(), self.y(), self.width(), self.height())
        if emit_signal:
            self.position_changed.emit(-1, -1)

    def set_custom_position(self, x: int, y: int) -> None:
        if x < 0:
            self.snap_top_center(emit_signal=False)
            return
        scr = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        top_y = scr.geometry().top() if scr is not None else 0
        self._custom_pos = (int(x), int(top_y))
        self._anchor_pos_for_size(self.width(), self.height())
        self.update()

    def set_status(self, text: str, *, busy: bool | None = None) -> None:
        self._status_text = (text or "Hero").strip()[:28]
        if busy is not None:
            self._busy = bool(busy)
            self._stop_btn.setVisible(self._busy)
        self._sync_anim_cadence()
        self._sync_labels()

    def set_stats_summary(self, text: str) -> None:
        clean = (text or "").strip()[:18]
        self._stats_text = clean
        if clean and not self._busy and self._voice_state == "idle":
            self._stats_pill.setText(clean)
            self._stats_pill.show()
        else:
            self._stats_pill.hide()
        self._sync_labels()

    def set_voice_state(self, state: str, level: float = 0.0) -> None:
        self._voice_state = state or "idle"
        self._voice_level = max(0.0, min(1.0, float(level)))
        self._sync_anim_cadence()
        self._sync_labels()
        self.update()

    def _sync_anim_cadence(self) -> None:
        active = self._busy or self._voice_state in {"recording", "transcribing"} or self._expanded
        self._anim_timer.setInterval(40 if active else 75)
        if self.isVisible() and not self._anim_timer.isActive():
            self._anim_timer.start()
        if hasattr(self, "_stats_pill"):
            if active:
                self._stats_pill.hide()
            elif self._stats_text:
                self._stats_pill.setText(self._stats_text)
                self._stats_pill.show()

    def set_coding_sessions(self, sessions: list[dict]) -> None:
        self._sessions = list(sessions or [])
        while self._sessions_row.count() > 2:
            it = self._sessions_row.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not self._sessions:
            self._no_sessions_lbl.show()
            self._count_pill.hide()
            self._sync_labels()
            return
        self._no_sessions_lbl.hide()
        self._count_pill.setText(f"{len(self._sessions)} dev")
        self._count_pill.show()
        self._sync_labels()
        chip_css = (
            "QPushButton { background: rgba(125, 207, 255, 0.12); color: #cde9ff;"
            " border: 1px solid rgba(125, 207, 255, 0.30); border-radius: 7px;"
            " padding: 2px 8px; font-size: 10px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(125, 207, 255, 0.28); color: #ffffff; }"
        )
        for s in self._sessions[:3]:
            btn = QPushButton(str(s.get("name", "IDE"))[:18])
            btn.setToolTip(str(s.get("title", "")))
            btn.setStyleSheet(chip_css)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            hwnd = int(s.get("hwnd") or 0)
            btn.clicked.connect(lambda _=False, h=hwnd: self.focus_session_requested.emit(h))
            self._sessions_row.insertWidget(self._sessions_row.count() - 2, btn)

    @staticmethod
    def _shorten_app_name(name: str) -> str:
        clean = (name or "").strip()
        if not clean:
            return ""
        low = clean.lower()
        aliases = {
            "antigravity ide": "Antigravity",
            "visual studio code": "VS Code",
            "google chrome": "Chrome",
            "microsoft edge": "Edge",
            "file explorer": "Explorer",
            "command prompt": "CMD",
            "windows terminal": "Terminal",
        }
        if low in aliases:
            return aliases[low]
        if low.startswith("powertoys"):
            return "PowerToys"
        if "." in clean:
            clean = clean.split(".", 1)[0].strip()
        return clean

    def set_active_app(self, app_name: str) -> None:
        clean = self._shorten_app_name(app_name)
        if clean != self._active_app_name:
            self._active_app_name = clean
            self._sync_labels()

    def _sync_labels(self) -> None:
        has_side_pills = self._stats_pill.isVisible() or self._count_pill.isVisible()
        if self._voice_state == "recording":
            txt = "Listening…"
        elif self._voice_state == "transcribing":
            txt = "Thinking…"
        elif (not self._status_text or self._status_text == "Hero") and self._active_app_name and not self._busy:
            txt = self._active_app_name if (has_side_pills and not self._expanded) else f"Hero · {self._active_app_name}"
        else:
            txt = self._status_text or "Hero"

        self._top_label.setAlignment(
            (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if (has_side_pills and not self._expanded)
            else Qt.AlignmentFlag.AlignCenter
        )
        if self._expanded:
            max_px = 180
        else:
            used = 64  # outer + inner padding around orb and wave bars
            if self._stats_pill.isVisible():
                used += self._stats_pill.sizeHint().width() + 8
            if self._count_pill.isVisible():
                used += self._count_pill.sizeHint().width() + 8
            max_px = max(48, self._COLLAPSED_W - used)
        elided = QFontMetrics(self._top_label.font()).elidedText(txt, Qt.TextElideMode.ElideRight, max_px)
        self._top_label.setText(elided)

    def _expand(self) -> None:
        self._collapse_timer.stop()
        if self._expanded:
            return
        self._expanded = True
        self._root_layout.setContentsMargins(14, 7, 14, 11)
        self._grip_lbl.show()
        self._pin_btn.show()
        self._snap_btn.show()
        self._close_exp_btn.show()
        self._top_row.setContentsMargins(20, 0, 2, 0)
        self._drawer.show()
        self.setFixedSize(self._EXPANDED_W, self._EXPANDED_H)
        self._anchor_pos_for_size(self._EXPANDED_W, self._EXPANDED_H)
        self._sync_anim_cadence()
        self._sync_labels()
        self.update()

    def _auto_collapse(self) -> None:
        if self._pinned or self._cmd_input.hasFocus():
            return
        self._collapse()

    def _force_collapse(self) -> None:
        self._pinned = False
        self._pin_btn.blockSignals(True)
        self._pin_btn.setChecked(False)
        self._pin_btn.blockSignals(False)
        self._cmd_input.clearFocus()
        self._collapse()

    def _collapse(self) -> None:
        if not self._expanded:
            return
        self._expanded = False
        self._drawer.hide()
        self._grip_lbl.hide()
        self._pin_btn.hide()
        self._snap_btn.hide()
        self._close_exp_btn.hide()
        self._root_layout.setContentsMargins(10, 4, 10, 4)
        self._top_row.setContentsMargins(20, 0, 22, 0)
        self.setFixedSize(self._COLLAPSED_W, self._COLLAPSED_H)
        self._anchor_pos_for_size(self._COLLAPSED_W, self._COLLAPSED_H)
        self._sync_anim_cadence()
        self._sync_labels()
        self.update()

    def showEvent(self, event) -> None:
        self._sync_anim_cadence()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._anim_timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        active = self._busy or self._voice_state in {"recording", "transcribing"}
        self._phase += 0.24 if active else 0.08
        target_lvl = self._voice_level if self._voice_state == "recording" else (0.55 if active else 0.14)
        self._smooth_level += (target_lvl - self._smooth_level) * 0.28
        self.update()

    def enterEvent(self, event) -> None:
        self._collapse_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_timer.stop()
        if not self._dragged:
            self._collapse_timer.start(420)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._hover_timer.stop()
            self._press_pos = event.globalPosition().toPoint()
            self._win_press_pos = self.pos()
            self._dragged = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.snap_top_center(emit_signal=True)
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is not None and self._win_press_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            cur = event.globalPosition().toPoint()
            delta = cur - self._press_pos
            if delta.manhattanLength() >= 6:
                self._dragged = True
            if self._dragged:
                scr = QGuiApplication.screenAt(cur) or QGuiApplication.primaryScreen()
                if scr is not None:
                    geo = scr.geometry()
                    nx = max(geo.left() + 6, min(geo.right() - self.width() - 6, self._win_press_pos.x() + delta.x()))
                    ny = geo.top()
                    # Gentle magnetic snap to top-center when dragged near top center
                    center_x = geo.center().x() - self.width() // 2
                    if abs(nx - center_x) <= 22:
                        nx = center_x
                        self._custom_pos = None
                    else:
                        self._custom_pos = (nx, ny)
                    self.move(nx, ny)
                    self.live_moved.emit(nx, ny, self.width(), self.height())
                    self.update()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_drag = self._dragged
            self._press_pos = None
            self._win_press_pos = None
            self._dragged = False
            if was_drag:
                if self._custom_pos is None:
                    self.position_changed.emit(-1, -1)
                else:
                    self.position_changed.emit(int(self._custom_pos[0]), int(self._custom_pos[1]))
            else:
                self._hover_timer.stop()
                self._collapse()
                self.toggle_hero_requested.emit()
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
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._collapse()
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        self.update()

    def apply_gradient(self, enabled: bool = True, start: str = "#0b1224", end: str = "#1a1438") -> None:
        self._grad_enabled = bool(enabled)
        if isinstance(start, str) and QColor(start).isValid():
            self._grad_start = start
        if isinstance(end, str) and QColor(end).isValid():
            self._grad_end = end
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        docked_top = self._is_top_docked()

        path = QPainterPath()
        r = 16.0 if not self._expanded else 20.0
        if docked_top:
            path.moveTo(0.0, 0.0)
            path.lineTo(w, 0.0)
            path.lineTo(w, h - r)
            path.quadTo(w, h, w - r, h)
            path.lineTo(r, h)
            path.quadTo(0.0, h, 0.0, h - r)
            path.closeSubpath()
        else:
            path.addRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), r, r)

        bg_grad = QLinearGradient(0.0, 0.0, w, h)
        if getattr(self, "_grad_enabled", True):
            c1 = QColor(getattr(self, "_grad_start", "#0b1224"))
            c2 = QColor(getattr(self, "_grad_end", "#1a1438"))
            if not c1.isValid():
                c1 = QColor(11, 18, 36)
            if not c2.isValid():
                c2 = QColor(26, 20, 56)
            c1.setAlpha(244)
            c2.setAlpha(242)
            bg_grad.setColorAt(0.0, c1)
            bg_grad.setColorAt(1.0, c2)
        else:
            bg_grad.setColorAt(0.0, QColor(9, 11, 18, 246))
            bg_grad.setColorAt(1.0, QColor(9, 11, 18, 240))
        p.fillPath(path, bg_grad)

        if self._drag_hover:
            border_grad = QLinearGradient(0.0, 0.0, w, h)
            border_grad.setColorAt(0.0, QColor(125, 207, 255, 230))
            border_grad.setColorAt(1.0, QColor(187, 154, 247, 220))
            p.setPen(QPen(border_grad, 1.4 if self._expanded else 1.2))
            p.drawPath(path)

        # Subtle live shimmer sweep across the bottom rim when active
        active = self._busy or self._voice_state in {"recording", "transcribing"}
        if active:
            sweep_x = ((self._phase * 0.18) % 1.4 - 0.2) * w
            rim = QLinearGradient(sweep_x - w * 0.22, h, sweep_x + w * 0.22, h)
            rim_col = QColor("#9ece6a") if self._voice_state == "recording" else QColor("#7dcfff")
            rim.setColorAt(0.0, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 0))
            rim.setColorAt(0.5, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 150))
            rim.setColorAt(1.0, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 0))
            p.setPen(QPen(rim, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(14.0, h - 0.8), QPointF(w - 14.0, h - 0.8))

        # Minimal live orb (+ orbiting comet arc when active)
        if self._voice_state == "recording":
            dot_col = QColor("#9ece6a")
        elif self._voice_state == "transcribing":
            dot_col = QColor("#7dcfff")
        elif self._busy:
            dot_col = QColor("#bb9af7")
        else:
            dot_col = QColor("#7dcfff")
        pulse = 3.5 + (0.9 if active else 0.5) * math.sin(self._phase * (1.2 if active else 0.9))
        center = QPointF(15.0, h / 2.0)
        halo = QRadialGradient(center, pulse + 5.0)
        halo.setColorAt(0.0, QColor(dot_col.red(), dot_col.green(), dot_col.blue(), 120 if active else 80))
        halo.setColorAt(1.0, QColor(dot_col.red(), dot_col.green(), dot_col.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(center, pulse + 5.0, pulse + 5.0)
        p.setBrush(dot_col)
        p.drawEllipse(center, pulse, pulse)
        if active:
            arc_pen = QPen(QColor(dot_col.red(), dot_col.green(), dot_col.blue(), 185))
            arc_pen.setWidthF(1.3)
            arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(arc_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            start_deg = int(math.degrees(self._phase * 1.6)) % 360
            p.drawArc(QRectF(center.x() - 6.8, center.y() - 6.8, 13.6, 13.6), start_deg * 16, 115 * 16)

        # Smooth live wave bars on right side of Notch pill
        if not self._expanded:
            amp = max(0.14, min(1.0, self._smooth_level if active else 0.16))
            bar_alpha = 225 if active else 85
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(dot_col.red(), dot_col.green(), dot_col.blue(), bar_alpha))
            for i in range(5):
                wave = 0.5 + 0.5 * math.sin(self._phase * (1.5 if active else 0.85) + i * 0.85)
                bh = 3.0 + (12.0 if active else 4.2) * amp * wave
                bx = w - 25.0 + i * 3.3
                p.drawRoundedRect(QRectF(bx, h / 2.0 - bh / 2.0, 1.8, bh), 0.9, 0.9)

        p.end()
