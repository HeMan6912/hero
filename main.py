"""Hero Core entry point.

Boots a Qt application with a qasync asyncio loop, wires the Spotlight HUD,
dual-brain router, native tools, voice engine, and tray together, then idles
until the global hotkey is pressed. Run with ``--show`` to open the HUD
immediately.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import logging
import os
import re
import sys
from pathlib import Path

import keyboard
import qasync
from PIL import Image
from PyQt6.QtCore import QObject, QRect, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QGuiApplication
from PyQt6.QtWidgets import QApplication, QFileDialog
from qasync import asyncSlot

from audio.tts_engine import TTSEngine
from audio.voice_input import VoiceInput, microphone_devices
from core.ai_router import AIRouter
from core.config_manager import ConfigManager
from core.memory_store import MemoryStore
from tools import create_registry
from tools.process_manager import sync_windows_autostart, trim_current_process_memory
from tools.productivity_tools import active_timers_snapshot, cancel_all_timers
from tools.advanced_controls import cancel_all_delayed_actions
from tools.screen_reader import extract_image_text
from tools.skydive import is_skydive_active, request_skydive_stop
from tools.notch_features import (
    focus_coding_hwnd_sync,
    scan_coding_sessions_sync,
    scan_running_apps_sync,
)
from tools.text_input import type_text
from tools.tool_registry import ToolContext
from tools.vision_tools import SnipOverlay, capture_full_screen, discard_capture
from ui.apps_dock_dot import LiveAppsDot
from ui.components.hud_widgets import MiniEdgeOrb
from ui.notch_island import TopNotchIsland
from ui.handsfree_grid import HandsFreeGridOverlay
from ui.skydive_overlay import SkydiveOverlay
from ui.spotlight_window import SpotlightWindow
from ui.system_tray import SystemTray

log = logging.getLogger("hero")

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


class HotkeyBridge(QObject):
    """Marshals keyboard-library callbacks (background thread) into Qt."""

    triggered = pyqtSignal(str)


class HeroApp(QObject):
    def __init__(self, cfg_manager: ConfigManager) -> None:
        super().__init__()
        self.cfg_manager = cfg_manager
        self.cfg = cfg_manager.config
        self.data_dir = ConfigManager.data_dir()
        self.window = SpotlightWindow(self.cfg.ui)
        self.memory = MemoryStore(self.cfg.memory, self.data_dir)
        self.registry, self.file_index = create_registry(self.cfg, self.data_dir)
        self.router = AIRouter(self.cfg, self.registry, self.memory)
        self.router.target_window = lambda: self.window.target_hwnd
        self.router.set_target_window = self.window.remember_target_window
        self.router.confirm = self._confirm_dialog
        self.voice = VoiceInput(self.cfg.voice)
        self.tts = TTSEngine(self.cfg.voice)
        self.tray = SystemTray(self.cfg.ui.hotkey, self.cfg.voice.tts_enabled)
        self._bridge = HotkeyBridge()
        self._snip_overlay: SnipOverlay | None = None
        self._snip_mode = "attach"
        self._snip_future: asyncio.Future | None = None
        self._transcription_task: asyncio.Task | None = None
        self._readback_task: asyncio.Task | None = None
        self._turn_task: asyncio.Task | None = None
        self._voice_draft = ""
        self._skip_next_readback = False
        self._awaiting_live_talk = False
        self._voice_turn_pending = False
        self._live_silence_streak = 0
        self._last_clipboard_seen = ""
        self.edge_orb = MiniEdgeOrb(getattr(self.cfg.ui, "dock_side", "right"))
        self.skydive_overlay = SkydiveOverlay()
        self.handsfree_grid = HandsFreeGridOverlay()
        self.notch = TopNotchIsland()
        self.apps_dot = LiveAppsDot()
        self._dictate_pending = False
        self._dictate_target_hwnd: int | None = None
        self._notch_sessions_timer = QTimer(self)
        self._notch_sessions_timer.setInterval(8000)
        self._notch_sessions_timer.timeout.connect(self._refresh_notch_sessions)
        self._live_apps_timer = QTimer(self)
        self._live_apps_timer.setInterval(3000)
        self._live_apps_timer.timeout.connect(self._refresh_live_apps_tick)
        self._routine_timer = QTimer(self)
        self._routine_timer.setInterval(30000)
        self._routine_timer.timeout.connect(self._check_autopilot_routines)
        self._routine_timer.start()
        self._summon_hotkey_handle = None
        self._timer_pill_timer = QTimer(self)
        self._timer_pill_timer.setInterval(1000)
        self._timer_pill_timer.timeout.connect(self._refresh_timer_pill)
        self._idle_trim_timer = QTimer(self)
        self._idle_trim_timer.setSingleShot(True)
        self._idle_trim_timer.timeout.connect(self._trim_idle_memory)
        self._idle_unload_timer = QTimer(self)
        self._idle_unload_timer.setSingleShot(True)
        self._idle_unload_timer.timeout.connect(self._unload_idle_memory)
        self._health_alert_timer = QTimer(self)
        self._health_alert_timer.setInterval(60000)
        self._health_alert_timer.timeout.connect(self._check_system_alerts)
        self._last_alerts: dict[str, float] = {}
        self._wire()
        self.window.set_custom_macro_pills(self.memory.list_macros())
        try:
            names = [name for name, _ in microphone_devices()]
        except Exception:
            names = []
        if self.cfg.voice.input_device and names and self.cfg.voice.input_device not in names:
            self.cfg.voice.input_device = ""
        self.window.configure_microphones(
            names, self.cfg.voice.input_device, self.cfg.voice.enabled
        )
        self.window.set_live_talk_enabled(
            bool(getattr(getattr(self.cfg, "features", None), "live_talk", False))
        )

    def _wire(self) -> None:
        w, r = self.window, self.router
        r.text_delta.connect(w.on_text_delta)
        r.restart_stream.connect(w.on_restart_stream)
        r.tool_call_start.connect(w.on_tool_start)
        r.tool_call_done.connect(w.on_tool_done)
        r.finished.connect(w.on_finished)
        r.finished.connect(self._speak_response)
        r.error.connect(w.on_error)
        r.status.connect(w.set_status)
        r.provider_changed.connect(w.set_provider)
        r.provider_changed.connect(self.tray.set_status)

        w.submitted.connect(self._on_submit)
        w.new_chat_requested.connect(self._new_chat)
        w.terminate_requested.connect(self._terminate_command)
        w.chat_history_requested.connect(self._show_chat_history)
        w.chat_session_selected.connect(self._load_chat_session)
        w.chat_session_deleted.connect(self._delete_chat_session)
        w.settings_requested.connect(self._populate_settings)
        w.settings_saved.connect(self._apply_and_save_settings)
        w.open_config_requested.connect(self._open_config_file)
        w.test_voice_requested.connect(self._test_voice_preview)
        w.create_shortcut_requested.connect(self._create_desktop_shortcut)
        w.open_data_dir_requested.connect(self._open_data_dir)
        w.open_log_requested.connect(self._open_log_file)
        w.memory_fact_added.connect(self._add_memory_fact)
        w.memory_fact_deleted.connect(self._delete_memory_fact)
        w.clear_all_history_requested.connect(self._clear_all_history)
        w.trim_ram_requested.connect(self._trim_ram_now)
        w.rebuild_index_requested.connect(self._rebuild_file_index)
        w.timer_cancel_requested.connect(self._cancel_active_timers)
        w.macro_added.connect(self._add_macro)
        w.macro_deleted.connect(self._delete_macro)
        w.export_chat_requested.connect(self._export_current_chat)
        w.hud_hidden.connect(self._on_hud_hidden)
        w.hud_shown.connect(self._on_hud_shown)
        w.notch_position_committed.connect(self._save_notch_position_from_hud)
        w.live_talk_toggled.connect(self._set_live_talk_enabled)
        w.set_notch_hit_test(self._is_cursor_on_notch)
        self.edge_orb.orb_clicked.connect(self.window.show_animated)
        self.edge_orb.files_dropped.connect(self._on_edge_orb_drop)
        self.notch.open_hero_requested.connect(self._open_hero_from_notch)
        self.notch.toggle_hero_requested.connect(self._toggle_hero_from_notch)
        self.notch.dictate_requested.connect(self._start_dictate_anywhere)
        self.notch.snip_requested.connect(self._start_snip)
        self.notch.stop_requested.connect(self._terminate_command)
        self.notch.focus_session_requested.connect(self._focus_coding_session)
        self.notch.command_submitted.connect(self._on_notch_submit)
        self.notch.position_changed.connect(self._save_notch_position)
        self.notch.live_moved.connect(self._on_notch_live_moved)
        self.notch.files_dropped.connect(self._on_edge_orb_drop)
        w.apps_dot_requested.connect(self._refresh_live_apps_sync_now)
        w.inline_app_selected.connect(self._focus_running_app)
        self.apps_dot.refresh_requested.connect(self._refresh_live_apps_sync_now)
        self.apps_dot.app_selected.connect(self._focus_running_app)
        self.apps_dot.ask_for_app_requested.connect(self._ask_hero_for_app)
        self.router.refresh_live_apps = self._refresh_live_apps_sync_now
        w.snip_requested.connect(self._start_snip)
        w.read_screen_requested.connect(self._start_read_snip)
        w.attach_requested.connect(self._on_attach)
        w.retry_offline_requested.connect(self._retry_offline)
        w.retry_requested.connect(self._retry_api)

        self._bridge.triggered.connect(self._on_hotkey)

        w.mic_requested.connect(self._on_mic)
        w.wake_toggled.connect(self.voice.set_wake_enabled)
        w.voice_cancel_requested.connect(self._cancel_voice)
        w.voice_discard_requested.connect(self._discard_voice)
        w.microphone_selected.connect(self._select_microphone)
        self.voice.recording_started.connect(self._on_recording_started)
        self.voice.state_changed.connect(self._on_voice_state)
        self.voice.level_changed.connect(w.set_voice_level)
        self.voice.level_changed.connect(self._on_notch_voice_level)
        self.voice.duration_changed.connect(w.set_voice_duration)
        self.voice.wake_enabled_changed.connect(w.set_wake_enabled)
        self.voice.wake_enabled_changed.connect(self.tray.set_wake_enabled)
        self.voice.audio_ready.connect(self._on_audio_ready)
        self.voice.transcript_ready.connect(self._on_transcript)
        self.voice.live_silence.connect(self._on_live_silence)
        self.voice.error.connect(self._on_voice_error)

        self.tts.error.connect(self.window.show_toast)
        self.tts.speaking_changed.connect(self._on_tts_speaking_changed)

        self.tray.show_requested.connect(self.window.show_animated)
        try:
            from tools.native_win32 import prewarm_uia_async
            QTimer.singleShot(800, prewarm_uia_async)
        except Exception:
            pass
        self.tray.settings_requested.connect(self._open_settings_from_tray)
        self.tray.clear_requested.connect(self._clear_session)
        self.tray.voice_toggled.connect(self._toggle_voice)
        self.tray.wake_toggled.connect(lambda: self.voice.set_wake_enabled(not self.voice.wake_enabled))
        self.tray.mic_requested.connect(self._on_mic)
        self.tray.read_screen_requested.connect(self._start_read_snip)
        self.tray.voice_cancel_requested.connect(self._cancel_voice)
        self.tray.quit_requested.connect(self.quit)

        # Chat/voice "read screen" / "spell it" runs the same snip-read flow.
        self.router.read_screen_handler = self._read_screen_for_tool
        self.router.notify = self._notify_user
        self.router.voice_control = self._handle_voice_control
        self.router.ui_control = self._handle_ui_control
        self.router.capture_guard = self._capture_without_hud
        self.router.overlay_control = self._handle_overlay_control

    def start(self, show_on_start: bool = False) -> None:
        self.tray.start()
        self.voice.start()
        self._arm_summon_hotkey(self.cfg.ui.hotkey)
        self.file_index.start_background_index()
        self._timer_pill_timer.start()
        self._health_alert_timer.start()
        self._notch_sessions_timer.start()
        self._refresh_notch_sessions()
        self._live_apps_timer.start()
        self._refresh_live_apps_sync_now()
        cb = QApplication.clipboard()
        if cb is not None:
            try:
                self._last_clipboard_seen = (cb.text() or "").strip()
            except Exception:
                self._last_clipboard_seen = ""
            cb.dataChanged.connect(self._on_clipboard_changed)
        asyncio.ensure_future(self.router.initialize())
        if getattr(getattr(self.cfg, "features", None), "autostart_windows", True):
            appdata = os.environ.get("APPDATA", "")
            if appdata and not (Path(appdata) / "Microsoft/Windows/Start Menu/Programs/Startup/Hero.lnk").exists():
                sync_windows_autostart(True)
        # Vector memory loads lazily on first recall; trim idle pages shortly after boot.
        self._schedule_idle_trim(4000)
        if os.environ.get("HERO_KEEP_VISIBLE") == "1":
            # Debug aid: keep the HUD pinned open (used for visual checks).
            self.window.suppress_hide(True)
        if show_on_start:
            self._sync_edge_orb()
            self.window.show_animated()
        self._sync_edge_orb()
        log.info(
            "Hero ready. Press %s to summon the HUD.", self.cfg.ui.hotkey
        )

    def _on_hotkey(self, name: str) -> None:
        if name == "toggle":
            if getattr(self, "notch", None) is not None:
                self.window.set_notch_anchor(self.notch.frameGeometry())
            self.window.toggle()

    @asyncSlot(str, list)
    async def _on_submit(self, text: str, attachments: list) -> None:
        self._last_user_query = str(text or "")
        features = getattr(self.cfg, "features", None)
        if getattr(features, "custom_macros", True):
            expanded = self.memory.match_macro(text)
            if expanded:
                text = expanded[1]
        images = [p for p in attachments if Path(p).suffix.lower() in _IMAGE_SUFFIXES]
        files = [p for p in attachments if p not in images]
        if files:
            extracted_chunks: list[str] = []
            plain_listing: list[str] = []
            auto_doc = bool(getattr(features, "doc_auto_extract", True) and getattr(features, "doc_reader", True))
            for fp in files:
                p_obj = Path(fp)
                if auto_doc and p_obj.suffix.lower() in {".pdf", ".docx"}:
                    from tools.local_search import _read_local_file_sync

                    doc_res = await asyncio.to_thread(_read_local_file_sync, fp, 1, 120, True)
                    if doc_res.get("content"):
                        extracted_chunks.append(
                            f"[Extracted text from {p_obj.name} ({fp})]:\n{doc_res['content'][:4500]}"
                        )
                        continue
                plain_listing.append(f"{p_obj.name} ({fp})")
            if plain_listing:
                text = f"{text}\n\n[Attached local files for context: {'; '.join(plain_listing)}]"
            if extracted_chunks:
                text = text + "\n\n" + "\n\n".join(extracted_chunks)
        elif not images and getattr(features, "clipboard_ai", True):
            low = text.strip().lower()
            if len(low.split()) <= 8 and any(
                phrase in low
                for phrase in (
                    "fix grammar",
                    "fix clipboard",
                    "rewrite clipboard",
                    "summarize clipboard",
                    "translate clipboard",
                    "proofread clipboard",
                )
            ):
                cb = QApplication.clipboard()
                clip = (cb.text() or "").strip() if cb is not None else ""
                if clip:
                    text = f"{text}\n\n[Clipboard text]:\n{clip[:4000]}"
        self.voice.set_blocked("chat", True)
        self.voice.complete_review()
        self._voice_draft = ""
        self.window.begin_assistant()
        self.window.set_busy(True)
        self._turn_task = asyncio.current_task()
        try:
            await self.router.send(text, images)
        except asyncio.CancelledError:
            log.info("Turn cancelled by terminate command")
            self.window.on_finished("*(Command terminated)*")
        finally:
            self._turn_task = None
            self.window.set_busy(False)
            self.voice.set_blocked("chat", False)
            self.voice.complete_review()
            self._schedule_idle_trim(15000)

    @staticmethod
    def _is_time_query(query: str) -> bool:
        import re as _re
        q = _re.sub(r"[^a-z0-9' ]+", " ", (query or "").lower()).strip()
        q = _re.sub(r"\s+", " ", q)
        return bool(_re.fullmatch(
            r"(?:hey hero )?(?:please )?(?:what(?:'s|s| is) (?:the )?(?:current )?time(?: right now| now)?|tell me (?:the )?(?:current )?time|say (?:the )?time|check (?:the )?time|(?:current )?time(?: now| please)?|time is it)",
            q,
        ))

    def _speak_response(self, text: str) -> None:
        was_voice = bool(self.__dict__.get("_voice_turn_pending", False))
        self._voice_turn_pending = False
        if self._skip_next_readback:
            # The screen reader already spoke this exact reply aloud.
            self._skip_next_readback = False
            self._awaiting_live_talk = False
            return
        live = bool(
            getattr(getattr(self.cfg, "features", None), "live_talk", False)
            and self.cfg.voice.enabled
        )
        time_audio = HeroApp._is_time_query(str(self.__dict__.get("_last_user_query", "")))
        if time_audio:
            self._last_user_query = ""
            if self._readback_task is not None:
                self._readback_task.cancel()
            self._awaiting_live_talk = live
            self.voice.set_blocked("synthesis", True)
            self._readback_task = asyncio.create_task(self._read_response(text, force=True))
            return
        if self.cfg.voice.tts_enabled:
            if self._readback_task is not None:
                self._readback_task.cancel()
            self._awaiting_live_talk = live
            self.voice.set_blocked("synthesis", True)
            self._readback_task = asyncio.create_task(self._read_response(text))
        elif live and (was_voice or (self.window.isVisible() and not getattr(self.window, "_hiding", False))):
            self._awaiting_live_talk = False
            QTimer.singleShot(350, self._trigger_live_talk)

    def _is_cursor_on_notch(self) -> bool:
        notch = getattr(self, "notch", None)
        if notch is None or not notch.isVisible():
            return False
        return notch.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos())

    def _on_hud_shown(self) -> None:
        if hasattr(self, "window") and self.window is not None:
            self._refresh_live_apps_sync_now()
        notch = getattr(self, "notch", None)
        if notch is not None:
            notch.set_chat_open(True)
            self.window.set_notch_anchor(notch.frameGeometry())
        self._sync_edge_orb()

    def _on_hud_hidden(self) -> None:
        self._awaiting_live_talk = False
        self._voice_turn_pending = False
        self._live_silence_streak = 0
        if getattr(self.voice, "state", "") == "recording" and getattr(self.voice, "_mode", "") == "live":
            self.voice.cancel()
        notch = getattr(self, "notch", None)
        if notch is not None:
            notch.set_chat_open(False)
        self._sync_edge_orb()
        self._schedule_idle_trim(1500, unload_delay_ms=5000)

    def _sync_edge_orb(self) -> None:
        show_orb = bool(getattr(getattr(self.cfg, "features", None), "mini_orb", False))
        self.edge_orb.snap_to_edge(getattr(self.cfg.ui, "dock_side", "center"))
        if show_orb and not self.window.isVisible():
            self.edge_orb.show()
        else:
            self.edge_orb.hide()
        notch = getattr(self, "notch", None)
        if notch is not None:
            if hasattr(notch, "apply_gradient"):
                notch.apply_gradient(
                    bool(getattr(self.cfg.ui, "notch_grad_enabled", True)),
                    str(getattr(self.cfg.ui, "notch_grad_start", "#0b1224")),
                    str(getattr(self.cfg.ui, "notch_grad_end", "#1a1438")),
                )
            show_notch = bool(getattr(getattr(self.cfg, "features", None), "notch_island", True))
            combined_open = self.window.isVisible() and not self.window._is_manual() and not self.window._is_right_docked()
            nx = int(getattr(self.cfg.ui, "notch_x", -1))
            ny = 0 if nx >= 0 else -1
            notch.set_custom_position(nx, ny)
            self.window.set_notch_anchor(notch.frameGeometry())
            if show_notch and not combined_open:
                notch.show()
            else:
                notch.hide()
        show_dot = bool(getattr(getattr(self.cfg, "features", None), "live_apps_dot", True))
        self.window.set_apps_dot_visible(show_dot)
        dot = getattr(self, "apps_dot", None)
        if dot is not None:
            dot.popup.hide()
            dot.hide()

    def _save_notch_position_from_hud(self, center_x: int, _y: int) -> None:
        notch = getattr(self, "notch", None)
        if int(center_x) < 0:
            self.cfg.ui.notch_x = -1
            self.cfg.ui.notch_y = -1
        else:
            half_w = (notch.width() // 2) if notch is not None else 124
            self.cfg.ui.notch_x = max(0, int(center_x) - half_w)
            self.cfg.ui.notch_y = 0
        self.cfg_manager.save()
        if notch is not None:
            notch.set_custom_position(self.cfg.ui.notch_x, self.cfg.ui.notch_y)
            self.window.set_notch_anchor(notch.frameGeometry())

    def _save_notch_position(self, x: int, y: int) -> None:
        nx = int(x)
        self.cfg.ui.notch_x = nx
        self.cfg.ui.notch_y = 0 if nx >= 0 else -1
        self.cfg_manager.save()
        if getattr(self, "notch", None) is not None:
            self.window.set_notch_anchor(self.notch.frameGeometry())

    def _on_notch_live_moved(self, x: int, y: int, w: int, h: int) -> None:
        self.window.follow_notch(QRect(int(x), int(y), int(w), int(h)))

    def _open_hero_from_notch(self) -> None:
        if getattr(self, "notch", None) is not None:
            self.window.set_notch_anchor(self.notch.frameGeometry())
        self.window.show_animated()

    def _toggle_hero_from_notch(self) -> None:
        if getattr(self, "notch", None) is not None:
            self.window.set_notch_anchor(self.notch.frameGeometry())
        if self.window.isVisible() and not getattr(self.window, "_hiding", False):
            self.window.hide_animated()
        else:
            self.window.show_animated()

    def _on_notch_submit(self, text: str) -> None:
        if not text.strip():
            return
        if getattr(self, "notch", None) is not None:
            self.window.set_notch_anchor(self.notch.frameGeometry())
        if not self.window.isVisible():
            self.window.show_animated()
        self.window.set_draft_text(text)
        self.window._submit()

    def _on_notch_voice_level(self, level: float) -> None:
        notch = getattr(self, "notch", None)
        if notch is not None and self.voice.state == "recording":
            notch.set_voice_state("recording", level)

    def _refresh_live_apps_sync_now(self) -> list[dict]:
        try:
            apps = scan_running_apps_sync(12, target_hwnd=self.window.target_hwnd)
        except Exception:
            apps = []
        self._apply_live_apps_state(apps)
        return apps

    def _refresh_live_apps_tick(self) -> None:
        try:
            apps = scan_running_apps_sync(12, target_hwnd=self.window.target_hwnd)
            self._apply_live_apps_state(apps)
        except Exception:
            pass

    def _apply_live_apps_state(self, apps: list[dict]) -> None:
        self.router.set_live_apps(apps)
        dot = getattr(self, "apps_dot", None)
        if dot is not None:
            dot.set_apps(apps)
        active = next((a for a in apps if a.get("is_active")), apps[0] if apps else None)
        app_name = str(active.get("name") or "") if active else ""
        category = str(active.get("category") or "") if active else ""
        if active and active.get("hwnd") and not self.window.isVisible():
            self.window.remember_target_window(int(active["hwnd"]))
        if getattr(self, "notch", None) is not None:
            self.notch.set_active_app(app_name)
        if getattr(self, "window", None) is not None:
            self.window.set_live_apps(apps)
            self.window.set_active_app_label(app_name, category)

    def _focus_running_app(self, hwnd: int) -> None:
        res = focus_coding_hwnd_sync(int(hwnd))
        if not res.get("error"):
            self.window.remember_target_window(int(hwnd))
            self._refresh_live_apps_sync_now()
        else:
            self.window.show_toast(str(res["error"]))

    def _ask_hero_for_app(self, hwnd: int) -> None:
        focus_coding_hwnd_sync(int(hwnd))
        self.window.remember_target_window(int(hwnd))
        self._refresh_live_apps_sync_now()
        self._open_hero_from_notch()

    def _refresh_notch_sessions(self) -> None:
        notch = getattr(self, "notch", None)
        if notch is None or not bool(getattr(getattr(self.cfg, "features", None), "notch_island", True)):
            return
        try:
            sessions = scan_coding_sessions_sync(6)
            notch.set_coding_sessions(sessions)
            import psutil
            mem = psutil.virtual_memory()
            notch.set_stats_summary(f"RAM {mem.percent:.0f}%")
        except Exception:
            pass

    def _focus_coding_session(self, hwnd: int) -> None:
        focus_coding_hwnd_sync(hwnd)

    def _start_dictate_anywhere(self) -> None:
        try:
            import win32gui
            fg = win32gui.GetForegroundWindow()
            if fg:
                self.window.remember_target_window(fg)
        except Exception:
            pass
        self._dictate_pending = True
        self._dictate_target_hwnd = self.window.target_hwnd
        self._on_mic()

    @staticmethod
    def _parse_dictation_command(text: str) -> tuple[str, str, int]:
        """Parse a spoken Dictate Mode phrase into an editing action or literal text."""
        raw = str(text or "").strip()
        low = re.sub(r"\s+", " ", raw.lower().rstrip(".!? ")).strip()

        m_del_words = re.fullmatch(r"(?:delete|erase|remove)\s+(?:last\s+)?(\d+)\s+words?", low)
        if m_del_words:
            return ("hotkey", "ctrl+backspace", max(1, min(20, int(m_del_words[1]))))
        m_bs_n = re.fullmatch(r"(?:delete|backspace|erase)\s+(\d+)\s+times?", low)
        if m_bs_n:
            return ("key", "backspace", max(1, min(20, int(m_bs_n[1]))))
        m_move_n = re.fullmatch(r"(?:move|go|arrow)\s+(left|right|up|down)(?:\s+(\d+)(?:\s+times?)?)?", low)
        if m_move_n:
            return ("key", m_move_n[1], max(1, min(20, int(m_move_n[2] or 1))))
        m_word_n = re.fullmatch(r"(next|previous|prev|last)\s+(\d+)\s+words?", low)
        if m_word_n:
            direction = "right" if m_word_n[1] == "next" else "left"
            return ("hotkey", f"ctrl+{direction}", max(1, min(20, int(m_word_n[2]))))

        cmd_map: dict[str, tuple[str, str, int]] = {
            "delete": ("key", "backspace", 1),
            "backspace": ("key", "backspace", 1),
            "press backspace": ("key", "backspace", 1),
            "delete forward": ("key", "delete", 1),
            "delete next": ("key", "delete", 1),
            "delete next word": ("hotkey", "ctrl+delete", 1),
            "delete word": ("hotkey", "ctrl+backspace", 1),
            "delete last word": ("hotkey", "ctrl+backspace", 1),
            "erase word": ("hotkey", "ctrl+backspace", 1),
            "remove word": ("hotkey", "ctrl+backspace", 1),
            "delete line": ("clear_line", "", 1),
            "clear line": ("clear_line", "", 1),
            "duplicate line": ("dup_line", "", 1),
            "select line": ("select_line", "", 1),
            "select word": ("hotkey", "ctrl+shift+left", 1),
            "select left": ("hotkey", "shift+left", 1),
            "select right": ("hotkey", "shift+right", 1),
            "select to start": ("hotkey", "shift+home", 1),
            "select to end": ("hotkey", "shift+end", 1),
            "delete all": ("clear_all", "", 1),
            "clear all": ("clear_all", "", 1),
            "erase all": ("clear_all", "", 1),
            "clear text": ("clear_all", "", 1),
            "clear box": ("clear_all", "", 1),
            "delete that": ("hotkey", "ctrl+z", 1),
            "scratch that": ("hotkey", "ctrl+z", 1),
            "undo": ("hotkey", "ctrl+z", 1),
            "undo that": ("hotkey", "ctrl+z", 1),
            "redo": ("hotkey", "ctrl+y", 1),
            "redo that": ("hotkey", "ctrl+y", 1),
            "select all": ("hotkey", "ctrl+a", 1),
            "highlight all": ("hotkey", "ctrl+a", 1),
            "copy": ("hotkey", "ctrl+c", 1),
            "copy that": ("hotkey", "ctrl+c", 1),
            "copy all": ("copy_all", "", 1),
            "cut": ("hotkey", "ctrl+x", 1),
            "cut that": ("hotkey", "ctrl+x", 1),
            "paste": ("hotkey", "ctrl+v", 1),
            "paste that": ("hotkey", "ctrl+v", 1),
            "bold": ("hotkey", "ctrl+b", 1),
            "italic": ("hotkey", "ctrl+i", 1),
            "underline": ("hotkey", "ctrl+u", 1),
            "new line": ("key", "enter", 1),
            "newline": ("key", "enter", 1),
            "next line": ("key", "enter", 1),
            "enter": ("key", "enter", 1),
            "press enter": ("key", "enter", 1),
            "hit enter": ("key", "enter", 1),
            "send": ("key", "enter", 1),
            "new paragraph": ("key", "enter", 2),
            "double enter": ("key", "enter", 2),
            "tab": ("key", "tab", 1),
            "press tab": ("key", "tab", 1),
            "space": ("key", "space", 1),
            "press space": ("key", "space", 1),
            "escape": ("key", "esc", 1),
            "cancel": ("key", "esc", 1),
            "save": ("hotkey", "ctrl+s", 1),
            "save file": ("hotkey", "ctrl+s", 1),
            "find": ("hotkey", "ctrl+f", 1),
            "zoom in": ("hotkey", "ctrl+=", 1),
            "zoom out": ("hotkey", "ctrl+-", 1),
            "reset zoom": ("hotkey", "ctrl+0", 1),
            "left": ("key", "left", 1),
            "right": ("key", "right", 1),
            "up": ("key", "up", 1),
            "down": ("key", "down", 1),
            "next word": ("hotkey", "ctrl+right", 1),
            "previous word": ("hotkey", "ctrl+left", 1),
            "last word": ("hotkey", "ctrl+left", 1),
            "page up": ("key", "pageup", 1),
            "page down": ("key", "pagedown", 1),
            "start of line": ("key", "home", 1),
            "go to start": ("key", "home", 1),
            "end of line": ("key", "end", 1),
            "go to end": ("key", "end", 1),
            "top of page": ("hotkey", "ctrl+home", 1),
            "go to top": ("hotkey", "ctrl+home", 1),
            "bottom of page": ("hotkey", "ctrl+end", 1),
            "go to bottom": ("hotkey", "ctrl+end", 1),
        }
        if low in cmd_map:
            return cmd_map[low]
        if low in {
            "repeat", "repead", "repeat that", "repead that",
            "repeat the text", "repead the text", "repeat text", "repead text",
            "repeat last text", "type that again", "say that again", "say it again",
            "repeat again", "repeat it",
        }:
            return ("repeat_last", "", 1)

        # Casing prefixes: "all caps hello", "lowercase HELLO", "title case hello world"
        cleaned = raw
        m_case = re.fullmatch(r"(all\s+caps|uppercase|lowercase|lower\s+case|capitalize|title\s+case)\s+(.+)", raw, flags=re.IGNORECASE)
        if m_case:
            mode_c = re.sub(r"\s+", " ", m_case[1].lower()).strip()
            body = m_case[2].strip()
            if mode_c in {"all caps", "uppercase"}:
                cleaned = body.upper()
            elif mode_c in {"lowercase", "lower case"}:
                cleaned = body.lower()
            elif mode_c == "capitalize":
                cleaned = body[:1].upper() + body[1:]
            else:
                cleaned = body.title()

        # Inline spoken punctuation & symbol replacements for normal dictation
        punct_rules = (
            (r"\s+\b(?:full stop|period)\b", "."),
            (r"\s+\bcomma\b", ","),
            (r"\s+\bquestion mark\b", "?"),
            (r"\s+\bexclamation mark\b", "!"),
            (r"\s+\bsemicolon\b", ";"),
            (r"\s+\bcolon\b", ":"),
            (r"\bopen (?:bracket|parenthesis)\b", "("),
            (r"\bclose (?:bracket|parenthesis)\b", ")"),
            (r"\bopen square bracket\b", "["),
            (r"\bclose square bracket\b", "]"),
            (r"\s+\b(?:dash|hyphen)\b\s+", "-"),
            (r"\s+\bunderscore\b\s+", "_"),
            (r"\s+\bslash\b\s+", "/"),
            (r"\bat sign\b", "@"),
            (r"\b(?:hashtag|hash sign)\b", "#"),
            (r"\bdollar sign\b", "$"),
            (r"\bpercent sign\b", "%"),
            (r"\bampersand\b", "&"),
        )
        for pat, rep in punct_rules:
            cleaned = re.sub(pat, rep, cleaned, flags=re.IGNORECASE)
        return ("type", cleaned, 1)

    async def _deliver_dictation(self, text: str, hwnd: int | None) -> None:
        ctx = ToolContext(
            config=self.cfg.tools,
            confirm=self._confirm_dialog,
            target_hwnd=hwnd,
            features=getattr(self.cfg, "features", None),
            config_manager=self.cfg_manager,
        )
        kind, payload, count = self._parse_dictation_command(text)
        notch = getattr(self, "notch", None)
        res: dict = {}
        try:
            if kind == "repeat_last":
                last_full = str(getattr(self, "_last_dictate_full_text", "") or "").strip()
                if not last_full:
                    res = {"error": "Nothing to repeat yet."}
                    label = "Nothing to repeat"
                else:
                    kind = "type"
                    payload = last_full
            if kind == "type":
                prev_hwnd = getattr(self, "_last_dictate_hwnd", None)
                prev_txt = str(getattr(self, "_last_dictate_tail", "") or "")
                out_txt = payload
                if prev_hwnd == hwnd and prev_txt and out_txt:
                    if prev_txt[-1] in ".?!":
                        out_txt = out_txt[0].upper() + out_txt[1:]
                    if not prev_txt[-1].isspace() and out_txt[0] not in ".,!?;:)]}":
                        out_txt = " " + out_txt
                elif out_txt and not prev_txt and out_txt[0].islower():
                    out_txt = out_txt[0].upper() + out_txt[1:]
                res = await type_text(ctx, out_txt, "")
                if "error" not in res:
                    self._last_dictate_hwnd = hwnd
                    self._last_dictate_tail = out_txt[-4:]
                    self._last_dictate_full_text = payload
                label = "Typed dictation"
            elif kind != "repeat_last":
                if kind in {"clear_all", "clear_line"} or (kind == "key" and payload == "enter"):
                    self._last_dictate_tail = ""
                from tools.system_actions import _focus_window
                import pyautogui

                if hwnd:
                    await asyncio.to_thread(_focus_window, hwnd)
                    await asyncio.sleep(0.05)

                def _run_dictation_keys() -> None:
                    if kind == "key":
                        for _ in range(count):
                            pyautogui.press(payload)
                    elif kind == "hotkey":
                        keys = [k.strip() for k in payload.split("+") if k.strip()]
                        for _ in range(count):
                            pyautogui.hotkey(*keys)
                    elif kind == "clear_all":
                        pyautogui.hotkey("ctrl", "a")
                        pyautogui.press("backspace")
                    elif kind == "copy_all":
                        pyautogui.hotkey("ctrl", "a")
                        pyautogui.hotkey("ctrl", "c")
                    elif kind == "clear_line":
                        pyautogui.press("home")
                        pyautogui.hotkey("shift", "end")
                        pyautogui.press("backspace")
                    elif kind == "select_line":
                        pyautogui.press("home")
                        pyautogui.hotkey("shift", "end")
                    elif kind == "dup_line":
                        pyautogui.press("home")
                        pyautogui.hotkey("shift", "end")
                        pyautogui.hotkey("ctrl", "c")
                        pyautogui.press("right")
                        pyautogui.press("enter")
                        pyautogui.hotkey("ctrl", "v")

                await asyncio.to_thread(_run_dictation_keys)
                label = f"Dictation: {text.strip()[:22]}"
        except Exception as exc:
            res = {"error": str(exc)}
            label = "Couldn't type there"
        if notch is not None:
            default_lbl = "DICTATE" if getattr(getattr(self.cfg, "features", None), "dictate_to_app", False) else "Hero"
            notch.set_status("Couldn't type there" if "error" in res else label)
            QTimer.singleShot(2200, lambda: notch.set_status(
                "DICTATE" if getattr(getattr(self.cfg, "features", None), "dictate_to_app", False) else "Hero"
            ))

    def _on_edge_orb_drop(self, paths: list) -> None:
        if not self.window.isVisible():
            self.window.show_animated()
        for p in paths:
            self.window.add_attachment(p)
        self.window.show_toast(f"Attached {len(paths)} file(s) to Hero.")

    def _set_live_talk_enabled(self, enabled: bool) -> None:
        if getattr(self.cfg, "features", None) is not None:
            self.cfg.features.live_talk = bool(enabled)
        self.window.set_live_talk_enabled(bool(enabled))
        self._live_silence_streak = 0
        if not enabled:
            self._awaiting_live_talk = False
            self._voice_turn_pending = False
            if getattr(self.voice, "state", "") in ("recording", "transcribing"):
                self.voice.cancel()
        self.cfg_manager.save()
        if enabled:
            self.window.show_toast("Live Talk on — listening…")
            if self.cfg.voice.enabled and self.window.isVisible() and not getattr(self.window, "_hiding", False):
                QTimer.singleShot(150, self._trigger_live_talk)
        else:
            self.window.show_toast("Live Talk disabled.")

    def _on_live_silence(self) -> None:
        if not getattr(getattr(self.cfg, "features", None), "live_talk", False):
            return
        if not self.cfg.voice.enabled or not self.window.isVisible() or getattr(self.window, "_hiding", False):
            return
        streak = int(getattr(self, "_live_silence_streak", 0)) + 1
        self._live_silence_streak = streak
        if streak <= 1:
            QTimer.singleShot(250, self._trigger_live_talk)
        else:
            self.window.set_status("Live paused · click Mic")

    def _on_voice_error(self, message: str) -> None:
        self._awaiting_live_talk = False
        self._voice_turn_pending = False
        self.window.show_toast(message)

    async def _read_response(self, text: str, force: bool = False) -> None:
        try:
            await self.tts.speak(text, force=force)
        except asyncio.CancelledError:
            self._awaiting_live_talk = False
            raise
        finally:
            if self._readback_task is asyncio.current_task():
                self._readback_task = None
                self.voice.set_blocked("synthesis", False)
                if self._awaiting_live_talk:
                    self._awaiting_live_talk = False
                    if getattr(getattr(self.cfg, "features", None), "live_talk", False) and self.cfg.voice.enabled:
                        QTimer.singleShot(350, self._trigger_live_talk)

    def _on_tts_speaking_changed(self, speaking: bool) -> None:
        self.voice.set_blocked("playback", speaking)
        if not speaking and self._awaiting_live_talk:
            self._awaiting_live_talk = False
            if getattr(getattr(self.cfg, "features", None), "live_talk", False) and self.cfg.voice.enabled:
                QTimer.singleShot(350, self._trigger_live_talk)
        elif not speaking:
            self._schedule_idle_trim(15000)

    def _trigger_live_talk(self) -> None:
        if not getattr(getattr(self.cfg, "features", None), "live_talk", False):
            return
        if (
            not self.cfg.voice.enabled
            or not self.window.isVisible()
            or getattr(self.window, "_hiding", False)
            or self.router.busy
            or self._snip_overlay is not None
            or self._readback_task is not None
        ):
            return
        if getattr(self.voice, "state", "") == "review" and callable(getattr(self.voice, "complete_review", None)):
            self.voice.complete_review()
        if getattr(self.voice, "state", "") not in ("idle", "listening", "paused"):
            return
        starter = getattr(self.voice, "start_live_recording", None)
        if callable(starter):
            starter()
        else:
            self.voice.toggle_recording()

    @asyncSlot()
    async def _retry_offline(self) -> None:
        if not self.cfg.ollama.enabled:
            self.window.show_toast("Offline models are disabled. Use API retry.")
            return
        await self._retry_turn(offline=True)

    @asyncSlot()
    async def _retry_api(self) -> None:
        await self._retry_turn(offline=False)

    async def _retry_turn(self, offline: bool) -> None:
        if self.router.busy or self.voice.state in ("recording", "transcribing"):
            self.window.show_toast("Finish or cancel recording before retrying.")
            return
        self.voice.set_blocked("chat", True)
        self.window.begin_assistant()
        self.window.set_busy(True)
        self._turn_task = asyncio.current_task()
        try:
            if offline:
                await self.router.retry_last_offline()
            else:
                await self.router.retry_last()
        except asyncio.CancelledError:
            log.info("Turn cancelled by terminate command")
            self.window.on_finished("*(Command terminated)*")
        finally:
            self._turn_task = None
            self.window.set_busy(False)
            self.voice.set_blocked("chat", False)

    @asyncSlot()
    async def _start_snip(self) -> None:
        await self._begin_snip("attach")

    @asyncSlot()
    async def _start_read_snip(self) -> None:
        if self.router.busy:
            self.window.show_toast("Finish the current reply before reading the screen.")
            return
        await self._begin_snip("read")

    async def _begin_snip(self, mode: str) -> bool:
        if self._snip_overlay is not None:
            return False
        self._snip_mode = mode
        self.window.suppress_hide(True)
        self.window.hide()
        await asyncio.sleep(0.18)
        try:
            info = await asyncio.to_thread(capture_full_screen, 0)
            base = await asyncio.to_thread(self._load_image, info["path"])
        except Exception as exc:
            log.exception("Snip capture failed")
            self.window.show_toast(f"Screen capture failed: {exc}")
            self.window.suppress_hide(False)
            self.window.show_animated()
            return False
        # The overlay works from the in-memory image; never keep the
        # full-desktop base capture on disk.
        discard_capture(info["path"])
        dpr = QGuiApplication.primaryScreen().devicePixelRatio()
        overlay = SnipOverlay(base, dpr)
        overlay.snipped.connect(self._on_snipped)
        overlay.cancelled.connect(self._on_snip_cancelled)
        self._snip_overlay = overlay
        overlay.show()
        overlay.activateWindow()
        overlay.setFocus()
        return True

    @staticmethod
    def _load_image(path: str) -> Image.Image:
        image = Image.open(path)
        image.load()
        return image.convert("RGB")

    def _on_snipped(self, path: str) -> None:
        self._snip_overlay = None
        self.window.suppress_hide(False)
        self.window.show_animated()
        if self._snip_mode == "explain":
            if not getattr(getattr(self.cfg, "features", None), "snip_explain", True):
                self.window.show_toast("Snip & Explain is disabled in Settings -> Features.")
                return
            asyncio.ensure_future(self._submit_explain_snip(path))
        elif self._snip_mode == "read":
            if self._snip_future is not None and not self._snip_future.done():
                # A chat/voice tool is awaiting this snip; it owns the readback.
                self._snip_future.set_result(path)
            else:
                self.window.begin_assistant()
                self._readback_task = asyncio.create_task(self._read_aloud_flow(path))
        else:
            self.window.add_attachment(path)

    async def _submit_explain_snip(self, path: str) -> None:
        for _ in range(40):
            if not self.router.busy:
                break
            await asyncio.sleep(0.05)
        self.window.add_attachment(path)
        self.window.submit_text("Explain or solve clearly what is shown in this screen region.")

    def _on_snip_cancelled(self) -> None:
        self._snip_overlay = None
        if self._snip_future is not None and not self._snip_future.done():
            self._snip_future.set_result(None)
        self.window.suppress_hide(False)
        self.window.show_animated()

    async def _read_aloud_flow(self, path: str) -> None:
        """Button/tray flow: extract, show and speak; render the outcome."""
        try:
            result = await self._extract_and_speak(path)
        except asyncio.CancelledError:
            self.window.on_finished("*(Screen reading terminated)*")
            return
        finally:
            if self._readback_task is asyncio.current_task():
                self._readback_task = None
        self.window.on_finished(result.get("final_reply") or "Screen reading finished.")

    async def _extract_and_speak(self, path: str) -> dict:
        """Shared readback core for the button, tray and chat/voice flows."""
        self.window.set_status("Reading screen text…")
        try:
            text = await extract_image_text(
                path, gemini=self.router.gemini,
                tesseract_cmd=self.cfg.tools.tesseract_cmd,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            message = str(exc) or "Could not read text from that region."
            return {"error": message, "verified": False, "final_reply": message}
        finally:
            # The snip crop is transient: the text lives on, the image does not.
            discard_capture(path)
        if not text:
            message = "No readable text was found in that region. Snip a clearer or larger area."
            return {"error": message, "verified": False, "final_reply": message}
        previous = self._readback_task
        if previous is not None and previous is not asyncio.current_task():
            previous.cancel()
        self.voice.set_blocked("synthesis", True)
        try:
            # Explicit read-aloud request: speak even if auto-readback is off.
            await self.tts.speak(text, force=True)
        finally:
            self.voice.set_blocked("synthesis", False)
        return {"text": text, "verified": True, "final_reply": text}

    async def _read_screen_for_tool(self) -> dict:
        """Chat/voice 'read screen' / 'spell it': snip, then extract and speak."""
        if self._snip_overlay is not None:
            return {"error": "A snip is already in progress.",
                    "final_reply": "A snip is already in progress."}
        self._snip_future = asyncio.get_running_loop().create_future()
        if not await self._begin_snip("read"):
            self._snip_future = None
            return {"error": "Screen capture failed; nothing was read.",
                    "final_reply": "Screen capture failed; nothing was read."}
        try:
            path = await self._snip_future
        except asyncio.CancelledError:
            if self._snip_overlay is not None:
                self._snip_overlay.close()
                self._snip_overlay = None
            raise
        finally:
            self._snip_future = None
        if path is None:
            return {"error": "Screen reading cancelled.", "cancelled": True,
                    "final_reply": "Screen reading cancelled. Nothing was read."}
        result = await self._extract_and_speak(path)
        if "error" not in result:
            # The turn's finished signal would otherwise read the same text twice.
            self._skip_next_readback = True
        return result

    def _on_attach(self) -> None:
        self.window.suppress_hide(True)
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Attach image or file",
            str(Path.home()),
            "Images & Docs (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.pdf *.docx *.txt *.md *.py *.csv);;All files (*.*)",
        )
        self.window.suppress_hide(False)
        if path:
            self.window.add_attachment(path)
        self.window.activateWindow()
        self.window._input.setFocus()

    async def _confirm_dialog(self, title: str, message: str) -> bool:
        return await self.window.confirm_inline(title, message)

    def _on_mic(self) -> None:
        self._awaiting_live_talk = False
        if self._readback_task is not None:
            self._readback_task.cancel()
            self._readback_task = None
        self.tts.stop()
        self.voice.set_blocked("synthesis", False)
        self.voice.set_blocked("playback", False)
        self.voice.toggle_recording()

    def _select_microphone(self, name: str) -> None:
        self.voice.set_input_device(name)
        self.cfg_manager.save()

    def _cancel_voice(self) -> None:
        self._awaiting_live_talk = False
        self.voice.cancel()
        self.window.show_toast("Voice cancelled. Late transcription results will be ignored.")

    def _discard_voice(self) -> None:
        self.window.discard_voice_transcript()
        self._voice_draft = ""
        self.voice.complete_review()

    def _on_recording_started(self) -> None:
        # Never raise/activate over the app being dictated into: stealing focus
        # would retarget later window/typing commands away from the user's work.
        if getattr(self, "_dictate_pending", False) or (
            getattr(getattr(self.cfg, "features", None), "dictate_to_app", False)
            and not self.window.isVisible()
            and getattr(self.window, "target_hwnd", None)
        ):
            self._dictate_pending = True
            self._dictate_target_hwnd = self.window.target_hwnd
            return
        if not self.window.isVisible():
            self.window.show_animated()

    def _on_voice_state(self, state: str) -> None:
        self.window.set_voice_state(state)
        self.tray.set_voice_state(state)
        notch = getattr(self, "notch", None)
        if notch is not None:
            notch.set_voice_state(state)
        if state != "transcribing" and self._transcription_task is not None:
            self._transcription_task.cancel()
            self._transcription_task = None

    def _on_audio_ready(self, wav_data: bytes, token: int) -> None:
        self._transcription_task = asyncio.create_task(self._transcribe_recording(wav_data, token))

    async def _transcribe_recording(self, wav_data: bytes, token: int) -> None:
        try:
            text = await self.router.transcribe_audio(wav_data)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            # The provider method only emits sanitized errors; never expose
            # raw SDK exceptions, requests, transcripts or audio here.
            from core.events import ProviderError
            message = str(exc) if isinstance(exc, ProviderError) else "Voice recognition failed. Try again."
            self._transcription_task = None
            self.voice.complete_transcription(token, error=message)
            return
        self._transcription_task = None
        self.voice.complete_transcription(token, text)

    def _on_transcript(self, text: str) -> None:
        cleaned = text.strip()
        cleaned = re.sub(
            r"^(?:(?:hey|ok|okay|hi|hello|he)\s+hero|hero)\s*[,:;-]?\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        final_text = cleaned or text.strip()
        self._live_silence_streak = 0
        if getattr(getattr(self.cfg, "features", None), "live_talk", False) and final_text.lower().rstrip(".!? ") in {
            "stop live talk", "turn off live talk", "disable live talk", "exit live talk", "stop continuous talk",
        }:
            if callable(getattr(self.voice, "complete_review", None)):
                self.voice.complete_review()
            self._set_live_talk_enabled(False)
            return
        low_cmd = re.sub(r"\s+", " ", final_text.lower().rstrip(".!? ")).strip()
        if low_cmd in {
            "turn off dictate mode", "turn of dictate mode", "turn off dictate", "turn of dictate",
            "stop dictate mode", "stop dictate", "exit dictate mode", "leave dictate mode",
            "disable dictate mode", "disable dictate", "dictate mode off", "switch off dictate mode",
            "turn off dictation", "turn of dictation", "turn off dictation mode", "turn of dictation mode",
            "stop dictation", "exit dictation", "disable dictation",
        }:
            self._dictate_pending = False
            self._dictate_target_hwnd = None
            self._last_dictate_tail = ""
            if getattr(self.cfg, "features", None) is not None:
                self.cfg.features.dictate_to_app = False
                if hasattr(self, "cfg_manager"):
                    self.cfg_manager.save()
            if callable(getattr(self.voice, "complete_review", None)):
                self.voice.complete_review()
            notch = getattr(self, "notch", None)
            if notch is not None:
                notch.set_status("Hero")
            self.window.show_toast("Dictate mode turned off.")
            return
        if low_cmd in {
            "go to dictate mode", "enter dictate mode", "start dictate mode", "open dictate mode",
            "turn on dictate mode", "enable dictate mode", "dictate mode on", "switch on dictate mode",
            "turn on dictate", "go to dictation mode", "start dictation mode", "turn on dictation",
        }:
            self._last_dictate_tail = ""
            if getattr(self.cfg, "features", None) is not None:
                self.cfg.features.dictate_to_app = True
                if hasattr(self, "cfg_manager"):
                    self.cfg_manager.save()
            if callable(getattr(self.voice, "complete_review", None)):
                self.voice.complete_review()
            notch = getattr(self, "notch", None)
            if notch is not None:
                notch.set_status("DICTATE")
            self.window.show_toast("Dictate mode on — say 'turn off dictate mode' to stop.")
            return
        if getattr(self, "_dictate_pending", False):
            self._dictate_pending = False
            tgt_hwnd = getattr(self, "_dictate_target_hwnd", None) or getattr(self.window, "target_hwnd", None)
            self._dictate_target_hwnd = None
            self.voice.complete_review()
            if final_text:
                asyncio.create_task(self._deliver_dictation(final_text, tgt_hwnd))
            return
        if not self.window.isVisible():
            self.window.show_animated()
        self.window.insert_voice_transcript(final_text)
        # Review-first: even a wake transcript waits for Send unless the user
        # explicitly opted into voice.auto_submit (or Live Talk mode).
        auto_send = getattr(getattr(self.cfg, "features", None), "live_talk", False) or (
            getattr(self.voice, "last_mode", "") == "wake"
            and getattr(self.cfg.voice, "auto_submit", False)
        )
        if auto_send and not self.router.busy:
            self._voice_turn_pending = bool(getattr(getattr(self.cfg, "features", None), "live_talk", False))
            self.window._submit()

    def _arm_summon_hotkey(self, hotkey: str) -> None:
        if self._summon_hotkey_handle is not None:
            try:
                keyboard.remove_hotkey(self._summon_hotkey_handle)
            except Exception:
                pass
            self._summon_hotkey_handle = None
        try:
            self._summon_hotkey_handle = keyboard.add_hotkey(
                hotkey,
                lambda: self._bridge.triggered.emit("toggle"),
                suppress=True,
            )
            log.info("Toggle hotkey armed: %s", hotkey)
        except Exception as exc:
            log.warning("Could not register toggle hotkey %s: %s", hotkey, exc)
            if hotkey.strip().lower() != "ctrl+space":
                try:
                    self._summon_hotkey_handle = keyboard.add_hotkey(
                        "ctrl+space",
                        lambda: self._bridge.triggered.emit("toggle"),
                        suppress=True,
                    )
                    log.info("Toggle hotkey fell back to safe default: ctrl+space")
                except Exception as fb_exc:
                    log.warning("Fallback toggle hotkey ctrl+space also failed: %s", fb_exc)

    def _check_autopilot_routines(self) -> None:
        try:
            from tools.power_suite import check_due_routines_sync

            fired = check_due_routines_sync()
            if fired and hasattr(self, "window"):
                for note in fired:
                    self.window.show_toast(note)
        except Exception:
            pass

    def _populate_settings(self) -> None:
        self.window.set_settings_values(self.cfg.model_dump())
        self.window.set_memory_facts(self.memory.get_facts())
        self.window.set_macros(self.memory.list_macros())

    def _open_settings_from_tray(self) -> None:
        self._populate_settings()
        if not self.window.isVisible():
            self.window.show_animated()
        self.window.show_settings_panel(True)

    def _open_config_file(self) -> None:
        try:
            if not self.cfg_manager.path.exists():
                self.cfg_manager.save()
            os.startfile(str(self.cfg_manager.path))
        except Exception as exc:
            self.window.show_toast(f"Could not open config.json: {exc}")

    def _open_data_dir(self) -> None:
        try:
            os.startfile(str(self.data_dir))
        except Exception as exc:
            self.window.show_toast(f"Could not open data folder: {exc}")

    def _open_log_file(self) -> None:
        try:
            log_path = self.data_dir / "hero.log"
            if log_path.exists():
                os.startfile(str(log_path))
            else:
                self.window.show_toast("hero.log does not exist yet.")
        except Exception as exc:
            self.window.show_toast(f"Could not open hero.log: {exc}")

    def _create_desktop_shortcut(self) -> None:
        try:
            import ctypes
            import win32com.client

            from tools.process_manager import ROOT

            shell = win32com.client.Dispatch("WScript.Shell")
            desktop = shell.SpecialFolders("Desktop")
            lnk_path = Path(desktop) / "Hero.lnk"
            sc = shell.CreateShortcut(str(lnk_path))
            pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
            sc.TargetPath = str(pythonw if pythonw.exists() else Path(sys.executable))
            sc.Arguments = '"tools\\process_manager.py" toggle'
            sc.WorkingDirectory = str(ROOT)
            ico = ROOT / "assets" / "hero.ico"
            if ico.exists():
                sc.IconLocation = f"{ico},0"
            sc.Description = "Launch Hero if stopped, or End Hero if running"
            sc.WindowStyle = 7
            sc.Save()
            ctypes.windll.shell32.SHChangeNotify(0x00001000, 0x0005 | 0x1000, str(desktop), None)
            self.window.show_toast("Desktop toggle shortcut (Hero.lnk) updated.")
        except Exception as exc:
            self.window.show_toast(f"Shortcut update failed: {exc}")

    @asyncSlot(str, str)
    async def _test_voice_preview(self, voice_name: str, rate: str) -> None:
        prev_voice, prev_rate = self.cfg.voice.tts_voice, self.cfg.voice.tts_rate
        self.cfg.voice.tts_voice = voice_name or prev_voice
        self.cfg.voice.tts_rate = rate or prev_rate
        try:
            await self.tts.speak("Hero voice check ready.", force=True)
        finally:
            self.cfg.voice.tts_voice = prev_voice
            self.cfg.voice.tts_rate = prev_rate

    def _add_memory_fact(self, key: str, value: str) -> None:
        self.memory.remember_fact(key, value)
        self.window.set_memory_facts(self.memory.get_facts())
        self.window.show_toast(f"Saved rule '{key}'.")

    def _delete_memory_fact(self, key: str) -> None:
        if self.memory.forget_fact(key):
            self.window.set_memory_facts(self.memory.get_facts())
            self.window.show_toast(f"Removed '{key}'.")

    def _add_macro(self, trigger: str, command: str) -> None:
        if self.memory.save_macro(trigger, command):
            macros = self.memory.list_macros()
            self.window.set_macros(macros)
            self.window.set_custom_macro_pills(macros)
            self.window.show_toast(f"Saved macro '{trigger.strip().lower()}'.")

    def _delete_macro(self, trigger: str) -> None:
        if self.memory.delete_macro(trigger):
            macros = self.memory.list_macros()
            self.window.set_macros(macros)
            self.window.set_custom_macro_pills(macros)
            self.window.show_toast(f"Removed macro '{trigger.strip().lower()}'.")

    def _on_clipboard_changed(self) -> None:
        if not getattr(getattr(self.cfg, "features", None), "clipboard_history", True):
            return
        cb = QApplication.clipboard()
        if cb is None:
            return
        try:
            text = (cb.text() or "").strip()
        except Exception:
            return
        if not text or text == self._last_clipboard_seen:
            return
        self._last_clipboard_seen = text
        self.memory.record_clipboard(text)

    def _refresh_timer_pill(self) -> None:
        if not getattr(getattr(self.cfg, "features", None), "timer_header_pill", True):
            self.window.set_active_timer(None)
            return
        timers = active_timers_snapshot()
        if not timers:
            self.window.set_active_timer(None)
            return
        soonest = timers[0]
        self.window.set_active_timer(soonest["remaining_seconds"], soonest["label"])

    def _cancel_active_timers(self) -> None:
        count = cancel_all_timers()
        self.window.set_active_timer(None)
        if count:
            self.window.show_toast(f"Cancelled {count} active timer(s).")

    @asyncSlot()
    async def _clear_all_history(self) -> None:
        if self.router.busy:
            self.window.show_toast("Wait for the current reply before clearing history.")
            return
        confirmed = await self._confirm_dialog(
            "Clear All Chat History",
            "Delete all saved chat sessions and messages? Permanent facts will be kept.",
        )
        if not confirmed:
            return
        removed = self.memory.clear_chat_history()
        self.router.history.clear()
        self.window.clear_transcript()
        self.window.set_chat_history([])
        self.window.show_toast(f"Cleared {removed} stored messages.")

    @asyncSlot()
    async def _trim_ram_now(self) -> None:
        from tools.productivity_tools import optimize_system

        res = await asyncio.to_thread(optimize_system, action="clean_ram")
        self.window.show_toast(res.get("final_reply") or "RAM trimmed.")

    def _rebuild_file_index(self) -> None:
        self.file_index.start_background_index()
        self.window.show_toast("File index refresh started.")

    def _apply_and_save_settings(self, updates: dict) -> None:
        from core.config_manager import ConfigModel

        old_hotkey = self.cfg.ui.hotkey
        old_ptt = self.cfg.voice.push_to_talk_hotkey
        old_autostart = bool(getattr(getattr(self.cfg, "features", None), "autostart_windows", True))
        merged = self.cfg.model_dump()
        for section, vals in updates.items():
            if isinstance(vals, dict) and isinstance(merged.get(section), dict):
                merged[section].update(vals)
        try:
            validated = ConfigModel.model_validate(merged)
        except Exception as exc:
            self.window.show_toast(f"Invalid setting: {exc}")
            return

        # Mutate existing section objects in place so references held by
        # components (TTS, VoiceInput, ToolContext, MemoryStore) stay current.
        for section_name in ("ui", "gemini", "ollama", "compat", "voice", "memory", "tools", "features"):
            target_sec = getattr(self.cfg, section_name, None)
            src_sec = getattr(validated, section_name, None)
            if target_sec is None or src_sec is None:
                continue
            for field_name in type(src_sec).model_fields:
                setattr(target_sec, field_name, getattr(src_sec, field_name))

        self.window.apply_ui_config(self.cfg.ui)
        self.tts.set_enabled(self.cfg.voice.tts_enabled)
        self.tray.set_voice_enabled(self.cfg.voice.tts_enabled)
        if not getattr(getattr(self.cfg, "features", None), "live_talk", False):
            self._awaiting_live_talk = False
            self._voice_turn_pending = False
        if hasattr(self.window, "set_live_talk_enabled"):
            self.window.set_live_talk_enabled(
                bool(getattr(getattr(self.cfg, "features", None), "live_talk", False))
            )
        if hasattr(self, "_sync_edge_orb"):
            self._sync_edge_orb()
        if hasattr(self, "_refresh_timer_pill"):
            self._refresh_timer_pill()
        new_autostart = bool(getattr(getattr(self.cfg, "features", None), "autostart_windows", True))
        if new_autostart != old_autostart:
            ok = sync_windows_autostart(new_autostart)
            if not ok:
                self.window.show_toast("Could not update Windows startup shortcut.")
        if self.cfg.ui.hotkey != old_hotkey:
            self._arm_summon_hotkey(self.cfg.ui.hotkey)
        if self.cfg.voice.push_to_talk_hotkey != old_ptt:
            self.voice.reload_config()
        if not self.router.busy:
            self.router.reload_providers()
        self.cfg_manager.save()
        self.window.show_toast("Settings saved.")

    def _show_chat_history(self) -> None:
        self.window.set_chat_history(self.router.list_chat_sessions())

    def _load_chat_session(self, session_id: str) -> None:
        if self.router.busy:
            self.window.show_toast("Wait for the current reply before switching chats.")
            return
        messages = self.router.load_chat_session(session_id)
        if not messages:
            self.window.show_toast("Could not load that chat session.")
            return
        self.window.render_restored_messages(messages)
        self.window.show_toast(f"Loaded {len(messages)} messages from history.")

    def _delete_chat_session(self, session_id: str) -> None:
        if self.router.busy:
            self.window.show_toast("Wait for the current reply before deleting a chat.")
            return
        was_active = session_id == self.memory.session_id
        if self.router.delete_chat_session(session_id):
            if was_active:
                self.router.history.clear()
                self.window.clear_transcript()
            self._show_chat_history()
            self.window.show_toast("Chat removed from history.")

    def _new_chat(self) -> None:
        """Start a fresh chat session, cancelling any running command if needed."""
        if self._turn_task is not None and not self._turn_task.done():
            self._turn_task.cancel()
            self._turn_task = None
        self.router.cancel_current_turn()
        self.voice.cancel()
        self._voice_draft = ""
        self.window.set_draft_text("")
        self.router.clear_session()
        self.window.clear_transcript()
        mem = getattr(self, "memory", None)
        if mem is not None and hasattr(self.window, "set_custom_macro_pills"):
            self.window.set_custom_macro_pills(mem.list_macros())
        self.window.set_busy(False)
        self.window.show_toast("New chat started.")

    def _handle_overlay_control(self, action: str, payload: dict | None = None) -> None:
        data = dict(payload or {})

        def _apply() -> None:
            if action == "clear":
                self.skydive_overlay.clear()
                if getattr(self, "notch", None) is not None:
                    self.notch.set_status("Hero", busy=False)
            elif action == "banner":
                txt = str(data.get("text") or "")
                self.skydive_overlay.set_banner(txt)
                if getattr(self, "notch", None) is not None:
                    self.notch.set_status(txt or "Hero", busy=bool(txt))
            elif action == "status":
                txt = str(data.get("text") or "Hero")
                if getattr(self, "notch", None) is not None:
                    self.notch.set_status(txt, busy=(txt != "Hero"))
            elif action == "shorts_live":
                msg = str(data.get("text") or "").strip()
                if msg and hasattr(self.window, "_bubbles"):
                    from ui.components.chat_bubble import ChatBubble

                    bubble = getattr(self, "_shorts_live_bubble", None)
                    try:
                        valid = bubble is not None and bubble in self.window._bubbles
                    except Exception:
                        valid = False
                    if not valid:
                        self.window._empty_hint.hide()
                        bubble = ChatBubble("assistant", self.window._ui)
                        self.window._add_bubble(bubble)
                        self._shorts_live_bubble = bubble
                    bubble.finish(msg)
                    bubble.set_status("Live")
                    if getattr(self, "notch", None) is not None:
                        scrolls = int(data.get("scrolls", 0))
                        notch_txt = str(data.get("notch") or f"SHORTS · {scrolls} scroll{'s' if scrolls != 1 else ''}")
                        self.notch.set_status(notch_txt, busy=True)
            elif action == "shorts_done":
                self._shorts_live_bubble = None
                if getattr(self, "notch", None) is not None:
                    self.notch.set_status("Hero", busy=False)
            elif action == "handsfree_grid":
                if getattr(self, "handsfree_grid", None) is not None:
                    if data.get("visible") and data.get("rect"):
                        self.handsfree_grid.show_rect(
                            tuple(int(v) for v in data["rect"]),
                            depth=int(data.get("depth") or 0),
                        )
                    else:
                        self.handsfree_grid.hide_grid()
            elif action == "handsfree_live":
                msg = str(data.get("text") or "").strip()
                if msg and hasattr(self.window, "_bubbles"):
                    from ui.components.chat_bubble import ChatBubble

                    bubble = getattr(self, "_handsfree_live_bubble", None)
                    try:
                        valid = bubble is not None and bubble in self.window._bubbles
                    except Exception:
                        valid = False
                    if not valid:
                        self.window._empty_hint.hide()
                        bubble = ChatBubble("assistant", self.window._ui)
                        self.window._add_bubble(bubble)
                        self._handsfree_live_bubble = bubble
                    bubble.finish(msg)
                    bubble.set_status("Live")
                if getattr(self, "notch", None) is not None:
                    self.notch.set_status(str(data.get("notch") or "HANDSFREE"), busy=True)
            elif action == "handsfree_done":
                self._handsfree_live_bubble = None
                if getattr(self, "handsfree_grid", None) is not None:
                    self.handsfree_grid.hide_grid()
                if getattr(self, "notch", None) is not None:
                    self.notch.set_status("Hero", busy=False)
            elif action == "cursor":
                self.skydive_overlay.move_ai_cursor(
                    int(data.get("x") or 0),
                    int(data.get("y") or 0),
                    tag=str(data.get("tag") or "Hero"),
                    banner=str(data.get("banner") or ""),
                )
            elif action == "highlight":
                rect = data.get("rect") or (0, 0, 120, 40)
                self.skydive_overlay.show_highlight(
                    tuple(int(v) for v in rect),
                    label=str(data.get("label") or ""),
                    banner=str(data.get("banner") or ""),
                    duration_ms=int(data.get("duration_ms") or 5000),
                )

        QTimer.singleShot(0, _apply)

    def _terminate_command(self) -> None:
        """Terminate any currently running command, tool execution, or voice transcription."""
        self._awaiting_live_talk = False
        terminated = False
        if is_skydive_active():
            request_skydive_stop()
            terminated = True
        ov = getattr(self, "skydive_overlay", None)
        if ov is not None:
            ov.clear()
        if self._turn_task is not None and not self._turn_task.done():
            self._turn_task.cancel()
            self._turn_task = None
            terminated = True
        if self.router.busy:
            self.router.cancel_current_turn()
            terminated = True
        if self._transcription_task is not None and not self._transcription_task.done():
            self._transcription_task.cancel()
            self._transcription_task = None
            terminated = True
        if self._readback_task is not None and not self._readback_task.done():
            self._readback_task.cancel()
            self._readback_task = None
            terminated = True
        self.tts.stop()
        if self.voice.state in ("recording", "transcribing"):
            self.voice.cancel()
            terminated = True
        self.window.set_busy(False)
        self.window.show_toast("Command terminated." if terminated else "No active command running.")

    def _clear_session(self) -> None:
        if self.router.busy:
            self.window.show_toast("Wait for the current reply before clearing the session.")
            return
        self.voice.cancel()
        self._voice_draft = ""
        self.window.set_draft_text("")
        self.router.clear_session()
        self.window.clear_transcript()
        self.window.show_toast("Session cleared.")

    def _toggle_voice(self) -> None:
        enabled = not self.cfg.voice.tts_enabled
        self.cfg.voice.tts_enabled = enabled
        self.tts.set_enabled(enabled)
        if not enabled and self._readback_task is not None:
            self._readback_task.cancel()
            self._readback_task = None
            self.voice.set_blocked("synthesis", False)
        self.tray.set_voice_enabled(enabled)
        self.cfg_manager.save()
        self.window.show_toast(f"Voice readback {'on' if enabled else 'off'}.")

    @asynccontextmanager
    async def _capture_without_hud(self):
        """Temporarily hide Hero's always-on-top HUD so screenshots stay unobstructed."""
        was_visible = self.window.isVisible()
        if was_visible:
            self.window.suppress_hide(True)
            self.window.hide()
            QApplication.processEvents()
            await asyncio.sleep(0.20)
        try:
            yield
        finally:
            if was_visible:
                self.window.setWindowOpacity(1.0)
                self.window.show()
                self.window.raise_()
                self.window.suppress_hide(False)

    def _handle_ui_control(self, action: str) -> dict:
        if action == "history":
            self._show_chat_history()
            self.window.show_history_panel(True)
            if not self.window.isVisible():
                self.window.show_animated()
            return {"action": "history", "verified": True, "final_reply": "Opened Hero chat history."}
        if action == "settings":
            self._populate_settings()
            self.window.show_settings_panel(True)
            if not self.window.isVisible():
                self.window.show_animated()
            return {"action": "settings", "verified": True, "final_reply": "Opened Hero settings."}
        if action == "explain_screen":
            if not getattr(getattr(self.cfg, "features", None), "snip_explain", True):
                return {
                    "error": "Snip & Explain is disabled in Settings -> Features.",
                    "final_reply": "Snip & Explain is disabled in Settings -> Features.",
                }
            self._awaiting_live_talk = False
            self._skip_next_readback = True
            asyncio.ensure_future(self._begin_snip("explain"))
            return {"action": "explain_screen", "verified": True, "final_reply": "Select a screen region to explain or solve."}
        if action == "export_chat":
            return self._export_current_chat()
        if action == "quit":
            # Delay briefly so remaining steps in a chained command (e.g. scheduled shutdown) finish first.
            QTimer.singleShot(800, self.quit)
            return {"action": "quit", "verified": True, "final_reply": "Closing Hero."}
        if action in {"notch_show", "notch_hide"}:
            show_n = action == "notch_show"
            if getattr(self.cfg, "features", None) is not None:
                self.cfg.features.notch_island = show_n
                self.cfg_manager.save()
            self._sync_edge_orb()
            return {"action": action, "verified": True, "final_reply": f"Top Notch {'shown' if show_n else 'hidden'}."}
        self.window.show_history_panel(False)
        self.window.show_settings_panel(False)
        return {"action": "chat", "verified": True, "final_reply": "Returned to chat."}

    def _handle_voice_control(self, action: str) -> dict:
        if action in {"enable", "disable"}:
            enabled = action == "enable"
            if not enabled:
                self._awaiting_live_talk = False
            self.cfg.voice.tts_enabled = enabled
            self.tts.set_enabled(enabled)
            if not enabled and self._readback_task is not None:
                self._readback_task.cancel()
                self._readback_task = None
                self.voice.set_blocked("synthesis", False)
            self.tray.set_voice_enabled(enabled)
            self.cfg_manager.save()
            msg = f"Voice readback {'enabled' if enabled else 'disabled'}."
            return {"action": action, "tts_enabled": enabled, "verified": True, "final_reply": msg}

        if action == "stop":
            self._awaiting_live_talk = False
            if self._readback_task is not None:
                self._readback_task.cancel()
                self._readback_task = None
            self.tts.stop()
            self.voice.set_blocked("synthesis", False)
            self.voice.set_blocked("playback", False)
            self._skip_next_readback = True
            return {"action": "stop", "verified": True, "final_reply": "Stopped speaking."}

        if action in {"faster", "slower", "normal"}:
            new_rate = {"faster": "+15%", "slower": "-15%", "normal": "+0%"}[action]
            self.cfg.voice.tts_rate = new_rate
            self.cfg_manager.save()
            return {"action": action, "tts_rate": new_rate, "verified": True, "final_reply": f"Voice speed set to {new_rate}."}

        if action == "repeat":
            last_reply = ""
            for msg in reversed(self.router.history):
                if msg.role == "assistant" and msg.text.strip():
                    last_reply = msg.text.strip()
                    break
            if not last_reply:
                return {"action": "repeat", "verified": True, "final_reply": "There is no previous reply to repeat."}
            self._skip_next_readback = True
            if self._readback_task is not None:
                self._readback_task.cancel()
            self.voice.set_blocked("synthesis", True)
            self._readback_task = asyncio.create_task(self.tts.speak(last_reply, force=True))
            return {"action": "repeat", "verified": True, "final_reply": f"Repeating: {last_reply[:160]}"}

        return {
            "action": "status",
            "tts_enabled": self.cfg.voice.tts_enabled,
            "tts_voice": self.cfg.voice.tts_voice,
            "tts_rate": getattr(self.cfg.voice, "tts_rate", "+0%"),
            "offline_tts_fallback": getattr(self.cfg.voice, "offline_tts_fallback", False),
            "wake_enabled": self.voice.wake_enabled,
            "verified": True,
            "final_reply": (
                f"Voice readback is {'ON' if self.cfg.voice.tts_enabled else 'OFF'} "
                f"(voice: {self.cfg.voice.tts_voice}, speed: {getattr(self.cfg.voice, 'tts_rate', '+0%')}, "
                f"offline fallback: {'ON' if getattr(self.cfg.voice, 'offline_tts_fallback', False) else 'OFF'})."
            ),
        }

    def _notify_user(self, title: str, message: str) -> None:
        self.window.show_toast(f"{title}: {message}")
        if self.cfg.voice.tts_enabled:
            self._speak_response(message)

    def _export_current_chat(self) -> dict:
        lines: list[str] = []
        for msg in self.router.history:
            if msg.role in {"user", "assistant"} and (msg.text or "").strip():
                speaker = "You" if msg.role == "user" else "Hero"
                lines.append(f"### {speaker}\n\n{msg.text.strip()}")
        if not lines:
            self.window.show_toast("Nothing to export in the active chat yet.")
            return {"action": "export_chat", "verified": True, "final_reply": "There are no messages to export yet."}
        import datetime

        docs = Path.home() / "Documents"
        docs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        out_path = docs / f"Hero Chat {stamp}.md"
        out_path.write_text("# Hero Chat Export\n\n" + "\n\n---\n\n".join(lines) + "\n", encoding="utf-8")
        self.window.show_toast(f"Exported chat to {out_path.name}.")
        return {"action": "export_chat", "path": str(out_path), "verified": True, "final_reply": f"Saved chat export to {out_path}."}

    def _schedule_idle_trim(self, delay_ms: int = 15000, unload_delay_ms: int = 45000) -> None:
        if hasattr(self, "_idle_trim_timer"):
            self._idle_trim_timer.start(max(500, int(delay_ms)))
        if hasattr(self, "_idle_unload_timer") and getattr(getattr(self.cfg, "features", None), "idle_memory_unload", True):
            self._idle_unload_timer.start(max(1500, int(unload_delay_ms)))

    def _trim_idle_memory(self) -> None:
        if (
            self.router.busy
            or self.voice.state in ("recording", "transcribing")
            or self._snip_overlay is not None
            or self._readback_task is not None
        ):
            return
        trim_current_process_memory()

    def _unload_idle_memory(self) -> None:
        if not getattr(getattr(self.cfg, "features", None), "idle_memory_unload", True):
            return
        if (
            self.router.busy
            or self.voice.state in ("recording", "transcribing")
            or self._snip_overlay is not None
            or self._readback_task is not None
        ):
            return
        if self.memory.unload_vectors():
            trim_current_process_memory()

    def _check_system_alerts(self) -> None:
        if not getattr(getattr(self.cfg, "features", None), "smart_alerts", True):
            return
        if not self.window.isVisible():
            return
        import time as _time
        import psutil

        now = _time.monotonic()
        try:
            batt = psutil.sensors_battery()
        except Exception:
            batt = None
        if batt is not None and not batt.power_plugged and batt.percent <= 15:
            if now - self._last_alerts.get("battery", 0.0) >= 600.0:
                self._last_alerts["battery"] = now
                self.window.show_toast(f"Battery low ({int(batt.percent)}%) — plug in your charger.")
        try:
            ram_pct = psutil.virtual_memory().percent
        except Exception:
            ram_pct = 0.0
        if ram_pct >= 92.0 and now - self._last_alerts.get("ram", 0.0) >= 600.0:
            self._last_alerts["ram"] = now
            self.window.show_toast(f"Memory high ({ram_pct:.0f}%) — type 'clean ram' to free memory.")

    def quit(self) -> None:
        log.info("Shutting down Hero…")
        self._awaiting_live_talk = False
        self._idle_trim_timer.stop()
        self._idle_unload_timer.stop()
        self._health_alert_timer.stop()
        self._timer_pill_timer.stop()
        try:
            self._notch_sessions_timer.stop()
            self.notch.close()
        except Exception:
            pass
        try:
            self._live_apps_timer.stop()
            self.apps_dot.close()
        except Exception:
            pass
        cancel_all_timers()
        cancel_all_delayed_actions()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        if self._snip_overlay is not None:
            self._snip_overlay.close()
            self._snip_overlay = None
        try:
            self.edge_orb.close()
        except Exception:
            pass
        try:
            request_skydive_stop()
            self.skydive_overlay.close()
        except Exception:
            pass
        try:
            from tools.handsfree_mode import stop_handsfree_mode_sync

            stop_handsfree_mode_sync()
            self.handsfree_grid.close()
        except Exception:
            pass
        self.voice.stop()
        if self._transcription_task is not None:
            self._transcription_task.cancel()
        if self._readback_task is not None:
            self._readback_task.cancel()
        self.tts.shutdown()
        self.tray.stop()
        self.file_index.stop()
        self.memory.close()
        self.cfg_manager.save()
        QApplication.quit()


def _setup_logging(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stderr),
            logging.FileHandler(data_dir / "hero.log", encoding="utf-8"),
        ],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("google").setLevel(logging.WARNING)
    logging.getLogger("google_genai").setLevel(logging.WARNING)


def main() -> None:
    parser = argparse.ArgumentParser(description="Hero Core desktop assistant")
    parser.add_argument("--show", action="store_true", help="Open the HUD immediately")
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setApplicationName("Hero")
    app.setQuitOnLastWindowClosed(False)

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    cfg_manager = ConfigManager()
    _setup_logging(cfg_manager.data_dir())

    controller = HeroApp(cfg_manager)
    controller.start(show_on_start=args.show)

    try:
        with loop:
            loop.run_forever()
    except KeyboardInterrupt:
        controller.quit()


if __name__ == "__main__":
    main()