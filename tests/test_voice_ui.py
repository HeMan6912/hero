"""Deterministic offscreen voice UI tests; no config, audio capture or services."""

from __future__ import annotations

import importlib
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_SCALE_FACTOR", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QCoreApplication, QEvent, QRect, QTimer, Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QPushButton

from core.config_manager import UIConfig, VoiceConfig
from ui.spotlight_window import SpotlightWindow
from ui.system_tray import SystemTray


class SpotlightVoiceUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        for target, value in (
            ("ui.components.hud_widgets.psutil.cpu_percent", 10.0),
            ("ui.components.hud_widgets.psutil.virtual_memory", SimpleNamespace(percent=20.0)),
            ("ui.components.hud_widgets.time.strftime", "12:00"),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        glass = patch("ui.spotlight_window.apply_windows_glass")
        glass.start()
        self.addCleanup(glass.stop)
        self.cfg = UIConfig(fade_ms=0)
        self.window = SpotlightWindow(self.cfg)
        self.window.suppress_hide(True)
        self.window.configure_microphones(["Microphone Array", "USB Microphone"], "")
        self.window.show()
        self.window.activateWindow()
        self.settle()

    def tearDown(self) -> None:
        for timer in self.window.findChildren(QTimer):
            timer.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def settle(self) -> None:
        # Drain queued zero-delay size updates without sleeps or timed assertions.
        for _ in range(3):
            self.app.processEvents()
            self.window.layout().activate()
            self.window._container.layout().activate()
        for timer in self.window.findChildren(QTimer):
            timer.stop()

    def test_configure_microphones_selects_silently_and_handles_missing_device(self) -> None:
        selected = QSignalSpy(self.window.microphone_selected)
        self.window.configure_microphones(["Microphone Array", "USB Microphone"], "USB Microphone")
        combo = self.window._mic_device
        self.assertEqual(
            [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())],
            [("Auto microphone", ""), ("Microphone Array", "Microphone Array"),
             ("USB Microphone", "USB Microphone")],
        )
        self.assertEqual(combo.currentData(), "USB Microphone")
        self.window.configure_microphones([], "Disconnected microphone", enabled=False)
        self.assertEqual(combo.currentIndex(), 0)
        self.assertEqual(combo.currentData(), "")
        for control in (combo, self.window._mic_btn, self.window._wake_btn):
            self.assertFalse(control.isEnabled())
        self.window.configure_microphones(["USB Microphone"], "", enabled=True)
        for control in (combo, self.window._mic_btn, self.window._wake_btn):
            self.assertTrue(control.isEnabled())
        self.assertEqual(len(selected), 0)

    def test_programmatic_wake_update_never_reemits_toggled(self) -> None:
        toggled = QSignalSpy(self.window.wake_toggled)
        # Model the controller's wake-enabled feedback path: user change -> render.
        self.window.wake_toggled.connect(self.window.set_wake_enabled)
        for enabled in (True, True, False, False):
            self.window.set_wake_enabled(enabled)
            self.assertEqual(self.window._wake_btn.isChecked(), enabled)
            self.assertEqual(self.window._wake_btn.text(), "Wake: on" if enabled else "Wake: off")
        self.assertEqual(len(toggled), 0)
        self.window._wake_btn.click()
        self.assertEqual(list(toggled), [[True]])
        self.window._wake_btn.click()
        self.assertEqual(list(toggled), [[True], [False]])

    def test_voice_states_render_recording_transcribing_review_and_idle(self) -> None:
        expectations = (
            ("recording", True, True, False, "Stop", True, False),
            ("transcribing", True, False, False, "Mic", False, False),
            ("review", False, False, True, "Mic", True, True),
            ("idle", False, False, False, "Mic", True, True),
        )
        for state, cancel, meter, review, mic_text, mic_enabled, send_enabled in expectations:
            with self.subTest(state=state):
                self.window.set_voice_state(state)
                self.settle()
                self.assertEqual(self.window._voice_cancel_btn.isVisible(), cancel)
                self.assertEqual(self.window._voice_meter.isVisible(), meter)
                self.assertEqual(self.window._voice_review.isVisible(), review)
                self.assertEqual(self.window._rec_label.isVisible(), state == "recording")
                self.assertEqual(self.window._equalizer.isVisible(), state == "recording")
                self.assertEqual(self.window._mic_btn.text(), mic_text)
                self.assertEqual(self.window._mic_btn.isEnabled(), mic_enabled)
                self.assertEqual(self.window._send_btn.isEnabled(), send_enabled)
                self.assertEqual(self.window._mic_device.isEnabled(), not cancel)
                self.assertTrue(self.window._voice_label.text())
                if state == "review":
                    self.assertIn("nothing sent", self.window._voice_label.text().lower())

    def test_voice_meter_clamps_and_duration_only_changes_while_recording(self) -> None:
        self.window.set_voice_state("recording")
        for level, expected in ((-1.0, 0), (0.0, 0), (0.375, 37), (1.0, 100), (4.0, 100)):
            with self.subTest(level=level):
                self.window.set_voice_level(level)
                self.assertEqual(self.window._voice_meter.value(), expected)
        self.window.set_voice_duration(2.25)
        self.assertEqual(self.window._rec_label.text(), "REC 2.2s")
        self.window.set_voice_state("transcribing")
        self.assertEqual(self.window._rec_label.text(), "REC")
        self.window.set_voice_duration(9.0)
        self.assertEqual(self.window._rec_label.text(), "REC")
        self.window.set_voice_state("review")
        self.window.set_voice_duration(12.0)
        self.assertEqual(self.window._rec_label.text(), "REC")

    def test_draft_roundtrip_preserves_text_and_moves_cursor_without_submitting(self) -> None:
        submitted = QSignalSpy(self.window.submitted)
        for text in ("  Existing draft  ", "First line\nRecognised voice: café", ""):
            with self.subTest(text=text):
                self.window.set_draft_text(text)
                self.assertEqual(self.window.draft_text(), text)
                self.assertEqual(self.window._input.textCursor().position(), len(text))
        self.assertEqual(len(submitted), 0)

    def test_cancel_and_escape_emit_intent_instead_of_hiding_active_voice(self) -> None:
        cancelled = QSignalSpy(self.window.voice_cancel_requested)
        with patch.object(self.window, "hide_animated") as hide:
            for state in ("recording", "transcribing"):
                with self.subTest(state=state):
                    self.window.set_voice_state(state)
                    self.settle()
                    before = len(cancelled)
                    self.window._voice_cancel_btn.click()
                    QTest.keyClick(self.window._input, Qt.Key.Key_Escape)
                    QTest.keyClick(self.window, Qt.Key.Key_Escape)
                    self.assertEqual(len(cancelled), before + 3)
                    self.assertTrue(self.window.isVisible())
                    hide.assert_not_called()
            for state in ("idle", "review"):
                with self.subTest(state=state):
                    self.window.set_voice_state(state)
                    before = len(cancelled)
                    QTest.keyClick(self.window._input, Qt.Key.Key_Escape)
                    self.assertEqual(len(cancelled), before)
            self.assertEqual(hide.call_count, 2)

    def test_mic_discard_and_device_selection_emit_only_user_intents(self) -> None:
        mic = QSignalSpy(self.window.mic_requested)
        discard = QSignalSpy(self.window.voice_discard_requested)
        selected = QSignalSpy(self.window.microphone_selected)
        submitted = QSignalSpy(self.window.submitted)
        self.window._mic_btn.click()
        self.window.set_voice_state("recording")
        self.window._mic_btn.click()
        self.assertEqual(len(mic), 2)
        self.window.set_voice_state("review")
        self.window.set_draft_text("Review this before sending")
        self.settle()
        discard_button = next(
            button for button in self.window._voice_review.findChildren(QPushButton)
            if button.text() == "Discard voice"
        )
        discard_button.click()
        self.assertEqual(len(discard), 1)
        self.assertEqual(self.window.draft_text(), "Review this before sending")
        self.window._mic_device.setCurrentIndex(2)
        self.window._mic_device.setCurrentIndex(0)
        self.assertEqual(list(selected), [["USB Microphone"], [""]])
        self.assertEqual(len(submitted), 0)

    def test_send_is_blocked_during_recording_and_transcribing(self) -> None:
        submitted = QSignalSpy(self.window.submitted)
        for state in ("recording", "transcribing"):
            with self.subTest(state=state):
                self.window.set_voice_state(state)
                self.window.set_draft_text("Never execute while capturing voice")
                self.window._send_btn.click()
                QTest.keyClick(self.window._input, Qt.Key.Key_Return)
                self.window.submit_text("Still blocked via public submit_text")
                self.assertEqual(len(submitted), 0)
                self.assertEqual(self.window.draft_text(), "Still blocked via public submit_text")
                self.assertFalse(self.window._send_btn.isEnabled())
                self.assertEqual(len(self.window._bubbles), 0)
        for state in ("recording", "transcribing", "review", "idle"):
            self.window.set_voice_state(state)
            self.window.set_busy(True)
            with self.subTest(state=state, busy=True):
                self.assertFalse(self.window._send_btn.isEnabled())
                self.assertFalse(self.window._mic_btn.isEnabled())
                self.window.submit_text("Busy must not send")
                self.assertEqual(len(submitted), 0)
            self.window.set_busy(False)
            with self.subTest(state=state, busy=False):
                self.assertEqual(self.window._send_btn.isEnabled(), state not in ("recording", "transcribing"))
                self.assertEqual(self.window._mic_btn.isEnabled(), state != "transcribing")

    def test_controller_review_appends_transcript_without_auto_send_and_discard_restores(self) -> None:
        # Invoke only the small handlers on a plain mock context. Never construct
        # HeroApp/ConfigManager, start VoiceInput or initialise a router.
        with (
            patch("audio.voice_input.sd.InputStream", side_effect=AssertionError("No microphone capture")),
            patch("audio.voice_input.sd.query_devices", side_effect=AssertionError("No device enumeration")),
            patch("audio.voice_input.sd.query_hostapis", side_effect=AssertionError("No host enumeration")),
        ):
            main = importlib.import_module("main")
            with patch.object(main, "ConfigManager", side_effect=AssertionError("No configuration I/O")):
                controller = SimpleNamespace(
                    window=self.window,
                    voice=Mock(),
                    tray=Mock(),
                    router=Mock(busy=False),
                    cfg=SimpleNamespace(voice=VoiceConfig()),
                    _voice_draft="",
                    _transcription_task=None,
                )
                submitted = QSignalSpy(self.window.submitted)
                self.window.set_draft_text("  My existing draft  ")
                main.HeroApp._on_recording_started(controller)
                self.assertEqual(self.window.draft_text(), "  My existing draft  ")
                main.HeroApp._on_voice_state(controller, "review")
                main.HeroApp._on_transcript(controller, "Recognised command")
                self.settle()
                # The composer preserves the draft verbatim; only the recognised
                # line is appended, and Discard later removes exactly that range.
                self.assertEqual(self.window.draft_text(), "  My existing draft  \nRecognised command")
                self.assertEqual(len(submitted), 0)
                self.assertEqual(len(self.window._bubbles), 0)
                controller.router.send.assert_not_called()
                controller.tray.set_voice_state.assert_called_once_with("review")
                main.HeroApp._discard_voice(controller)
                self.assertEqual(self.window.draft_text(), "  My existing draft  ")
                self.assertEqual(controller._voice_draft, "")
                controller.voice.complete_review.assert_called_once_with()
                self.assertEqual(len(submitted), 0)
                self.window.set_draft_text("Edited voice command")
                self.window._send_btn.click()
                self.assertEqual(list(submitted), [["Edited voice command", []]])

    def test_default_layout_keeps_voice_and_composer_controls_inside_bounds(self) -> None:
        self.assertEqual((self.cfg.width, self.cfg.max_height), (760, 600))
        # Force a scrolling transcript, an attachment row and a tall composer.
        self.window.add_user_message("Long transcript line.\n" * 70, [])
        self.window.add_attachment(str(Path(__file__).with_name("voice-layout-placeholder.txt")))
        self.window.set_draft_text("Multiline editable draft\n" * 8)
        for state, busy in (("idle", False), ("recording", False), ("transcribing", False),
                            ("review", False), ("review", True)):
            with self.subTest(state=state, busy=busy):
                self.window.set_busy(busy)
                self.window.set_voice_state(state)
                self.settle()
                self.assertEqual(self.window.width(), self.cfg.width + 28)
                self.assertLessEqual(self.window.height(), self.cfg.max_height + 28)
                container = self.window._container
                self.assertLessEqual(container.height(), self.cfg.max_height)
                controls = [self.window._wake_btn, self.window._mic_btn, self.window._mic_device,
                            self.window._voice_label, self.window._input, self.window._snip_btn,
                            self.window._attach_btn, self.window._send_btn, self.window._attachment_bar]
                if state in ("recording", "transcribing"):
                    controls.append(self.window._voice_cancel_btn)
                if state == "recording":
                    controls.extend((self.window._voice_meter, self.window._rec_label))
                if state == "review":
                    controls.extend((self.window._voice_review,
                                     *self.window._voice_review.findChildren(QPushButton)))
                rectangles = []
                for control in controls:
                    with self.subTest(control=control.objectName() or type(control).__name__):
                        self.assertTrue(control.isVisible())
                        rect = QRect(control.mapTo(container, control.rect().topLeft()), control.size())
                        self.assertGreater(rect.width(), 0)
                        self.assertGreater(rect.height(), 0)
                        self.assertTrue(container.contentsRect().contains(rect),
                                        f"{type(control).__name__} {rect} outside {container.contentsRect()}")
                        if control not in (self.window._voice_review, self.window._attachment_bar):
                            rectangles.append((control, rect))
                for index, (left_control, left_rect) in enumerate(rectangles):
                    for right_control, right_rect in rectangles[index + 1:]:
                        self.assertFalse(left_rect.intersects(right_rect),
                                         f"{type(left_control).__name__} overlaps {type(right_control).__name__}")

    def test_right_docked_fills_right_edge_and_stays_in_bounds(self) -> None:
        cfg = UIConfig(fade_ms=0, dock_side="right", dock_width_ratio=0.29, dock_top_offset=42, auto_hide=False)
        docked = SpotlightWindow(cfg)
        self.addCleanup(lambda: (docked.close(), docked.deleteLater()))
        docked.configure_microphones(["Microphone Array", "USB Microphone"], "")
        docked.show_animated()
        self.app.processEvents()
        docked.layout().activate()
        docked._container.layout().activate()
        geo = docked.screen().availableGeometry()
        expected_top_off = min(42, max(0, geo.height() - 360))
        self.assertEqual(docked.y(), geo.top() + expected_top_off)
        self.assertEqual(docked.height(), geo.height() - expected_top_off)
        self.assertEqual(docked.x() + docked.width() - 1, geo.right())

        # Switching/activating Hero auto-focuses the text bar
        docked._new_chat_btn.setFocus()
        docked.eventFilter(docked, QEvent(QEvent.Type.WindowActivate))
        self.app.processEvents()
        self.assertTrue(docked._input.hasFocus() or docked.focusWidget() is docked._input)

        # Clicking outside does not auto-hide when auto_hide=False
        docked.eventFilter(docked, QEvent(QEvent.Type.WindowDeactivate))
        self.assertTrue(docked.isVisible())

        container = docked._container
        controls = [docked._wake_btn, docked._mic_btn, docked._mic_device,
                    docked._input, docked._snip_btn, docked._read_btn,
                    docked._attach_btn, docked._send_btn]
        rects = []
        for control in controls:
            rect = QRect(control.mapTo(container, control.rect().topLeft()), control.size())
            self.assertTrue(container.contentsRect().contains(rect),
                            f"{type(control).__name__} {rect} outside {container.contentsRect()}")
            rects.append((control, rect))
        for i, (lc, lr) in enumerate(rects):
            for rc, rr in rects[i + 1:]:
                self.assertFalse(lr.intersects(rr),
                                 f"{type(lc).__name__} overlaps {type(rc).__name__}")


class SystemTrayVoiceUITests(unittest.TestCase):
    def setUp(self) -> None:
        self.icon = Mock(name="offscreen_tray_icon")
        icon_patcher = patch("ui.system_tray.pystray.Icon", return_value=self.icon)
        self.icon_factory = icon_patcher.start()
        self.addCleanup(icon_patcher.stop)
        self.tray = SystemTray("ctrl+space", voice_enabled=False)
        self.menu = self.icon_factory.call_args.args[3]

    def test_tray_voice_menu_checked_state_and_callbacks_without_native_icon(self) -> None:
        items = {item.text: item for item in self.menu.items}
        wake = items["Wake-word listening (local)"]
        readback = items["Voice readback"]
        wake_signal = QSignalSpy(self.tray.wake_toggled)
        readback_signal = QSignalSpy(self.tray.voice_toggled)
        mic_signal = QSignalSpy(self.tray.mic_requested)
        cancel_signal = QSignalSpy(self.tray.voice_cancel_requested)
        self.assertFalse(wake.checked)
        self.assertFalse(readback.checked)
        self.tray.set_wake_enabled(True)
        self.tray.set_voice_enabled(True)
        self.assertTrue(wake.checked)
        self.assertTrue(readback.checked)
        self.assertEqual(self.icon.update_menu.call_count, 2)
        self.assertEqual(len(wake_signal), 0)
        self.assertEqual(len(readback_signal), 0)
        wake(self.icon)
        readback(self.icon)
        items["Record voice command"](self.icon)
        items["Cancel voice recording"](self.icon)
        for signal in (wake_signal, readback_signal, mic_signal, cancel_signal):
            self.assertEqual(len(signal), 1)
        self.tray.set_wake_enabled(False)
        self.tray.set_voice_enabled(False)
        self.assertFalse(wake.checked)
        self.assertFalse(readback.checked)
        self.icon.run.assert_not_called()

    def test_tray_tooltip_retains_provider_and_voice_state_with_length_bound(self) -> None:
        self.tray.set_voice_state("recording")
        self.assertEqual(self.icon.title, "Hero — press ctrl+space · voice: recording")
        for provider, expected in (("gemini:test-model", "online"),
                                   ("ollama:test-model", "offline mode"),
                                   ("missing", "no provider configured")):
            self.tray.set_status(provider)
            for state in ("recording", "transcribing", "review", "idle"):
                with self.subTest(provider=provider, state=state):
                    self.tray.set_voice_state(state)
                    self.assertIn(expected, self.icon.title)
                    self.assertTrue(self.icon.title.endswith(f"voice: {state}"))
                    self.assertLessEqual(len(self.icon.title), 127)
        self.tray.set_status("gemini:" + "x" * 300)
        self.tray.set_voice_state("transcribing")
        self.assertLessEqual(len(self.icon.title), 127)
        self.icon.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
