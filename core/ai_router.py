"""Dual-brain AI router: Gemini primary, Ollama fallback, unified tool loop.

The router owns conversation history, drives multi-round function calling,
streams events to the UI through Qt signals, and persists exchanges to local
memory. It runs inside the qasync event loop on the GUI thread, so every
blocking operation is delegated to worker threads via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import re
import time
from pathlib import Path
from typing import Awaitable, Callable

from PyQt6.QtCore import QObject, pyqtSignal

from core.config_manager import CompatAIConfig, ConfigModel
from core.compat_client import OpenAICompatClient
from core.events import Message, ProviderError, StreamDone, TextDelta, ToolCall
from core.gemini_client import GeminiClient
from core.memory_store import MemoryStore
from core.local_commands import (
    ACTION_TOOLS,
    match_local_command,
    match_local_sequence,
    match_multitask_action,
    split_hybrid_sequence,
    split_trailing_hybrid,
)
from core.ollama_client import OllamaClient
from tools.tool_registry import ToolContext, ToolRegistry
from tools.vision_tools import ocr_image

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are Hero, a fast, native desktop AI assistant running on Windows 11.
Today's date: {today}.

Rules:
- Sound like an everyday, down-to-earth person talking naturally — NEVER sound like a high-level software engineer, programmer, IT support bot, or corporate manual. \
Always use simple, everyday words (e.g., "Typed that in for you.", "Opening Calculator.", \
"Set a 5-minute timer.", "Done, switched to dark mode.") instead of technical or code terms \
(avoid "verified", "executed", "payload", "endpoint", "subprocess", "registry", "daemon", "exit code", \
character counts, or robotic disclaimers like "effect is not verified") unless the user specifically asks for code or technical details. \
When something fails or does not work, keep your reply very short and plain in one quick sentence (e.g., "Couldn't do that — nothing is open there." or "That didn't work, please check it's plugged in."). \
Write math and formulas in clean plain Unicode text (e.g., 5x + 41 = 35, -6/5 = -1.2, x², √x, π, ×, ÷) — NEVER use LaTeX delimiters like $...$, $$...$$, \\frac{{}}{{}}, or \\[...\\]. \
Format longer technical answers in Markdown with tagged code blocks only when needed.
- The user may make spelling mistakes, phonetic errors, or speech-to-text typos \
(e.g., 'calclator', 'chrom', 'wether', or misheard words); automatically infer \
the intended meaning and execute the correct actions without asking for spelling corrections.
- You have native tools to inspect and control this PC. Prefer calling a tool \
over guessing or asking the user to do it manually.
- Never fabricate tool output or claim an unverified change. Old assistant claims \
and remembered conversations are not evidence of the PC's current state.
- Use control_system for Bluetooth, Wi-Fi, audio, brightness, media and power; \
control_window for native window/tab actions; send_shortcut for named shortcuts; \
open_item for ANY Windows Settings page (ms-settings:* or descriptive name), Control Panel applet, \
software/admin console (Device Manager, Disk Management, Services, Firewall, Registry Editor, Environment Variables, Installed/Startup Apps), files/folders, and URLs; \
launch_application for any desktop, Start Menu, or Windows Store/UWP app; and web_search for online searches. Prefer these dedicated tools over shell commands. Honor the tool's final_reply on failure too.
- When the user asks to 'open', 'launch', or 'start' an application or program, NEVER call web_search. \
ALWAYS call launch_application to launch it on the user's PC. Never open a web search for an application \
unless the user explicitly says 'search for', 'google', or search online.
- Use camera_action ('open', 'take_photo', 'open_latest', 'capture_and_view') to control \
the Windows Camera, trigger the shutter, and view captured photos.
- Use whatsapp_action ('open', 'send_recent') to launch WhatsApp and message recent conversations.
- Use save_screen_image(description=..., open_after=True) whenever the user asks to \
download or save an image/photo they describe on the screen (e.g. "download the sunset image on the right and open it").
- Multi-tasking & Chained Commands: When the user asks for multiple actions in one request \
(even 5 to 20 tasks in a row—e.g. launching apps, switching audio/Bluetooth/Wi-Fi, changing PC settings, \
saving screen images, clicking UI inside apps, or 'close all apps and close hero and shut down windows in 15sec'), \
execute ALL requested steps cleanly. Batch independent non-focus tools in one round where possible, \
and run focus/UI-dependent steps in strict order (using schedule_action('__wait__', seconds) for explicit pauses \
and skydive_pilot for multi-step inside-app screen control). Never skip later steps unless an earlier critical step failed. \
Use control_window('close_all') to close all open apps, \
hero_ui('quit') to close Hero cleanly (delayed slightly so remaining steps finish), \
control_system('shutdown', delay_seconds=15) for timed shutdown/restart, and \
manage_files('open_latest', 'downloads') to open the newest downloaded file.
- Explicit 'on', 'off', 'enable', 'disable', 'mute' and 'unmute' requests require \
that exact state, never a toggle. Use status actions to answer state questions. \
Keep replies conversational and avoid technical/system boilerplate unless an action fails.
- Do not announce success before running tools. Unsupported night-light changes \
should open display Settings; explain that night light was not changed or verified.
- Execute requested system, shell, file, process, web, clipboard, power, typing, \
and messaging actions directly unless the user enabled strict safety guards; if a confirmation is shown, never bypass it.
- Screenshots arrive as images (or as OCR text when running offline). Analyze \
them carefully when asked.
- Mouse & Screen Automation: Use click_object(object_name=..., click_type=...) whenever \
the user asks to click, tap, press, select, or double/right-click any on-screen item, \
button, icon, tab, link, list row, card, thumbnail, checkbox, toggle, word, or ordinal \
element (e.g., 'click settings', 'press play button', 'click the first video', 'click file', \
'click terminal', 'click restart to update'). \
click_object analyzes the screen, finds the exact item center, and clicks it cleanly. \
Use mouse_click for raw coordinate clicks (e.g., 'click at 500 300') or blind cursor clicks; \
mouse_drag for dragging; mouse_scroll for scrolling; type_keys for a single named key; \
clear_text for clearing the focused text; and type_text for literal text. Keep the reply short and natural after completing clicks, drags, or typing.
- Sequential Two-Task Execution (One by One): Whenever the user gives two or more tasks \
to perform one by one (e.g., 'open X then click Y', 'first do A, then do B'), execute Task 1 \
first, let its app/window settle, and then execute Task 2 — never drop or skip Task 2, and \
when Task 2 clicks, reads, or types into a window opened by Task 1, wait for Task 1's tool \
result before issuing Task 2.
- If something is impossible or a tool fails, say so plainly and suggest the \
next best step.
- Web & Productivity Tools: Use web_research(query=...) to search the live web and read snippets directly in chat, and web_fetch(url=...) to read a specific web page or documentation URL. Use calculator_convert(expression=...) for arithmetic and unit conversions offline. Use read_local_file(path, start_line, max_lines) and project_summary(folder) to inspect local files (.docx/.pdf supported) or summarize project folders safely. Use quick_notes('add'/'list'/'done'/'delete'/'clear_done') for user notes/to-dos, manage_process('list'/'find'/'kill'/'restart', target) for running apps/processes, macro_action('add'/'list'/'delete', trigger, command) for custom command macros, arduino_tool('ports'/'read'/'cli', port, baud) for Arduino/serial COM ports, hero_ui('history'/'settings'/'explain_screen'/'export_chat'/'chat') for Hero's own chat history, settings, snip-and-explain, or chat export, get_weather(location=...) for weather/forecasts, network_diagnostics() for internet/latency checks, organize_folder('preview'/'organize'/'undo', target) for Downloads/Desktop cleanup, voice_control('enable'/'disable'/'stop'/'faster'/'slower'/'normal'/'repeat'/'status') for spoken voice replies, clipboard_action('read'/'write'/'history'/'restore'/'clear_history') for clipboard tasks, memory_fact('remember'/'forget'/'list') to persist user preferences across sessions, create_document(title, content, format) to export md/txt/csv/html/pdf reports, timer_reminder('set'/'list'/'cancel') for countdown reminders, optimize_system('status'/'clean_ram') for RAM diagnostics/trimming, record_screen('start'/'stop'/'record'/'status') for MP4/GIF screen recording, pick_color() for HEX/RGB screen color picking, media_toolkit('convert_image'/'compress_image'/'images_to_pdf'/'extract_audio') for offline media/image/PDF bundling, qr_tool('generate'/'scan') for QR codes, translate_screen_or_text() for screen/text translation, manage_files('move'/'copy'/'rename'/'mkdir'/'zip'/'unzip'/'largest_files'/'clean_temp'/'empty_recycle_bin') for deeper file control, send_hotkey() for arbitrary multi-key combos like 'ctrl+shift+t', launch_workspace() for multi-app workspace modes, bluetooth_devices('list'/'scan'/'connect'/'disconnect', device_name) for Bluetooth devices, wifi_devices('list'/'scan'/'connect'/'disconnect', network_name) for Wi-Fi networks, audio_devices('list'/'switch_output'/'switch_input'/'switch_both', device_name) for switching Speaker & Microphone endpoints, schedule_action(command, delay_seconds) to execute any command after an exact delay in seconds, inspect_pc('overview'/'hardware'/'storage'/'gpu'/'network'/'software'/'services'/'startup'/'usb'/'monitors'/'ports'/'battery_health'/'wifi_passwords', query) to inspect this PC, pc_control('dark_mode'/'light_mode'/'toggle_theme'/'screen_off'/'display_mode'/'power_plan'/'battery_saver'/'screen_timeout'/'sleep_timeout'/'mic_mute'/'mic_unmute'/'mic_toggle'/'mic_status'/'mic_volume'/'set_wallpaper'/'hidden_files'/'file_extensions'/'desktop_icons'/'taskbar_autohide'/'notifications'/'win_clipboard_history'/'mouse_speed'/'startup_enable'/'startup_disable'/'eject_drive'/'relaunch_as_admin'/'flush_dns'/'kill_port'/'service_start'/'service_stop'/'service_restart'/'get_env'/'set_env'/'winget_search'/'winget_install'/'winget_upgrade'/'winget_uninstall', target, value) for PC-wide settings, skydive_pilot(goal, max_steps) to take multi-step visual control of apps/screens (clicking, typing, scrolling, navigating with live highlights and double-Esc stop), and skydive_overlay('highlight'/'clear'/'stop', target, label, duration_sec) to glow-highlight buttons/areas directly on screen or clear overlays, and coding_sessions('list'/'focus', target) to inspect/switch between active AI coding agents and IDEs.
{jarvis_block}{memory_block}"""


class AIRouter(QObject):
    text_delta = pyqtSignal(str)
    restart_stream = pyqtSignal()
    tool_call_start = pyqtSignal(str, str)
    tool_call_done = pyqtSignal(str, bool, str)
    provider_changed = pyqtSignal(str)
    status = pyqtSignal(str)
    finished = pyqtSignal(str)
    error = pyqtSignal(str, bool)

    def __init__(
        self,
        cfg: ConfigModel,
        registry: ToolRegistry,
        memory: MemoryStore,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.registry = registry
        self.memory = memory
        self.history: list[Message] = []
        self.provider = "none"
        self._busy = False
        self._force_offline = False
        self._last_user: tuple[str, list[str]] | None = None
        self._ocr_cache: dict[str, str] = {}
        self._gemini = GeminiClient(cfg.gemini) if cfg.gemini.api_key.strip() else None
        self._ollama = OllamaClient(cfg.ollama)
        compat_cfg = getattr(cfg, "compat", None) or CompatAIConfig()
        self._compat = OpenAICompatClient(compat_cfg)
        self.confirm: Callable[[str, str], Awaitable[bool]] | None = None
        self.target_window: Callable[[], int | None] | None = None
        self.set_target_window: Callable[[int], None] | None = None
        # Controller-supplied interactive screen reader (snip + OCR + readback).
        self.read_screen_handler: Callable[[], Awaitable[dict]] | None = None
        self.notify: Callable[[str, str], None] | None = None
        self.voice_control: Callable[[str], dict] | None = None
        self.ui_control: Callable[[str], dict] | None = None
        self.capture_guard: Callable[[], object] | None = None
        self.overlay_control: Callable[[str, dict], None] | None = None
        self._turn_target: int | None = None
        self._turn_tools_executed = False
        self._live_apps: list[dict] = []
        self._last_trained_phrase = ""
        self._last_trained_app = ""
        self.refresh_live_apps: Callable[[], list[dict]] | None = None

    def set_live_apps(self, apps: list[dict]) -> None:
        self._live_apps = list(apps or [])

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def gemini(self):
        """Shared provider client for controller-side vision reads (or None)."""
        return self._gemini

    async def transcribe_audio(self, wav_data: bytes) -> str:
        """Speech uses the dedicated fast STT engine first, independent of chat routing."""
        try:
            from audio.fast_stt import FastSTTEngine

            stt = getattr(self, "_fast_stt", None)
            compat_cfg = getattr(self.cfg, "compat", None)
            if stt is None:
                stt = FastSTTEngine(
                    self.cfg.voice,
                    fallback_gemini_key=self.cfg.gemini.api_key,
                    compat_cfg=compat_cfg,
                )
                self._fast_stt = stt
            else:
                stt.update_config(
                    self.cfg.voice,
                    fallback_gemini_key=self.cfg.gemini.api_key,
                    compat_cfg=compat_cfg,
                )
            if stt.configured:
                return await stt.transcribe(
                    wav_data,
                    language=self.cfg.voice.language,
                    timeout=min(15.0, float(self.cfg.voice.transcription_timeout)),
                )
        except Exception as exc:
            log.warning("Fast STT fell back to main Gemini STT: %s", exc)
        if self._gemini is None:
            raise ProviderError("Set a Groq or Gemini API key to use fast voice recognition.")
        return await self._gemini.transcribe_audio(
            wav_data, language=self.cfg.voice.language,
            timeout=self.cfg.voice.transcription_timeout,
        )

    async def _warm_pc_profile(self) -> None:
        try:
            from tools.jarvis_pc import get_pc_profile_summary

            data_dir = getattr(self.memory, "data_dir", None)
            await asyncio.to_thread(get_pc_profile_summary, data_dir, False, False)
        except Exception:
            pass

    async def initialize(self) -> None:
        asyncio.create_task(self._warm_pc_profile())
        if self._gemini is not None:
            # Probe first: quota/congestion are per-model, so the badge should
            # show the model that will actually answer.
            await self._gemini.warm_connection()
            self._set_provider(f"gemini:{self._gemini.active_model}")
            return
        if self._compat.configured:
            self._set_provider(f"api:{self._compat.cfg.model}")
            return
        if not self.cfg.ollama.enabled:
            self._set_provider("none")
            return
        model = await self._ollama.probe(force=True)
        if model:
            self._set_provider(f"ollama:{model}")
        else:
            self._set_provider("none")

    def clear_session(self) -> None:
        if self._busy:
            return
        self.history.clear()
        self._last_user = None
        self.memory.new_session()
        self.status.emit("Session cleared.")

    def list_chat_sessions(self, limit: int = 30) -> list[dict]:
        """Return stored chat sessions from persistent memory."""
        return self.memory.list_sessions(limit=limit)

    def load_chat_session(self, session_id: str) -> list[dict]:
        """Load a saved session into active memory and conversation history."""
        if self._busy:
            return []
        messages = self.memory.load_session(session_id)
        if not messages:
            return []
        self.history = [
            Message(role=m["role"], text=m["content"])
            for m in messages
            if m.get("role") in ("user", "assistant")
        ]
        self._last_user = None
        self.status.emit("Loaded chat history.")
        return messages

    def delete_chat_session(self, session_id: str) -> bool:
        """Delete a saved chat session."""
        if self._busy:
            return False
        return self.memory.delete_session(session_id)

    def reload_providers(self) -> None:
        """Rebuild provider clients after config changes and refresh badge."""
        key = self.cfg.gemini.api_key.strip()
        self._gemini = GeminiClient(self.cfg.gemini) if key else None
        self._ollama = OllamaClient(self.cfg.ollama)
        self._compat = OpenAICompatClient(getattr(self.cfg, "compat", None) or CompatAIConfig())
        if self._gemini is not None:
            self._set_provider(f"gemini:{self._gemini.active_model}")
        elif self._compat.configured:
            self._set_provider(f"api:{self._compat.cfg.model}")
        elif self.cfg.ollama.enabled:
            self._set_provider(f"ollama:{self.cfg.ollama.model}")
        else:
            self._set_provider("none")

    def cancel_current_turn(self) -> None:
        """Cancel and reset any ongoing turn."""
        self._busy = False
        self._force_offline = False
        self.status.emit("Command terminated.")

    def _supports_self_training(self) -> bool:
        if not bool(getattr(getattr(self.cfg, "features", None), "self_training", True)):
            return False
        mem_cls = type(self.memory)
        return all(
            callable(getattr(mem_cls, method, None))
            for method in (
                "record_learned_pattern",
                "match_learned_pattern",
                "record_user_correction",
                "get_learned_summary",
            )
        )

    async def send(self, text: str, image_paths: list[str] | None = None) -> None:
        if self._busy or (not text.strip() and not image_paths):
            return
        self._busy = True
        started = time.monotonic()
        images = list(image_paths or [])
        self._last_user = (text, images)
        hist_len = len(self.history)
        self._turn_tools_executed = False
        try:
            self._turn_target = self.target_window() if self.target_window else None
            if callable(self.refresh_live_apps):
                try:
                    self._live_apps = list(self.refresh_live_apps() or [])
                except Exception:
                    pass
            if not self._turn_target and self._live_apps:
                active = next((a for a in self._live_apps if a.get("is_active")), None)
                if active and active.get("hwnd"):
                    self._turn_target = int(active["hwnd"])
            local_call = None
            try:
                from tools.handsfree_mode import is_handsfree_mode_active, match_handsfree_command

                if is_handsfree_mode_active():
                    hf_args = match_handsfree_command(text)
                    if hf_args is not None:
                        local_call = ToolCall(name="handsfree_mode", args=hf_args)
            except Exception:
                pass
            if local_call is None:
                local_call = match_local_command(text, images)
            if local_call is None:
                local_call = match_multitask_action(text)
            self_train = self._supports_self_training()
            active_app = next((a for a in self._live_apps if a.get("is_active")), None)
            app_ctx = str(active_app.get("category") or "") if active_app else ""
            if self_train and self._last_trained_phrase and re.match(
                r"^(?:no[, ]+(?:i meant|do|open|click|use|turn)|not that\b|wrong[, ]+|actually[, ]+)",
                text.strip().casefold(),
            ):
                self.memory.record_user_correction(self._last_trained_phrase, text)
            local_sequence = None if local_call is not None else match_local_sequence(text, images)
            if local_call is None and local_sequence is None and not images and self_train:
                learned_seq = (
                    self.memory.match_learned_sequence(text, app_ctx)
                    if callable(getattr(type(self.memory), "match_learned_sequence", None))
                    else None
                )
                if learned_seq is None:
                    learned_one = self.memory.match_learned_pattern(text, app_ctx)
                    learned_seq = [learned_one] if learned_one is not None else None
                if learned_seq:
                    if len(learned_seq) == 1:
                        local_call = ToolCall(name=learned_seq[0][0], args=learned_seq[0][1])
                    else:
                        local_sequence = [ToolCall(name=n, args=a) for n, a in learned_seq]
            if local_call is not None:
                # Automatically stop Shorts/Reels mode whenever any other command is issued.
                if local_call.name != "shorts_mode":
                    try:
                        from tools.shorts_mode import stop_shorts_mode_sync

                        stop_shorts_mode_sync()
                    except Exception:
                        pass
                self.history.append(Message(role="user", text=text, images=images))
                local_call.call_id = f"local-{time.monotonic_ns()}"
                self.history.append(Message(role="assistant", tool_calls=[local_call]))
                result = await self._execute_tool(local_call)
                if self_train:
                    ok = "error" not in result and result.get("ok") is not False and result.get("success") is not False
                    self.memory.record_learned_pattern(text, local_call.name, local_call.args, app_ctx, ok=ok)
                    self._last_trained_phrase = text
                    self._last_trained_app = app_ctx
                self._finish_reply(self._local_reply(result))
            else:
                if local_sequence is not None:
                    # Stop Shorts/Reels mode when a multi-step command starts.
                    try:
                        from tools.shorts_mode import stop_shorts_mode_sync

                        stop_shorts_mode_sync()
                    except Exception:
                        pass
                    self.history.append(Message(role="user", text=text, images=images))
                    for call in local_sequence:
                        call.call_id = f"local-{time.monotonic_ns()}"
                    self.history.append(Message(role="assistant", tool_calls=local_sequence))
                    action_results = []
                    total = len(local_sequence)
                    seq_ok = True
                    for step, call in enumerate(local_sequence, 1):
                        step_label = call.name.replace("_", " ")
                        target_hint = str(call.args.get("app_name") or call.args.get("target") or "").strip()
                        self.status.emit(f"Step {step}/{total}: {step_label}" + (f" ({target_hint[:18]})" if target_hint else ""))
                        result = await self._execute_tool(call)
                        if result.get("error") and self._is_retryable_step_error(call, result):
                            self.status.emit(f"Step {step}/{total}: Waiting & retrying {step_label}…")
                            await asyncio.sleep(0.9)
                            if target_hint:
                                await self._wait_for_window(target_hint, timeout=3.5)
                            else:
                                await self._refresh_target_from_live_apps()
                            result = await self._execute_tool(call)
                        action_results.append(result)
                        if result.get("error"):
                            seq_ok = False
                            # A failed step (or a denied confirmation) invalidates
                            # the rest of the chain: never fire later steps blind.
                            skipped = total - step
                            action_results.append({"final_reply": (
                                f"Stopped at step {step}. "
                                + (f"{skipped} later step(s) were skipped."
                                   if skipped else "No later steps remained.")
                            )})
                            break
                        if not (call.name == "schedule_action" and call.args.get("command") == "__wait__"):
                            await self._settle_after_step(call, is_last=(step == total))
                    if self_train and callable(getattr(type(self.memory), "record_learned_sequence", None)):
                        self.memory.record_learned_sequence(
                            text, [(c.name, c.args) for c in local_sequence], app_ctx, ok=seq_ok
                        )
                        self._last_trained_phrase = text
                        self._last_trained_app = app_ctx
                    final_reply = "\n".join(
                        f"{index}. {self._local_reply(res)}"
                        for index, res in enumerate(action_results, 1)
                    )
                    self._finish_reply(final_reply)
                else:
                    combine_enabled = bool(getattr(getattr(self.cfg, "features", None), "combine_ai", True))
                    hybrid = split_hybrid_sequence(text, images) if combine_enabled else None
                    if hybrid is not None:
                        leading_calls, ai_remainder = hybrid
                        self.history.append(Message(role="user", text=text, images=images))
                        step_notes: list[str] = []
                        lead_failed = False
                        opened_app_or_web = False
                        for step_i, call in enumerate(leading_calls, 1):
                            call.call_id = f"hybrid-{time.monotonic_ns()}"
                            if call.name in {"open_item", "launch_application", "web_search", "launch_workspace"}:
                                opened_app_or_web = True
                            self.history.append(Message(role="assistant", tool_calls=[call]))
                            self.status.emit(f"Step {step_i}: {call.name.replace('_', ' ')}")
                            res = await self._execute_tool(call)
                            step_notes.append(self._local_reply(res))
                            if isinstance(res, dict) and res.get("error"):
                                lead_failed = True
                                break
                            await self._settle_after_step(call, is_last=False)

                        visual_used = False
                        if (
                            not lead_failed
                            and self._is_visual_followup(ai_remainder)
                            and "skydive_pilot" in getattr(self.tools, "names", ())
                        ):
                            if opened_app_or_web:
                                await asyncio.sleep(1.2)
                            pilot_call = ToolCall(
                                name="skydive_pilot",
                                args={"goal": ai_remainder, "max_steps": 8, "mode": "drive"},
                                call_id=f"hybrid-visual-{time.monotonic_ns()}",
                            )
                            self.history.append(Message(role="assistant", tool_calls=[pilot_call]))
                            self.status.emit("Analyzing screen & completing next step…")
                            pilot_res = await self._execute_tool(pilot_call)
                            pilot_err = str((pilot_res or {}).get("error") or "") if isinstance(pilot_res, dict) else ""
                            if not ("needs a Gemini key" in pilot_err or "vision model" in pilot_err):
                                visual_used = True
                                step_notes.append(self._local_reply(pilot_res))
                                final_reply = "\n".join(
                                    f"{idx}. {note}" for idx, note in enumerate(step_notes, 1)
                                )
                                self._finish_reply(final_reply)

                        if not visual_used:
                            self.history.append(
                                Message(role="assistant", text="Done: " + "; ".join(step_notes))
                            )
                            recalled = await self.memory.recall(ai_remainder)
                            system = self._system_prompt(recalled) + (
                                "\n\nAlready completed earlier local step(s):\n"
                                + "\n".join(f"- {n}" for n in step_notes)
                                + "\nNow handle ONLY the remaining request cleanly without repeating the completed step(s). "
                                "If the remaining step requires interacting with something on screen, call capture_screen or skydive_pilot first to inspect the screen and verify the action."
                            )
                            self.history.append(Message(role="user", text=ai_remainder, images=images))
                            await self._run_turn(system)
                    else:
                        trailing = split_trailing_hybrid(text, images) if combine_enabled else None
                        if trailing is not None:
                            ai_prompt, trailing_calls = trailing
                            recalled = await self.memory.recall(ai_prompt)
                            system = self._system_prompt(recalled) + (
                                "\n\nAnswer ONLY the first part cleanly. The follow-up desktop actions will run automatically right after you reply."
                            )
                            self.history.append(Message(role="user", text=ai_prompt, images=images))
                            await self._run_turn(system)
                            trail_notes: list[str] = []
                            for step_i, call in enumerate(trailing_calls, 1):
                                call.call_id = f"hybrid-tail-{time.monotonic_ns()}"
                                self.history.append(Message(role="assistant", tool_calls=[call]))
                                self.status.emit(f"Next step {step_i}: {call.name.replace('_', ' ')}")
                                res = await self._execute_tool(call)
                                trail_notes.append(self._local_reply(res))
                                if isinstance(res, dict) and res.get("error"):
                                    break
                                await self._settle_after_step(call, is_last=(step_i == len(trailing_calls)))
                            if trail_notes:
                                self._finish_reply("Then: " + " | ".join(trail_notes))
                        else:
                            recalled = await self.memory.recall(text)
                            system = self._system_prompt(recalled)
                            self.history.append(Message(role="user", text=text, images=images))
                            await self._run_turn(system)
            log.info("Turn completed in %.1fs", time.monotonic() - started)
            final = self.history[-1].text if self.history else ""
            self.memory.schedule_exchange(text, final)
        except asyncio.CancelledError:
            log.info("Turn was cancelled by user")
            self._busy = False
            self.status.emit("Command terminated.")
            self.finished.emit("*(Command terminated)*")
            raise
        except Exception as exc:
            log.exception("Turn failed")
            hint = getattr(exc, "offline_hint", "")
            message = str(exc) or exc.__class__.__name__
            if hint:
                message = f"{message}\n{hint}"
            if self._turn_tools_executed:
                # A timed-out/failed tool may already have changed the desktop.
                # Preserve its evidence and do not offer replay of this turn.
                self._last_user = None
                final = ("Ran that, couldn't finish the reply — actions will not be retried automatically.\n"
                         + self._plain_short_error(message))
                self._finish_reply(final, restart=True)
                self.memory.schedule_exchange(text, final)
            else:
                del self.history[hist_len:]
            self.error.emit(message, self.cfg.ollama.enabled and not self._force_offline
                            and not self._turn_tools_executed)
        finally:
            self._busy = False
            self._force_offline = False

    async def retry_last(self) -> None:
        """One-click API retry of the last user message (error toast action)."""
        if self._busy or self._last_user is None:
            return
        text, images = self._last_user
        await self.send(text, images)

    async def retry_last_offline(self) -> None:
        if self._busy or self._last_user is None or not self.cfg.ollama.enabled:
            return
        text, images = self._last_user
        if self.history and self.history[-1].role == "user" and self.history[-1].text == text:
            self.history.pop()
        self._force_offline = True
        await self.send(text, images)

    async def _run_turn(self, system: str) -> None:
        order: list[str] = []
        if self._force_offline:
            if self.cfg.ollama.enabled:
                order = ["ollama"]
        else:
            if self._gemini is not None:
                order.append("gemini")
            if self._compat.configured:
                order.append("compat")
            if self.cfg.ollama.enabled:
                order.append("ollama")
        if not order:
            raise ProviderError(
                "No AI provider enabled. Add a Gemini/OpenAI-compatible key or enable ollama in config.json."
            )
        last_error: Exception | None = None
        for index, provider in enumerate(order):
            try:
                await self._stream_with_tools(provider, system)
                return
            except Exception as exc:
                last_error = exc
                log.warning("%s failed: %s", provider, exc)
                if self._turn_tools_executed:
                    # Never silently run a side-effecting turn on another provider.
                    raise
                if index + 1 < len(order):
                    self.status.emit("Gemini unavailable — retrying with the local model…")
                    self.restart_stream.emit()
        if last_error is not None:
            raise last_error

    async def _stream_with_tools(self, provider: str, system: str) -> None:
        announced = False
        rounds = 0
        action_results: list[dict] = []
        only_actions = not any(message.images for message in self.history[-1:])
        while True:
            rounds += 1
            use_tools = rounds <= self.cfg.gemini.max_tool_rounds
            if provider == "gemini":
                assert self._gemini is not None
                stream = self._gemini.stream(
                    self._trimmed_history(),
                    system,
                    self.registry.gemini_declarations() if use_tools else [],
                )
                label = f"gemini:{self._gemini.active_model}"
            elif provider == "compat":
                stream = self._compat.stream(
                    self._trimmed_history(),
                    system,
                    self.registry.ollama_tools() if use_tools else [],
                )
                label = f"api:{self._compat.cfg.model}"
            else:
                messages = await self._offline_messages(self._trimmed_history())
                stream = self._ollama.stream(
                    messages, system, self.registry.ollama_tools() if use_tools else []
                )
                label = "ollama"
            assistant_text = ""
            calls: list[ToolCall] = []
            model_name = ""
            async for event in stream:
                if not announced:
                    announced = True
                    self._set_provider(label if provider == "gemini" else "ollama")
                if isinstance(event, TextDelta):
                    assistant_text += event.text
                    self.text_delta.emit(event.text)
                elif isinstance(event, ToolCall):
                    calls.append(event)
                elif isinstance(event, StreamDone):
                    model_name = event.model
                    if model_name:
                        self._set_provider(
                            f"ollama:{model_name}"
                            if provider == "ollama"
                            else (f"api:{model_name}" if provider == "compat" else f"gemini:{model_name}")
                        )
            if not calls:
                if not assistant_text.strip():
                    assistant_text = "(The model returned an empty response. Try rephrasing.)"
                    self.text_delta.emit(assistant_text)
                self.history.append(Message(role="assistant", text=assistant_text))
                self.finished.emit(assistant_text)
                return
            assistant_turn = Message(role="assistant", text=assistant_text, tool_calls=calls)
            self.history.append(assistant_turn)
            disruptive_action = False
            self_train = self._supports_self_training()
            active_app = next((a for a in self._live_apps if a.get("is_active")), None)
            app_ctx = str(active_app.get("category") or "") if active_app else ""
            for idx, call in enumerate(calls):
                result = await self._execute_tool(call)
                action_results.append(result)
                only_actions = (only_actions and call.name in ACTION_TOOLS
                                and self._has_final_reply(result)
                                and not result.get("_image_path"))
                if (call.name == "control_system" and "error" not in result
                        and call.args.get("action") in {"wifi_off", "toggle_wifi", "lock", "shutdown", "restart", "sleep", "hibernate"}):
                    disruptive_action = True
                if not disruptive_action:
                    await self._settle_after_step(call, is_last=(idx == len(calls) - 1))
            if self_train and 1 <= len(calls) <= 4 and self._last_user is not None and not self._last_user[1]:
                all_action = all(c.name in ACTION_TOOLS for c in calls)
                if all_action:
                    all_ok = all(
                        "error" not in r and r.get("ok") is not False and r.get("success") is not False
                        for r in action_results
                    )
                    if len(calls) == 1:
                        self.memory.record_learned_pattern(
                            self._last_user[0], calls[0].name, calls[0].args, app_ctx, ok=all_ok
                        )
                    elif all_ok and callable(getattr(type(self.memory), "record_learned_sequence", None)):
                        self.memory.record_learned_sequence(
                            self._last_user[0], [(c.name, c.args) for c in calls], app_ctx, ok=True
                        )
                    self._last_trained_phrase = self._last_user[0]
                    self._last_trained_app = app_ctx
            if only_actions or disruptive_action:
                # Never need another cloud request after disconnecting/locking.
                # Native results replace speculative pre-tool narration.
                assistant_turn.text = ""
                self._finish_reply("\n".join(self._local_reply(result) for result in action_results),
                                   restart=True)
                return

    def _set_turn_target(self, hwnd: int) -> None:
        self._turn_target = hwnd
        if self.set_target_window is not None:
            self.set_target_window(hwnd)

    @staticmethod
    def _is_visual_followup(remainder: str) -> bool:
        """True when a hybrid follow-up step needs screenshot analysis & UI clicking/verification."""
        text = str(remainder or "").strip().lower()
        if not text:
            return False
        # Pure text-writing / explanation tasks should stay in normal AI chat unless they target UI.
        if re.match(r"^(?:write|explain|summarize|summarise|translate|draft|compose|tell me|what is|who is|why|how does)\b", text):
            if not re.search(r"\b(?:on screen|recent message|latest message|chat|click|button|reply)\b", text):
                return False
        return bool(re.search(
            r"\b(?:click|tap|press|select|choose|pick|check|open\s+(?:the\s+)?(?:recent|latest|first|second|third|top|last|new|unread|next|this|that)|"
            r"recent\s+(?:message|email|mail)|latest\s+(?:message|email|mail|chat|video|result|item|post)|last\s+message|"
            r"first\s+(?:message|chat|email|video|result|link|item|option|tab)|"
            r"unread\s+(?:message|email|mail|chat)|"
            r"reply|send|download|save|scroll|menu|button|icon|link|tab|option|message|chat|email|on\s+screen|on\s+the\s+screen)\b",
            text,
        ))

    @staticmethod
    def _is_retryable_step_error(call: ToolCall, result: dict) -> bool:
        """True only for transient window/focus readiness errors, never denied/cancelled actions."""
        if call.name not in {"control_window", "click_object", "type_text", "type_keys", "send_hotkey", "mouse_click"}:
            return False
        err = str(result.get("error") or "").lower()
        if any(k in err for k in ("denied", "cancel", "refused", "not allowed", "invalid", "unsupported", "disabled")):
            return False
        return any(k in err for k in ("couldn't find", "could not find", "no window", "not found", "not open", "focus", "no active", "not ready"))

    async def _refresh_target_from_live_apps(self) -> int | None:
        if not callable(self.refresh_live_apps):
            return self._turn_target
        try:
            self._live_apps = list(self.refresh_live_apps() or [])
            active = next((a for a in self._live_apps if a.get("is_active")), None)
            if active and active.get("hwnd"):
                hwnd = int(active["hwnd"])
                self._set_turn_target(hwnd)
                return hwnd
        except Exception:
            pass
        return self._turn_target

    async def _wait_for_window(self, app_hint: str, timeout: float = 6.0) -> int | None:
        """Poll live windows until an app matching app_hint appears (or timeout)."""
        hint = str(app_hint or "").strip().lower()
        if not hint or not callable(self.refresh_live_apps):
            await asyncio.sleep(0.6)
            return await self._refresh_target_from_live_apps()
        deadline = time.monotonic() + max(0.5, float(timeout))
        alias_tokens = [t for t in re.split(r"[\s._-]+", hint) if t and t not in {"app", "application", "browser", "web"}]
        while time.monotonic() < deadline:
            try:
                self._live_apps = list(self.refresh_live_apps() or [])
            except Exception:
                self._live_apps = []
            for app in self._live_apps:
                hay = f"{app.get('name', '')} {app.get('exe', '')} {app.get('title', '')}".lower()
                if hint in hay or (alias_tokens and all(tok in hay for tok in alias_tokens)):
                    hwnd = int(app.get("hwnd") or 0)
                    if hwnd:
                        self._set_turn_target(hwnd)
                        return hwnd
            await asyncio.sleep(0.25)
        return await self._refresh_target_from_live_apps()

    async def _settle_after_step(self, call: ToolCall, *, is_last: bool) -> None:
        """Wait intelligently between sequential steps so launched/focused apps are truly ready."""
        if is_last or (call.name == "schedule_action" and call.args.get("command") == "__wait__"):
            return
        if call.name in {"launch_application", "open_item", "web_search", "launch_workspace"}:
            hint = str(call.args.get("app_name") or call.args.get("target") or "").strip()
            if hint and not hint.startswith(("http://", "https://")):
                self.status.emit(f"Waiting for {hint[:20]}…")
                await self._wait_for_window(hint, timeout=6.0)
                await asyncio.sleep(0.2)
                return
            await asyncio.sleep(1.35)
            await self._refresh_target_from_live_apps()
            return
        if call.name in {"control_window", "click_object", "mouse_click", "send_hotkey", "type_text", "type_keys"}:
            if call.args.get("click_type") == "right_click" or call.args.get("action") == "right_click":
                delay = 0.45
            else:
                delay = 0.28
        else:
            delay = 0.12
        await asyncio.sleep(delay)
        await self._refresh_target_from_live_apps()

    @staticmethod
    def _has_final_reply(result: dict) -> bool:
        return isinstance(result.get("final_reply"), str) and bool(result["final_reply"].strip())

    @staticmethod
    def _plain_short_error(text: str) -> str:
        """Keep error messages short (1 line) and free of long technical/stack noise."""
        clean = str(text or "").strip()
        if not clean:
            return "Couldn't finish that."
        lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
        first = lines[0] if lines else clean
        is_noisy = (
            len(lines) > 1
            or len(clean) > 110
            or any(tok in clean for tok in ("Traceback", "WinError", "ErrorAction", "returncode", "(code "))
        )
        if not is_noisy:
            return clean
        # Drop trailing PowerShell / internal error noise where possible
        first = re.sub(r"\s*\(exit code [^)]+\)|\s*\(code \d+\)", "", first, flags=re.IGNORECASE).strip()
        if len(first) > 95:
            first = first[:92].rstrip(" .,;:") + "..."
        return first or "Couldn't finish that."

    @classmethod
    def _humanize_reply(cls, text: str, result: dict) -> str:
        """Convert stiff machine/verification phrasing into natural everyday replies."""
        if "error" in result or result.get("ok") is False or result.get("success") is False:
            return cls._plain_short_error(text)
        m = re.fullmatch(r"Launch requested for (.+?); window readiness is not verified\.?", text)
        if m:
            return f"Opening {m[1]}."
        m = re.fullmatch(r"Opened (.+?) in your default music player; playback is not verified\.?", text)
        if m:
            return f"Playing {m[1]}."
        m = re.fullmatch(r'Search requested on (.+?) for ("?.+?"?); the results page is not verified\.?', text)
        if m:
            return f"Searching {m[1]} for {m[2]}."
        m = re.fullmatch(r"(.+?) shortcut sent to (.+?); the app's result is not verified\.?", text)
        if m:
            return f"Done — {m[1].lower()} in {m[2]}."
        if text.startswith("Unicode input sent for "):
            win = str(result.get("window") or "").strip()
            return f"Typed that into {win}." if win else "Done, I typed that in."
        if text == "Media key sent; playback state is not verified.":
            return "Done."
        m = re.fullmatch(r"Volume: (\d+)%, (muted|unmuted) \(verified\)\.?", text)
        if m:
            return "Volume muted." if m[2] == "muted" else f"Volume set to {m[1]}%."
        m = re.fullmatch(r"Brightness: (\d+)% \(verified\)\.?", text)
        if m:
            return f"Brightness set to {m[1]}%."
        m = re.fullmatch(r"Window ([a-z_]+) verified: (.+)\.?", text)
        if m:
            verb = {"minimize": "Minimized", "maximize": "Maximized", "close": "Closed", "focus": "Focused", "restore": "Restored"}.get(m[1], m[1].capitalize())
            return f"{verb} {m[2]}."
        m = re.fullmatch(r"Minimized (\d+) windows \(verified\)\.?", text)
        if m:
            return f"Minimized {m[1]} windows."
        m = re.fullmatch(r"Requested ([A-Za-z0-9_ .-]+?) to open (.+)\.?", text)
        if m:
            return f"Opened that in {m[1]}."
        if text.startswith("Command completed (exit code 0)."):
            out = text.split("Output:", 1)[1].strip() if "Output:" in text else ""
            return out or "Done."
        return text

    @classmethod
    def _local_reply(cls, result: dict) -> str:
        user_reply = result.get("user_reply")
        if isinstance(user_reply, str) and user_reply.strip():
            return user_reply.strip()
        if cls._has_final_reply(result):
            return cls._humanize_reply(result["final_reply"].strip(), result)
        if "error" in result or result.get("ok") is False or result.get("success") is False:
            return f"Couldn't do that: {result.get('error') or 'no result came back.'}"
        # Search tools can return useful data without an action final_reply.
        return "Tool result (no app or state change verified):\n" + json.dumps(
            {key: value for key, value in result.items() if key != "_image_path"}, default=str
        )

    def _finish_reply(self, reply: str, *, restart: bool = False) -> None:
        if restart:
            self.restart_stream.emit()
        self.history.append(Message(role="assistant", text=reply))
        self.text_delta.emit(reply)
        self.finished.emit(reply)

    async def _run_scheduled_command(self, cmd: str) -> dict:
        """Execute a delayed local or tool command outside the initial reply turn."""
        calls = match_local_sequence(cmd)
        if calls is None:
            single = match_local_command(cmd)
            calls = [single] if single is not None else None
        if calls:
            replies: list[str] = []
            for c in calls:
                c.call_id = f"sched-{time.monotonic_ns()}"
                context = ToolContext(
                    config=self.cfg.tools, confirm=self.confirm,
                    target_hwnd=self._turn_target, set_target=self._set_turn_target,
                    gemini=self._gemini, read_screen=self.read_screen_handler,
                )
                context.memory = self.memory
                context.notify = self.notify
                context.voice_control = self.voice_control
                context.ui_control = self.ui_control
                context.capture_guard = self.capture_guard
                context.overlay_control = self.overlay_control
                context.features = getattr(self.cfg, "features", None)
                context.schedule_run = self._run_scheduled_command
                res = await self.registry.execute(c.name, c.args, context)
                if isinstance(res, dict) and res.get("final_reply"):
                    replies.append(str(res["final_reply"]))
                if isinstance(res, dict) and res.get("error"):
                    return {"error": res["error"], "final_reply": res.get("final_reply") or res["error"]}
            return {"verified": True, "final_reply": " ".join(replies) or f"Executed '{cmd}'."}
        if not self.busy:
            await self.send(cmd)
            last = self.history[-1].text if self.history else ""
            return {"verified": True, "final_reply": last or f"Executed '{cmd}'."}
        return {"error": "Hero was busy when scheduled command triggered.", "final_reply": f"Skipped '{cmd}' because Hero was busy."}

    async def _plan_screen_step(
        self,
        image_bytes: bytes,
        goal: str,
        history: list[str] | None = None,
        *,
        image_size: tuple[int, int],
    ) -> dict:
        if not self._force_offline and self._gemini is not None:
            return await self._gemini.plan_screen_step(image_bytes, goal, history, image_size=image_size)
        if not self._force_offline and self._compat.configured:
            return await self._compat.plan_screen_step(image_bytes, goal, history, image_size=image_size)
        if self.cfg.ollama.enabled:
            return await self._ollama.plan_screen_step(image_bytes, goal, history, image_size=image_size)
        raise ProviderError("No vision model enabled (Gemini, OpenAI-compatible API, or Ollama vision).")

    async def _execute_tool(self, call: ToolCall) -> dict:
        action = call.args.get("action", "")
        self.tool_call_start.emit(call.name, str(action))
        context = ToolContext(config=self.cfg.tools, confirm=self.confirm,
                              target_hwnd=self._turn_target, set_target=self._set_turn_target,
                              gemini=self._gemini, read_screen=self.read_screen_handler)
        context.memory = self.memory
        context.notify = self.notify
        context.voice_control = self.voice_control
        context.ui_control = self.ui_control
        context.capture_guard = self.capture_guard
        context.overlay_control = self.overlay_control
        context.vision_planner = self._plan_screen_step
        context.features = getattr(self.cfg, "features", None)
        context.schedule_run = self._run_scheduled_command
        self._turn_tools_executed = True
        try:
            result = await asyncio.wait_for(
                self.registry.execute(call.name, call.args, context), timeout=180.0
            )
            if not isinstance(result, dict):
                result = {"error": "Something went wrong."}
            else:
                result = dict(result)
        except asyncio.TimeoutError:
            result = {"error": "Took too long and timed out."}
        except Exception as exc:
            result = {"error": self._plain_short_error(str(exc) or exc.__class__.__name__)}
        ok = ("error" not in result and result.get("ok") is not False
              and result.get("success") is not False)
        if not ok and call.name in ACTION_TOOLS and not self._has_final_reply(result):
            short_err = self._plain_short_error(str(result.get("error") or "couldn't do that."))
            result["final_reply"] = f"{call.name} failed: {short_err}"
        if not ok and call.name == "click_object" and self._turn_target:
            try:
                from tools.system_actions import uia_list_elements

                els = await asyncio.to_thread(uia_list_elements, int(self._turn_target), 16)
                names = [
                    f"{e['type']}: {e['name'] or e['id']}"
                    for e in els
                    if e.get("name") or e.get("id")
                ][:12]
                if names:
                    result["available_controls"] = names
            except Exception:
                pass
        # No command, query, target or text arguments (or exception traceback)
        # are written to the log; tool/result history retains provider evidence.
        state = result.get("state", result.get("current_state", result.get("volume", result.get("brightness"))))
        log.info("Tool name=%s ok=%s action=%s state=%s",
                 call.name, ok, action, state)
        image_path = result.get("_image_path")
        payload = json.dumps(
            {key: value for key, value in result.items() if key != "_image_path"}, default=str
        )
        self.history.append(
            Message(
                role="tool",
                text=payload,
                tool_name=call.name,
                tool_call_id=call.call_id,
            )
        )
        if image_path and Path(image_path).exists():
            self.history.append(
                Message(
                    role="user",
                    text=f"[Image captured by {call.name} — analyze it in the context of the request.]",
                    images=[str(image_path)],
                )
            )
        brief = str(result.get("final_reply") or payload)
        self.tool_call_done.emit(call.name, ok, brief if len(brief) <= 160 else brief[:157] + "...")
        return result

    async def _offline_messages(self, messages: list[Message]) -> list[Message]:
        """Replace images with local OCR text for text-only local models."""
        out: list[Message] = []
        for msg in messages:
            if not msg.images:
                out.append(msg)
                continue
            texts: list[str] = []
            for path in msg.images:
                if path not in self._ocr_cache:
                    try:
                        self._ocr_cache[path] = await asyncio.to_thread(
                            ocr_image, path, self.cfg.tools.tesseract_cmd
                        )
                    except Exception as exc:
                        log.warning("OCR failed for %s: %s", path, exc)
                        self._ocr_cache[path] = ""
                extracted = self._ocr_cache[path]
                texts.append(
                    f"[Attached image OCR text]\n{extracted}"
                    if extracted
                    else "[Attached image — offline OCR unavailable; describe limits honestly]"
                )
            combined = (msg.text + "\n\n" + "\n\n".join(texts)).strip()
            out.append(Message(role=msg.role, text=combined))
        return out

    def _trimmed_history(self) -> list[Message]:
        limit = self.cfg.memory.max_history_messages
        if len(self.history) > limit:
            tail = self.history[-limit:]
            start = 0
            for index, msg in enumerate(tail):
                if msg.role == "user" and not msg.text.startswith("[Image captured"):
                    start = index
                    break
            tail = tail[start:]
        else:
            tail = list(self.history)

        # Strip stale image paths from older turns (keep only the last 4 messages
        # with images) so old screenshots aren't re-uploaded on every future turn.
        cutoff = max(0, len(tail) - 4)
        out: list[Message] = []
        for idx, msg in enumerate(tail):
            if idx < cutoff and msg.images:
                out.append(
                    Message(
                        role=msg.role,
                        text=msg.text or "[Earlier attached image omitted]",
                        tool_calls=msg.tool_calls,
                        tool_name=msg.tool_name,
                        tool_call_id=msg.tool_call_id,
                    )
                )
            else:
                out.append(msg)
        return out

    def _system_prompt(self, recalled: list[str]) -> str:
        blocks: list[str] = []
        facts = self.memory.get_facts()
        if facts:
            joined = "\n".join(f"- {key}: {value}" for key, value in facts.items())
            blocks.append(f"Known user facts:\n{joined}")
        if self._live_apps:
            try:
                from tools.notch_features import describe_app_command_context

                app_ctx = describe_app_command_context(self._live_apps)
                if app_ctx:
                    blocks.append(app_ctx)
            except Exception:
                pass
        if self._supports_self_training():
            learned_summary = self.memory.get_learned_summary(8)
            if learned_summary:
                blocks.append(learned_summary)
        if recalled:
            joined = "\n---\n".join(recalled)
            blocks.append(
                "Relevant excerpts from earlier conversations (may be stale; "
                f"verify before relying on them):\n{joined}"
            )
        memory_block = ("\n\n" + "\n\n".join(blocks)) if blocks else ""
        pc_summary = ""
        try:
            from tools.jarvis_pc import get_pc_profile_summary

            pc_summary = get_pc_profile_summary(getattr(self.memory, "data_dir", None), cache_only=True)
        except Exception:
            pc_summary = ""
        jarvis_lines = [
            "Mode: Helpful PC buddy — talk like a normal everyday person "
            "using simple, common words (never like a high-level software worker or tech manual). "
            "Keep failed actions very short (one simple line). Use the live PC info below or "
            "inspect_pc to answer about this computer, and pc_control to change settings directly."
        ]
        if pc_summary:
            jarvis_lines.append(pc_summary)
        feats = getattr(self.cfg, "features", None)
        voice_cfg = getattr(self.cfg, "voice", None)
        _on = lambda obj, attr, d=False: "ON" if getattr(obj, attr, d) else "OFF"
        jarvis_lines.append(
            "About Yourself (Hero self-knowledge — live right now): "
            f"Hotkey: {getattr(getattr(self.cfg, 'ui', None), 'hotkey', 'ctrl+space')} (summon/hide), "
            f"PTT: {getattr(voice_cfg, 'push_to_talk_hotkey', 'ctrl+shift+v')}, double-Esc stops visual autopilot. "
            f"Live states: dictate_mode={_on(feats, 'dictate_to_app')}, live_talk={_on(feats, 'live_talk')}, "
            f"notch_bar={_on(feats, 'notch_island', True)}, live_apps_dot={_on(feats, 'live_apps_dot', True)}, "
            f"mini_orb={_on(feats, 'mini_orb')}, self_training={_on(feats, 'self_training', True)}, "
            f"safety_guards={_on(feats, 'safety_guards')}, wake_word={_on(voice_cfg, 'wake_word_enabled')}, "
            f"tts={_on(voice_cfg, 'tts_enabled')}, fast_stt={getattr(voice_cfg, 'stt_provider', 'auto')}. "
            "Settings tabs: General, AI, Voice, Memory, Tools, Features, Advanced. "
            "Permanent always-on features: Clipboard history, Custom command macros, Header timer pill, "
            "Snip & Explain, PDF/DOCX reader, Combine AI hybrid routing, and live PC awareness. "
            "Separate fast voice-to-text engine: Groq Whisper (whisper-large-v3-turbo) when GROQ_API_KEY/stt_api_key is set, "
            "else dedicated Gemini Flash-Lite. "
            "Capabilities you can toggle yourself via hero_settings ('turn on/off/toggle <feature>'). "
            "Multitasking: split screen / two half screen, close multiple apps or close all except X, minimise all, "
            "combined app launch, loop tasking ('repeat/loop <cmd> N times every S seconds'), "
            "timer tasking (seconds/minutes/hours), repeated scrolling, type + Enter/send/submit, "
            "move mouse everywhere/anchors/corner sweep, draw shapes at position, swipe/pinch/long-press gestures, "
            "close/clear/mute/unmute Windows notifications, Boss Key, Focus Mode, "
            "verified visual loops (open Google Chat/Gmail + recent message/email, reply to last message, summarize this tab). "
            "Dictate Mode ('go to dictate mode' / 'turn off dictate mode'): live typing into apps with editing "
            "(delete, delete word/N words, delete line/all, undo/redo, duplicate line), selection (select all/line/word), "
            "clipboard (copy/cut/paste), formatting (bold/italic/underline), navigation, casing prefixes, and spoken punctuation/symbols. "
            "Known limits: cannot click/type into UAC, Lock Screen, or Admin apps unless elevated; STT & visual loops need internet; "
            "in-memory timers reset on reboot. Only explain these when asked about Hero."
        )
        jarvis_block = "\n\n" + "\n".join(jarvis_lines)
        return SYSTEM_PROMPT.format(
            today=datetime.date.today().isoformat(),
            jarvis_block=jarvis_block,
            memory_block=memory_block,
        )

    def _set_provider(self, label: str) -> None:
        if label != self.provider:
            self.provider = label
            self.provider_changed.emit(label)