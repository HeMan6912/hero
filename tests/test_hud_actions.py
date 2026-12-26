"""Unit tests for New Chat and Terminate Command buttons and shortcuts."""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication

from core.config_manager import UIConfig
from ui.spotlight_window import SpotlightWindow


class HUDActionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patcher = patch("ui.spotlight_window.apply_windows_glass")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = UIConfig(fade_ms=0)
        self.window = SpotlightWindow(self.cfg)
        self.window.suppress_hide(True)
        self.window.show()

    def tearDown(self):
        self.window.close()

    def test_new_chat_button_emits_signal(self):
        self.assertTrue(hasattr(self.window, "_new_chat_btn"))
        self.assertEqual(self.window._new_chat_btn.text(), "+ New Chat")
        spy = QSignalSpy(self.window.new_chat_requested)
        QTest.mouseClick(self.window._new_chat_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(len(spy), 1)

    def test_terminate_button_state_and_signal(self):
        self.assertTrue(hasattr(self.window, "_terminate_btn"))
        self.assertIn("Terminate", self.window._terminate_btn.text())
        # When idle, terminate button should be disabled
        self.assertFalse(self.window._terminate_btn.isEnabled())

        # When set_busy(True), terminate button should become enabled
        self.window.set_busy(True)
        self.assertTrue(self.window._terminate_btn.isEnabled())

        spy = QSignalSpy(self.window.terminate_requested)
        QTest.mouseClick(self.window._terminate_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(len(spy), 1)

        # When set_busy(False), terminate button should disable again
        self.window.set_busy(False)
        self.assertFalse(self.window._terminate_btn.isEnabled())

    def test_controller_terminate_command_flow(self):
        import main
        task_mock = Mock()
        task_mock.done.return_value = False
        router_mock = Mock(busy=True)
        voice_mock = Mock(state="recording")

        controller = SimpleNamespace(
            window=self.window,
            router=router_mock,
            voice=voice_mock,
            tts=Mock(),
            _turn_task=task_mock,
            _transcription_task=None,
            _readback_task=None,
        )

        self.window.set_busy(True)
        self.assertTrue(self.window._busy)

        main.HeroApp._terminate_command(controller)

        task_mock.cancel.assert_called_once()
        router_mock.cancel_current_turn.assert_called_once()
        voice_mock.cancel.assert_called_once()
        self.assertFalse(self.window._busy)
        self.assertFalse(self.window._terminate_btn.isEnabled())

    def test_controller_new_chat_flow(self):
        import main
        router_mock = Mock(busy=False)
        voice_mock = Mock(state="idle")

        controller = SimpleNamespace(
            window=self.window,
            router=router_mock,
            voice=voice_mock,
            tts=Mock(),
            _turn_task=None,
            _voice_draft="some draft",
            _clear_session=Mock(),
        )

        self.window.set_draft_text("hello world")
        self.window.add_user_message("hello", [])

        main.HeroApp._new_chat(controller)

        router_mock.clear_session.assert_called_once()
        self.assertEqual(self.window.draft_text(), "")

    def test_history_panel_toggle_and_session_persistence(self):
        import tempfile
        from core.config_manager import MemoryConfig
        from core.memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(MemoryConfig(embedding_backend="off"), Path(tmp))
            try:
                s1 = store.session_id
                store.store_message("user", "Open youtube in comet")
                store.store_message("assistant", "Opened youtube in Comet.")
                s2 = store.new_session()
                store.store_message("user", "Take screenshot")
                store.store_message("assistant", "Captured full screen.")

                sessions = store.list_sessions()
                self.assertEqual(len(sessions), 2)
                self.assertEqual(sessions[0]["id"], s2)
                self.assertEqual(sessions[1]["title"], "Open youtube in comet")

                spy_hist = QSignalSpy(self.window.chat_history_requested)
                self.window._history_btn.click()
                self.assertEqual(len(spy_hist), 1)
                self.assertTrue(self.window._history_btn.isChecked())

                self.window.set_chat_history(sessions)
                loaded = store.load_session(s1)
                self.assertEqual(len(loaded), 2)
                self.window.render_restored_messages(loaded)
                self.assertEqual(len(self.window._bubbles), 2)
                self.assertFalse(self.window._history_btn.isChecked())

                self.assertTrue(store.delete_session(s2))
                self.assertEqual([s["id"] for s in store.list_sessions()], [s1])
            finally:
                store.close()

    def test_windows_dotpath_backslash_preserved_in_markdown_bubble(self):
        sample = r"Open requested for C:\Users\heman\.hero\captures\capture-test.png."
        self.window.begin_assistant()
        self.window.on_finished(sample)
        rendered = self.window._bubbles[-1]._markdown.toPlainText()
        self.assertIn(r"C:\Users\heman\.hero\captures\capture-test.png", rendered)

    def test_settings_panel_populate_save_and_reset(self):
        import main
        from core.config_manager import ConfigModel

        cfg = ConfigModel()
        cfg.ui.dock_side = "right"
        cfg.ui.dock_width_ratio = 0.29
        cfg.ui.dock_top_offset = 42
        cfg.ui.auto_hide = False
        cfg.gemini.model = "gemini-3.5-flash-lite"
        cfg.voice.tts_enabled = True
        cfg.voice.tts_rate = "+15%"

        self.window.set_settings_values(cfg.model_dump())
        self.window.set_memory_facts({"command_open_ai": "HERO.lnk"})
        self.window._settings_btn.click()
        self.assertFalse(self.window._settings_panel.isHidden())
        self.assertTrue(self.window._scroll.isHidden())
        self.assertEqual(len(self.window._settings_tab_btns), 7)

        # Switching tabs works cleanly
        self.window._switch_settings_tab(3)
        self.assertEqual(self.window._settings_stack.currentIndex(), 3)
        spy_fact = QSignalSpy(self.window.memory_fact_added)
        self.window._fact_key_in.setText("city")
        self.window._fact_val_in.setText("Chennai")
        self.window._on_add_fact_clicked()
        self.assertEqual(list(spy_fact), [["city", "Chennai"]])

        # Mutually exclusive with History panel
        self.window._history_btn.click()
        self.assertFalse(self.window._history_panel.isHidden())
        self.assertTrue(self.window._settings_panel.isHidden())

        self.window._settings_btn.click()
        self.assertFalse(self.window._settings_panel.isHidden())

        self.window._set_width_pct.setValue(35)
        self.window._set_hotkey.setText("ctrl+alt+h")
        self.window._set_max_rounds.setValue(9)
        self.window._set_silence_sec.setValue(1.6)
        self.window._set_tts_enabled.setChecked(False)
        self.window._set_confirm_cmds.setChecked(False)
        self.window._set_max_results.setValue(45)

        cfg_manager_mock = Mock(config=cfg)
        controller = SimpleNamespace(
            cfg=cfg,
            cfg_manager=cfg_manager_mock,
            window=self.window,
            tts=Mock(),
            tray=Mock(),
            voice=Mock(),
            router=Mock(busy=False),
            _arm_summon_hotkey=Mock(),
        )
        updates = self.window._collect_settings_values()
        main.HeroApp._apply_and_save_settings(controller, updates)

        self.assertAlmostEqual(cfg.ui.dock_width_ratio, 0.35)
        self.assertEqual(cfg.ui.hotkey, "ctrl+alt+h")
        self.assertEqual(cfg.gemini.max_tool_rounds, 9)
        self.assertAlmostEqual(cfg.voice.silence_seconds, 1.6)
        self.assertFalse(cfg.voice.tts_enabled)
        self.assertFalse(cfg.tools.confirm_mutating_commands)
        self.assertEqual(cfg.tools.max_search_results, 45)
        controller.tts.set_enabled.assert_called_once_with(False)
        controller.tray.set_voice_enabled.assert_called_once_with(False)
        controller._arm_summon_hotkey.assert_called_once_with("ctrl+alt+h")
        controller.router.reload_providers.assert_called_once()
        cfg_manager_mock.save.assert_called_once()

        self.window._reset_settings_defaults()
        self.assertEqual(self.window._collect_settings_values()["ui"]["dock_side"], "center")

    def test_background_image_opacity_persists_across_boot_and_save(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        import main
        from core.config_manager import ConfigManager
        from ui.spotlight_window import SpotlightWindow

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            img_path = tmp / "bg.png"
            Image.new("RGB", (64, 64), (30, 80, 160)).save(img_path)
            cfg_path = tmp / "config.json"

            mgr = ConfigManager(cfg_path)
            mgr.config.ui.bg_image = str(img_path)
            mgr.config.ui.bg_image_opacity = 0.58
            mgr.save()

            # Simulate cold startup from saved config.json: must NOT clobber 0.58 -> 0.0
            reloaded = ConfigManager(cfg_path)
            win = SpotlightWindow(reloaded.config.ui)
            try:
                self.assertAlmostEqual(reloaded.config.ui.bg_image_opacity, 0.58, places=2)
                self.assertAlmostEqual(win._bg_opacity.opacity(), 0.58, places=2)
                self.assertEqual(win._set_bg_opacity.value(), 58)
                self.assertEqual(win._set_bg_image.text(), str(img_path))

                # Change transparency in UI and save through controller
                win._set_bg_opacity.setValue(42)
                self.assertAlmostEqual(win._bg_opacity.opacity(), 0.42, places=2)
                controller = SimpleNamespace(
                    cfg=reloaded.config,
                    cfg_manager=reloaded,
                    window=win,
                    tts=Mock(),
                    tray=Mock(),
                    voice=Mock(),
                    router=Mock(busy=False),
                    _arm_summon_hotkey=Mock(),
                )
                main.HeroApp._apply_and_save_settings(controller, win._collect_settings_values())

                disk = ConfigManager(cfg_path)
                self.assertAlmostEqual(disk.config.ui.bg_image_opacity, 0.42, places=2)
                self.assertEqual(disk.config.ui.bg_image, str(img_path))

                # Resize/docked layout fills entire HUD container cleanly without stretching
                win.resize(568, 774)
                win._container.layout().activate()
                win._layout_bg_image()
                self.assertEqual(win._bg_image_label.geometry(), win._container.rect())
                pm = win._bg_image_label.pixmap()
                self.assertIsNotNone(pm)
                self.assertEqual(pm.deviceIndependentSize().toSize(), win._container.size())
            finally:
                win.close()

    def test_features_tab_macros_and_header_timer_pill(self):
        from core.config_manager import ConfigModel

        cfg = ConfigModel()
        data = cfg.model_dump()
        data["features"]["live_talk"] = True
        self.window.set_settings_values(data)
        self.assertTrue(self.window._set_feat_live_talk.isChecked())

        self.window._set_feat_arduino.setChecked(False)
        collected = self.window._collect_settings_values()["features"]
        self.assertFalse(collected["arduino_helper"])
        self.assertTrue(collected["clipboard_history"])
        self.assertTrue(collected["doc_reader"])
        self.assertTrue(collected["combine_ai"])
        self.assertFalse(collected["skydive_overlay"])
        self.assertTrue(collected["live_talk"])

        # Macros UI emits signals cleanly
        added = []
        deleted = []
        self.window.macro_added.connect(lambda t, c: added.append((t, c)))
        self.window.macro_deleted.connect(deleted.append)
        self.window._macro_trig_in.setText("standup")
        self.window._macro_cmd_in.setText("open hpa")
        self.window._on_add_macro_clicked()
        self.assertEqual(added, [("standup", "open hpa")])
        self.window.set_macros({"standup": "open hpa"})

        # Header timer pill visibility + cancel click
        cancelled = []
        self.window.timer_cancel_requested.connect(lambda: cancelled.append(True))
        self.window.set_active_timer(125, "Pomodoro")
        self.assertFalse(self.window._timer_chip.isHidden())
        self.assertIn("02:05", self.window._timer_chip.text())
        self.window._timer_chip.click()
        self.assertEqual(cancelled, [True])
        self.window.set_active_timer(None)
        self.assertTrue(self.window._timer_chip.isHidden())

    def test_idle_memory_trim_and_hud_hidden_signal(self):
        from tools.process_manager import trim_current_process_memory

        self.assertTrue(trim_current_process_memory())
        spy_hidden = QSignalSpy(self.window.hud_hidden)
        self.window.setWindowOpacity(0.0)
        self.window._fade_done()
        self.assertEqual(len(spy_hidden), 1)

    def test_custom_macro_pills_and_history_search_filter(self):
        self.window.set_custom_macro_pills({"morning setup": "open notes", "daily check": "system health"})
        pill_texts = [
            self.window._pills_layout.itemAt(i).widget().text()
            for i in range(self.window._pills_layout.count())
            if self.window._pills_layout.itemAt(i).widget() is not None
        ]
        self.assertTrue(any("morning setup" in t or "daily check" in t for t in pill_texts))

        sessions = [
            {"id": "s1", "title": "Python bug fix", "message_count": 4, "last_at": 1700000100.0},
            {"id": "s2", "title": "Weekend shopping list", "message_count": 2, "last_at": 1700000000.0},
        ]
        self.window.set_chat_history(sessions)
        self.window._history_search.setText("shopping")
        cards = [
            self.window._history_list_layout.itemAt(i).widget()
            for i in range(self.window._history_list_layout.count() - 1)
            if self.window._history_list_layout.itemAt(i).widget() is not None
        ]
        self.assertEqual(len(cards), 1)

        collected = self.window._collect_settings_values()["features"]
        for key in ("idle_memory_unload", "offline_math", "clipboard_ai", "doc_auto_extract", "smart_alerts"):
            self.assertIn(key, collected)

    def test_bubble_copy_button_and_input_prompt_history(self):
        # 1. Assistant bubble Copy button writes full text to clipboard
        self.window.begin_assistant()
        self.window.on_finished("Hello from **Hero**!")
        bubble = self.window._bubbles[-1]
        self.assertIsNotNone(bubble._copy_btn)
        bubble._copy_btn.click()
        self.assertEqual(self.app.clipboard().text(), "Hello from **Hero**!")

        # 2. InputEdit Up/Down cycles through previously sent prompts
        self.window.set_draft_text("first command")
        self.window._submit()
        self.window.set_draft_text("second command")
        self.window._submit()
        self.assertEqual(self.window.draft_text(), "")
        QTest.keyClick(self.window._input, Qt.Key.Key_Up)
        self.assertEqual(self.window.draft_text(), "second command")
        QTest.keyClick(self.window._input, Qt.Key.Key_Up)
        self.assertEqual(self.window.draft_text(), "first command")
        QTest.keyClick(self.window._input, Qt.Key.Key_Down)
        self.assertEqual(self.window.draft_text(), "second command")
        QTest.keyClick(self.window._input, Qt.Key.Key_Down)
        self.assertEqual(self.window.draft_text(), "")


if __name__ == "__main__":
    unittest.main()
