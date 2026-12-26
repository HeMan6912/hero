"""Offline mouse/key automation regressions: every native API is mocked.

No real cursor movement, clicks, keystrokes, screenshots or network calls.
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from tools import mouse_actions as mouse
from tools.tool_registry import ToolContext


class MouseActionTests(unittest.TestCase):
    def setUp(self):
        self.gui = Mock(spec=["GetForegroundWindow", "GetClassName", "GetWindowText"])
        self.gui.GetForegroundWindow.return_value = 999
        self.gui.GetClassName.return_value = "Notepad"
        self.gui.GetWindowText.return_value = "Notes - Notepad"
        self.process_api = Mock(spec=["GetWindowThreadProcessId"])
        self.process_api.GetWindowThreadProcessId.return_value = (7, 4321)
        self.process = Mock(spec=["name"])
        self.process.name.return_value = "notepad.exe"
        self.pag = Mock(spec=[
            "moveTo", "click", "doubleClick", "rightClick", "middleClick",
            "tripleClick", "dragTo", "mouseDown", "mouseUp", "keyDown", "keyUp",
            "scroll", "hscroll", "press", "hotkey", "position", "size",
        ])
        self.pag.position.return_value = (100, 200)
        self.confirm = AsyncMock(return_value=True)
        self.context = ToolContext(config=SimpleNamespace(), confirm=self.confirm, target_hwnd=999)
        self.screen = (0, 0, 1920, 1080)
        for item in (
            patch.object(mouse, "win32gui", self.gui),
            patch.object(mouse, "win32process", self.process_api),
            patch.object(mouse.psutil, "Process", return_value=self.process),
            patch.object(mouse, "pyautogui", self.pag),
            patch.object(mouse, "_virtual_screen", side_effect=lambda: self.screen),
        ):
            item.start()
            self.addCleanup(item.stop)

    def run_tool(self, coroutine):
        return asyncio.run(coroutine)

    def assert_no_input(self):
        for name in ("click", "doubleClick", "rightClick", "middleClick",
                     "tripleClick", "dragTo", "press", "hotkey", "scroll", "hscroll"):
            getattr(self.pag, name).assert_not_called()

    # ------------------------------------------------------------ no dialogs
    def test_click_sends_without_confirmation_and_reports_sent_not_verified(self):
        result = self.run_tool(mouse.mouse_click(self.context, "click", 500, 300))
        self.confirm.assert_not_awaited()
        self.assertNotIn("error", result)
        self.assertFalse(result["verified"])
        self.assertIn("not verified", result["final_reply"])
        self.pag.click.assert_called_once_with(500, 300, button="left")

    def test_click_works_without_confirmation_callback(self):
        self.context.confirm = None
        try:
            result = self.run_tool(mouse.mouse_click(self.context, "double_click", 10, 20))
        finally:
            self.context.confirm = self.confirm
        self.assertNotIn("error", result)
        self.pag.doubleClick.assert_called_once_with(10, 20, button="left")

    def test_drag_and_key_press_send_without_confirmation(self):
        self.confirm.return_value = False
        self.assertNotIn("error", self.run_tool(mouse.mouse_drag(self.context, 400, 400, 10, 10)))
        self.assertNotIn("error", self.run_tool(mouse.type_keys(self.context, "enter")))
        self.pag.dragTo.assert_called_once()
        self.pag.press.assert_called_once_with("enter")
        self.confirm.assert_not_awaited()

    def test_clear_text_selects_all_and_deletes(self):
        result = self.run_tool(mouse.clear_text(self.context))
        self.assertNotIn("error", result)
        self.pag.hotkey.assert_called_once_with("ctrl", "a")
        self.pag.press.assert_called_once_with("delete")
        self.confirm.assert_not_awaited()

    # ------------------------------------------------------------------- guards
    def test_restores_focus_to_back_window_when_hero_is_focused(self):
        self.gui.GetForegroundWindow.return_value = 111
        self.gui.GetWindowText.side_effect = lambda hwnd: "Hero" if hwnd == 111 else "Notes - Notepad"

        def pid_for(hwnd):
            if hwnd == 111:
                return (7, __import__("os").getpid())
            return (7, 4321)

        self.process_api.GetWindowThreadProcessId.side_effect = pid_for
        self.context.target_hwnd = 777

        def _focus(hwnd):
            self.gui.GetForegroundWindow.return_value = hwnd
            return True

        with patch.object(mouse, "_eligible_window", return_value=True), \
                patch.object(mouse, "_focus_window", side_effect=_focus):
            result = self.run_tool(mouse.mouse_click(self.context, "click", 5, 5))
        self.assertNotIn("error", result)
        self.confirm.assert_not_awaited()
        self.pag.click.assert_called_once_with(5, 5, button="left")
        self.gui.GetForegroundWindow.return_value = 999
        self.gui.GetWindowText.return_value = "Notes - Notepad"
        self.process_api.GetWindowThreadProcessId.return_value = (7, 4321)

    def test_refuses_hero_when_no_back_window_is_available(self):
        self.gui.GetForegroundWindow.return_value = 111
        self.gui.GetWindowText.return_value = "Hero"
        self.process_api.GetWindowThreadProcessId.return_value = (7, __import__("os").getpid())
        self.context.target_hwnd = None
        result = self.run_tool(mouse.mouse_click(self.context, "click", 5, 5))
        self.assertIn("error", result)
        self.assertIn("back window", result["error"].lower())
        self.confirm.assert_not_awaited()
        self.assert_no_input()
        self.gui.GetForegroundWindow.return_value = 999
        self.gui.GetWindowText.return_value = "Notes - Notepad"
        self.process_api.GetWindowThreadProcessId.return_value = (7, 4321)

    def test_terminal_hosts_and_classes_are_refused(self):
        for name in ("powershell.exe", "WindowsTerminal.exe", "cmd.exe", "bash.exe"):
            with self.subTest(name=name):
                self.process.name.return_value = name
                result = self.run_tool(mouse.type_keys(self.context, "enter"))
                self.assertIn("terminal", result["error"].lower())
                self.assert_no_input()
        self.process.name.return_value = "notepad.exe"
        self.gui.GetClassName.return_value = "ConsoleWindowClass"
        self.assertIn("terminal", self.run_tool(mouse.mouse_click(self.context))["error"].lower())
        self.assert_no_input()

    def test_unknown_process_fails_closed(self):
        with patch.object(mouse.psutil, "Process", side_effect=RuntimeError("gone")):
            result = self.run_tool(mouse.mouse_click(self.context, "click", 1, 2))
        self.assertIn("error", result)
        self.assert_no_input()

    def test_focus_change_during_action_sends_nothing(self):
        # Approved while Notepad is focused, then another window takes focus.
        self.gui.GetForegroundWindow.side_effect = [999, 999, 555]
        result = self.run_tool(mouse.mouse_click(self.context, "click", 30, 40))
        self.assertIn("error", result)
        self.pag.click.assert_not_called()

    def test_scroll_needs_no_dialog_but_still_guards_target(self):
        result = self.run_tool(mouse.mouse_scroll(self.context, 5, "down"))
        self.confirm.assert_not_awaited()
        self.assertNotIn("error", result)
        self.pag.scroll.assert_called_once_with(-5)
        self.process.name.return_value = "pwsh.exe"
        self.assertIn("terminal", self.run_tool(mouse.mouse_scroll(self.context))["error"].lower())

    # -------------------------------------------------------------- validation
    def test_scroll_amount_and_direction_are_bounded(self):
        for amount in (0, -3, 51, 100000):
            with self.subTest(amount=amount):
                self.assertIn("error", self.run_tool(mouse.mouse_scroll(self.context, amount)))
        self.assertIn("error", self.run_tool(mouse.mouse_scroll(self.context, 5, "sideways")))
        self.pag.scroll.assert_not_called()
        self.pag.hscroll.assert_not_called()

    def test_horizontal_scroll_uses_hscroll(self):
        self.run_tool(mouse.mouse_scroll(self.context, 3, "right"))
        self.pag.hscroll.assert_called_once_with(3)
        self.pag.scroll.assert_not_called()

    def test_named_keys_only_and_press_count_is_bounded(self):
        for key in ("win", "meta", "ctrl+alt+del", "a", ""):
            with self.subTest(key=key):
                self.assertIn("error", self.run_tool(mouse.type_keys(self.context, key)))
        for presses in (0, 21, 1000):
            self.assertIn("error", self.run_tool(mouse.type_keys(self.context, "tab", presses)))
        self.pag.press.assert_not_called()

    def test_type_keys_no_longer_accepts_literal_text(self):
        with self.assertRaises(TypeError):
            self.run_tool(mouse.type_keys(self.context, text="hello"))

    def test_unknown_click_action_and_button_are_rejected(self):
        self.assertIn("error", self.run_tool(mouse.mouse_click(self.context, "quadruple")))
        self.assertIn("error", self.run_tool(mouse.mouse_click(self.context, "click", 1, 2, "side")))
        self.assert_no_input()

    def test_coordinates_clamp_to_the_virtual_desktop(self):
        self.screen = (-1920, -200, 3840, 1280)
        self.run_tool(mouse.mouse_click(self.context, "click", 99999, -99999))
        self.pag.click.assert_called_once_with(1919, -200, button="left")

    # ------------------------------------------------------------ visual click
    def _capture(self, size=(1600, 450)):
        handle = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        handle.close()
        Image.new("RGB", size, (12, 12, 12)).save(handle.name)
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def test_visual_click_maps_image_pixels_onto_the_captured_desktop(self):
        path = self._capture()
        provider = SimpleNamespace(locate_on_screen=AsyncMock(
            return_value={"x": 800, "y": 225, "label": "Submit"}))
        self.context.gemini = provider
        self.screen = (-1920, 0, 3840, 1080)
        with patch.object(mouse, "capture_full_screen", return_value={"path": path}), \
                patch.object(mouse, "discard_capture") as discard:
            result = self.run_tool(mouse.click_object(self.context, "submit button"))
        self.assertNotIn("error", result)
        # 800/1600 across a 3840-wide desktop starting at -1920 → x = 0.
        self.pag.click.assert_called_once_with(0, 540, button="left")
        self.assertFalse(result["verified"])
        discard.assert_called_once_with(path)

    def test_visual_click_without_provider_is_honest_and_captures_nothing(self):
        with patch.object(mouse, "capture_full_screen") as capture:
            result = self.run_tool(mouse.click_object(self.context, "settings"))
        self.assertIn("Gemini", result["error"])
        capture.assert_not_called()
        self.assert_no_input()

    def test_visual_click_not_found_sends_nothing(self):
        path = self._capture()
        provider = SimpleNamespace(locate_on_screen=AsyncMock(return_value=None))
        self.context.gemini = provider
        with patch.object(mouse, "capture_full_screen", return_value={"path": path}), \
                patch.object(mouse, "discard_capture"):
            self.assertIn("not found", self.run_tool(mouse.click_object(self.context, "ghost"))["error"])
        self.confirm.assert_not_awaited()
        self.assert_no_input()

    def test_visual_click_sends_without_confirmation(self):
        path = self._capture()
        provider = SimpleNamespace(locate_on_screen=AsyncMock(
            return_value={"x": 10, "y": 10, "label": "Ok"}))
        self.context.gemini = provider
        self.screen = (-1920, 0, 3840, 1080)
        with patch.object(mouse, "capture_full_screen", return_value={"path": path}), \
                patch.object(mouse, "discard_capture"):
            result = self.run_tool(mouse.click_object(self.context, "ok"))
        self.assertNotIn("error", result)
        self.confirm.assert_not_awaited()
        self.pag.click.assert_called_once()
        self.assertFalse(result["verified"])

    def test_visual_click_discards_capture_even_when_provider_fails(self):
        path = self._capture()
        provider = SimpleNamespace(locate_on_screen=AsyncMock(side_effect=RuntimeError("offline")))
        self.context.gemini = provider
        with patch.object(mouse, "capture_full_screen", return_value={"path": path}), \
                patch.object(mouse, "discard_capture") as discard:
            result = self.run_tool(mouse.click_object(self.context, "submit"))
        self.assertIn("error", result)
        discard.assert_called_once_with(path)
        self.assert_no_input()

    def test_terminal_hosts_allowed_when_safety_guards_off(self):
        from core.config_manager import FeaturesConfig

        self.process.name.return_value = "WindowsTerminal.exe"
        self.gui.GetClassName.return_value = "ConsoleWindowClass"
        self.context.features = FeaturesConfig(safety_guards=False)
        res = self.run_tool(mouse.mouse_click(self.context, "click", 50, 60))
        self.assertNotIn("error", res)
        self.pag.click.assert_called_once_with(50, 60, button="left")
        self.context.features = FeaturesConfig(safety_guards=True)
        self.assertIn("terminal", self.run_tool(mouse.mouse_click(self.context, "click", 50, 60))["error"])

    def test_visual_click_prefers_locate_precise_when_available(self):
        path = self._capture(size=(1920, 1080))
        provider = SimpleNamespace(
            locate_precise=AsyncMock(return_value={"x": 1055, "y": 475, "label": "Save Button"}),
            locate_on_screen=AsyncMock(),
        )
        self.context.gemini = provider
        self.screen = (0, 0, 1920, 1080)
        with patch.object(mouse, "capture_full_screen", return_value={"path": path}), \
                patch.object(mouse, "discard_capture"):
            result = self.run_tool(mouse.click_object(self.context, "save button"))
        self.assertNotIn("error", result)
        provider.locate_precise.assert_awaited_once()
        provider.locate_on_screen.assert_not_awaited()
        self.pag.click.assert_called_once_with(1055, 475, button="left")

    def test_uia_click_works_offline_without_gemini_key(self):
        self.context.gemini = None
        self.screen = (0, 0, 1920, 1080)
        uia_hit = {
            "x": 420,
            "y": 160,
            "rect": (400, 145, 40, 30),
            "type": "Button",
            "label": "Save",
            "score": 110,
            "source": "uia",
        }
        with patch.object(mouse, "uia_find_element", return_value=uia_hit) as uia_fn, \
                patch.object(mouse, "capture_full_screen") as cap_fn:
            result = self.run_tool(mouse.click_object(self.context, "Save button"))
        self.assertNotIn("error", result)
        self.assertEqual(result.get("source"), "uia")
        uia_fn.assert_called_once()
        cap_fn.assert_not_called()
        self.pag.click.assert_called_once_with(420, 160, button="left")


if __name__ == "__main__":
    unittest.main()