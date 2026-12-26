"""Offline controller/composer regressions; no live app, config, mic or services.

Run only this suite from the project root:
    .venv/Scripts/python.exe -m unittest discover -s tests -p test_voice_integration.py -v

Known production regressions fail normally, rather than being expected failures.
"""
from __future__ import annotations

import asyncio
import importlib
import os
import sys
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import MethodType, ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import QApplication, QTextEdit

from core.config_manager import ConfigManager
from ui.spotlight_window import SpotlightWindow


def _forbidden(*args, **kwargs):
    raise AssertionError("Integration tests must not start native services or configuration I/O")


@contextmanager
def _mock_app_imports():
    """Import the real controller without loading its unrelated service backends.

    Restore just the replaced entries, not the entire module cache, so this
    suite remains independent of test_voice.py and test_voice_ui.py.
    """
    surfaces = {
        "keyboard": ("add_hotkey", "unhook_all"),
        "audio.tts_engine": ("TTSEngine",),
        "audio.voice_input": ("VoiceInput", "microphone_devices"),
        "core.ai_router": ("AIRouter",),
        "core.memory_store": ("MemoryStore",),
        "tools": ("create_registry",),
        "tools.vision_tools": ("SnipOverlay", "capture_full_screen", "discard_capture"),
        "tools.screen_reader": ("extract_image_text",),
        "ui.system_tray": ("SystemTray",),
    }
    missing = object()
    originals = {name: sys.modules.get(name, missing) for name in surfaces}
    try:
        for name, attributes in surfaces.items():
            module = ModuleType(name)
            if name == "tools":
                module.__path__ = []
            for attribute in attributes:
                setattr(module, attribute, Mock(name=attribute, side_effect=_forbidden))
            sys.modules[name] = module
        yield
    finally:
        for name, original in originals.items():
            if original is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


with (
    patch.object(ConfigManager, "__init__", side_effect=_forbidden),
    patch.object(ConfigManager, "data_dir", side_effect=_forbidden),
    _mock_app_imports(),
):
    main = importlib.import_module("main")

_APP = None
_GUARDS = None


def setUpModule():
    global _APP, _GUARDS
    _GUARDS = ExitStack()
    for owner, attribute in (
        (ConfigManager, "__init__"), (ConfigManager, "data_dir"),
        (main.HeroApp, "__init__"), (main, "main"),
    ):
        _GUARDS.enter_context(patch.object(owner, attribute, side_effect=_forbidden))
    _APP = QApplication.instance() or QApplication(["offline-voice-integration"])
    _APP.setQuitOnLastWindowClosed(False)


def tearDownModule():
    _GUARDS.close()


def _make_controller(window=None, state="idle", busy=False):
    if window is None:
        window = Mock(spec=[
            "isVisible", "show_animated", "draft_text", "set_draft_text",
            "insert_voice_transcript", "discard_voice_transcript", "_submit",
            "begin_assistant", "set_busy", "show_toast", "clear_transcript",
            "set_voice_state",
        ])
        window.isVisible.return_value = True
    voice = SimpleNamespace(
        state=state, _blocks=set(), _pending=None, _review=state == "review",
        complete_review=Mock(), complete_transcription=Mock(),
    )
    controller = SimpleNamespace(
        cfg=SimpleNamespace(
            voice=SimpleNamespace(auto_submit=False, tts_enabled=True),
            ollama=SimpleNamespace(enabled=True),
        ),
        window=window, voice=voice, tray=Mock(spec=["set_voice_state"]),
        router=SimpleNamespace(
            busy=busy, send=AsyncMock(), retry_last=AsyncMock(),
            retry_last_offline=AsyncMock(), clear_session=Mock(),
            transcribe_audio=AsyncMock(),
        ),
        tts=SimpleNamespace(speak=AsyncMock()),
        _voice_draft="", _transcription_task=None, _readback_task=None,
        _skip_next_readback=False,
    )

    def set_blocked(reason, blocked):
        if blocked:
            voice._blocks.add(reason)
        else:
            voice._blocks.discard(reason)

    def cancel(*args, **kwargs):
        voice._pending = None
        voice._review = False
        voice.state = "idle"
        # Model the state_changed connection established by _wire(), without
        # constructing VoiceInput or its Qt timer/native wake helper.
        main.HeroApp._on_voice_state(controller, "idle")

    voice.set_blocked = Mock(side_effect=set_blocked)
    voice.cancel = Mock(side_effect=cancel)
    controller._read_response = MethodType(main.HeroApp._read_response, controller)
    return controller


def _make_composer(test):
    # A real QTextDocument is essential: mock strings cannot expose selection
    # tracking bugs when the user edits before/after a voice insertion.
    window = SimpleNamespace(
        _input=QTextEdit(), _voice_insert=None,
        isVisible=Mock(return_value=True), show_animated=Mock(),
        _submit=Mock(), set_voice_state=Mock(), clear_transcript=Mock(),
        show_toast=Mock(), begin_assistant=Mock(), set_busy=Mock(),
    )
    for name in (
        "draft_text", "set_draft_text", "insert_voice_transcript", "discard_voice_transcript",
    ):
        bound = MethodType(getattr(SpotlightWindow, name), window)
        setattr(window, name, Mock(wraps=bound))

    def dispose():
        window._voice_insert = None
        window._input.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    test.addCleanup(dispose)
    return window


def _type_text(window, text, at_start=False):
    cursor = window._input.textCursor()
    cursor.movePosition(
        QTextCursor.MoveOperation.Start if at_start else QTextCursor.MoveOperation.End
    )
    cursor.insertText(text)
    window._input.setTextCursor(cursor)


async def _cancel_tasks(tasks):
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class VoiceComposerIntegrationTests(unittest.TestCase):
    def test_transcript_preserves_text_typed_during_recognition(self):
        window = _make_composer(self)
        controller = _make_controller(window)
        initial = "  Existing draft  "
        window.set_draft_text(initial)
        main.HeroApp._on_recording_started(controller)
        main.HeroApp._on_voice_state(controller, "transcribing")
        _type_text(window, "\nTyped while recognition was pending")
        current = window.draft_text()

        main.HeroApp._on_transcript(controller, "Recognised voice: café")

        self.assertEqual(window.draft_text(), current + "\nRecognised voice: café")
        window.insert_voice_transcript.assert_called_once_with("Recognised voice: café")
        window._submit.assert_not_called()
        controller.router.send.assert_not_called()

    def test_discard_preserves_nonvoice_edits_before_and_after_insertion(self):
        window = _make_composer(self)
        controller = _make_controller(window)
        window.set_draft_text("Original typed draft")
        main.HeroApp._on_recording_started(controller)
        _type_text(window, "\nTyped during recognition")
        current = window.draft_text()
        main.HeroApp._on_transcript(controller, "Voice text to discard")
        _type_text(window, "\nTyped after recognition")
        _type_text(window, "Added before the original draft\n", at_start=True)

        main.HeroApp._discard_voice(controller)

        self.assertEqual(
            window.draft_text(),
            "Added before the original draft\n" + current + "\nTyped after recognition",
        )
        window.discard_voice_transcript.assert_called_once_with()
        self.assertIsNone(window._voice_insert)
        self.assertEqual(controller._voice_draft, "")
        controller.voice.complete_review.assert_called_once_with()
        window._submit.assert_not_called()
        controller.router.send.assert_not_called()


class VoiceAsyncIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_old_readback_cannot_unblock_current_synthesis(self):
        controller = _make_controller()
        started = {name: asyncio.Event() for name in ("old", "new")}
        release = {name: asyncio.Event() for name in ("old", "new")}
        tasks = []
        self.addAsyncCleanup(_cancel_tasks, tasks)

        async def speak(text):
            started[text].set()
            await release[text].wait()

        controller.tts.speak.side_effect = speak
        main.HeroApp._speak_response(controller, "old")
        old = controller._readback_task
        tasks.append(old)
        await started["old"].wait()  # Enter the old task's try/finally first.
        main.HeroApp._speak_response(controller, "new")
        current = controller._readback_task
        tasks.append(current)
        await started["new"].wait()
        with self.assertRaises(asyncio.CancelledError):
            await old

        self.assertIs(controller._readback_task, current)
        self.assertIn("synthesis", controller.voice._blocks)
        self.assertEqual(controller.voice.set_blocked.call_args_list, [
            call("synthesis", True), call("synthesis", True),
        ])
        release["new"].set()
        await current
        self.assertIsNone(controller._readback_task)
        self.assertNotIn("synthesis", controller.voice._blocks)
        self.assertEqual(controller.voice.set_blocked.call_args_list, [
            call("synthesis", True), call("synthesis", True), call("synthesis", False),
        ])
        self.assertEqual(controller.tts.speak.await_args_list, [call("old"), call("new")])

    async def test_api_and_offline_retry_block_wake_until_success(self):
        for offline in (False, True):
            with self.subTest(offline=offline):
                controller = _make_controller()
                started, release = asyncio.Event(), asyncio.Event()
                tasks = []
                self.addAsyncCleanup(_cancel_tasks, tasks)
                selected = controller.router.retry_last_offline if offline else controller.router.retry_last
                other = controller.router.retry_last if offline else controller.router.retry_last_offline

                async def retry():
                    self.assertIn("chat", controller.voice._blocks)
                    started.set()
                    await release.wait()
                    self.assertIn("chat", controller.voice._blocks)

                selected.side_effect = retry
                controller.window.begin_assistant.side_effect = lambda: self.assertIn(
                    "chat", controller.voice._blocks
                )
                task = asyncio.create_task(main.HeroApp._retry_turn(controller, offline))
                tasks.append(task)
                # Wait for either startup or task failure, so a broken method
                # fails promptly rather than hanging on an unset Event.
                waiter = asyncio.create_task(started.wait())
                tasks.append(waiter)
                await asyncio.wait((task, waiter), return_when=asyncio.FIRST_COMPLETED)
                if task.done():
                    await task
                self.assertTrue(started.is_set())
                self.assertIn("chat", controller.voice._blocks)
                release.set()
                await task

                selected.assert_awaited_once_with()
                other.assert_not_awaited()
                self.assertNotIn("chat", controller.voice._blocks)
                self.assertEqual(controller.voice.set_blocked.call_args_list, [
                    call("chat", True), call("chat", False),
                ])
                self.assertEqual(controller.window.set_busy.call_args_list, [call(True), call(False)])
                controller.window.begin_assistant.assert_called_once_with()
                controller.window.show_toast.assert_not_called()

    async def test_api_and_offline_retry_unblock_wake_after_error(self):
        for offline in (False, True):
            with self.subTest(offline=offline):
                controller = _make_controller()
                selected = controller.router.retry_last_offline if offline else controller.router.retry_last
                other = controller.router.retry_last if offline else controller.router.retry_last_offline

                async def fail():
                    self.assertIn("chat", controller.voice._blocks)
                    raise RuntimeError("mock retry failed")

                selected.side_effect = fail
                with self.assertRaisesRegex(RuntimeError, "mock retry failed"):
                    await main.HeroApp._retry_turn(controller, offline)

                selected.assert_awaited_once_with()
                other.assert_not_awaited()
                self.assertNotIn("chat", controller.voice._blocks)
                self.assertEqual(controller.voice.set_blocked.call_args_list, [
                    call("chat", True), call("chat", False),
                ])
                self.assertEqual(controller.window.set_busy.call_args_list, [call(True), call(False)])

    async def test_retries_refused_during_recording_transcribing_or_router_busy(self):
        for offline in (False, True):
            for state, busy in (("recording", False), ("transcribing", False), ("idle", True)):
                with self.subTest(offline=offline, state=state, busy=busy):
                    controller = _make_controller(state=state, busy=busy)
                    await main.HeroApp._retry_turn(controller, offline)
                    controller.router.retry_last.assert_not_awaited()
                    controller.router.retry_last_offline.assert_not_awaited()
                    controller.voice.set_blocked.assert_not_called()
                    controller.window.begin_assistant.assert_not_called()
                    controller.window.set_busy.assert_not_called()
                    controller.window.show_toast.assert_called_once()

    async def test_clear_session_cancels_pending_voice_before_clearing_old_draft(self):
        window = _make_composer(self)
        controller = _make_controller(window, state="transcribing")
        controller._voice_draft = "Old recording snapshot"
        controller.voice._pending = 17
        window.set_draft_text("Old typed draft")
        window.insert_voice_transcript("Old voice insertion")
        started = asyncio.Event()
        tasks = []
        self.addAsyncCleanup(_cancel_tasks, tasks)

        async def transcribe(wav_data):
            started.set()
            await asyncio.Future()

        controller.router.transcribe_audio.side_effect = transcribe
        pending = asyncio.create_task(main.HeroApp._transcribe_recording(controller, b"mock WAV", 17))
        controller._transcription_task = pending
        tasks.append(pending)
        await started.wait()

        def assert_voice_and_draft_cleared():
            controller.voice.cancel.assert_called_once()
            self.assertIsNone(controller.voice._pending)
            self.assertFalse(controller.voice._review)
            self.assertTrue(pending.cancelling() or pending.done())
            self.assertIsNone(controller._transcription_task)
            self.assertEqual(controller._voice_draft, "")
            self.assertEqual(window.draft_text(), "")
            self.assertIsNone(window._voice_insert)

        controller.router.clear_session.side_effect = assert_voice_and_draft_cleared
        window.clear_transcript.side_effect = assert_voice_and_draft_cleared
        main.HeroApp._clear_session(controller)
        await pending

        assert_voice_and_draft_cleared()
        controller.router.clear_session.assert_called_once_with()
        window.clear_transcript.assert_called_once_with()
        controller.voice.complete_transcription.assert_not_called()
        window._submit.assert_not_called()
        window.show_toast.assert_called_once()

    async def test_clear_session_resets_voice_review_and_old_composer(self):
        window = _make_composer(self)
        controller = _make_controller(window, state="review")
        controller._voice_draft = "Old recording snapshot"
        window.set_draft_text("Old typed draft")
        window.insert_voice_transcript("Voice awaiting review")

        main.HeroApp._clear_session(controller)

        controller.voice.cancel.assert_called_once()
        self.assertFalse(controller.voice._review)
        self.assertEqual(controller.voice.state, "idle")
        self.assertEqual(controller._voice_draft, "")
        self.assertEqual(window.draft_text(), "")
        self.assertIsNone(window._voice_insert)
        controller.router.clear_session.assert_called_once_with()
        window.clear_transcript.assert_called_once_with()
        window._submit.assert_not_called()


class WakeReviewGateTests(unittest.TestCase):
    """Wake transcripts must honor voice.auto_submit; review is the default."""

    def test_defaults_are_review_first_and_wake_opt_in(self):
        from core.config_manager import VoiceConfig

        cfg = VoiceConfig()
        self.assertFalse(cfg.auto_submit)
        self.assertFalse(cfg.wake_word_enabled)

    def test_wake_transcript_waits_for_review_by_default(self):
        controller = _make_controller()
        controller.voice.last_mode = "wake"
        main.HeroApp._on_transcript(controller, "hey hero, open calculator")
        controller.window.insert_voice_transcript.assert_called_once_with("open calculator")
        controller.window._submit.assert_not_called()

    def test_wake_transcript_auto_submits_only_with_explicit_opt_in(self):
        controller = _make_controller()
        controller.voice.last_mode = "wake"
        controller.cfg.voice.auto_submit = True
        main.HeroApp._on_transcript(controller, "open calculator")
        controller.window._submit.assert_called_once_with()

    def test_wake_auto_submit_skipped_while_router_busy(self):
        controller = _make_controller(busy=True)
        controller.voice.last_mode = "wake"
        controller.cfg.voice.auto_submit = True
        main.HeroApp._on_transcript(controller, "open calculator")
        controller.window.insert_voice_transcript.assert_called_once_with("open calculator")
        controller.window._submit.assert_not_called()

    def test_click_mode_never_auto_submits_even_with_opt_in(self):
        controller = _make_controller()
        controller.voice.last_mode = "click"
        controller.cfg.voice.auto_submit = True
        main.HeroApp._on_transcript(controller, "open calculator")
        controller.window._submit.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
