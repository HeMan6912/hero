"""Offline action/safety tests. Never modify the real desktop or radio state."""
from __future__ import annotations
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from core.config_manager import ConfigModel
from tools import create_registry
from tools import system_actions as actions
from tools.tool_registry import ToolContext
from tools.vision_tools import capture_screen


class NativeCommands(unittest.TestCase):
    def setUp(self):
        self.context = ToolContext(ConfigModel().tools, target_hwnd=321)

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_explicit_on_not_toggle(self):
        with patch.object(actions, "_radio_command", return_value={"verified": True}) as command:
            self.run_async(actions.control_system(self.context, "bluetooth_on"))
            command.assert_called_once_with("bluetooth", "on")

    def test_explicit_off_not_toggle(self):
        with patch.object(actions, "_radio_command", return_value={"verified": True}) as command:
            self.run_async(actions.control_system(self.context, "wifi_off"))
            command.assert_called_once_with("wifi", "off")

    def test_on_idempotent(self):
        with patch.object(actions, "_run_helper", return_value=({"previous": "on", "desired": "on", "current": "on", "changed": "false"}, 0)):
            result = actions._radio_command("bluetooth", "on")
        self.assertTrue(result["verified"])
        self.assertFalse(result["changed"])
        self.assertIn("already on", result["final_reply"])

    def test_allowed_is_not_success(self):
        with patch.object(actions, "_run_helper", return_value=({"previous": "off", "desired": "on", "current": "off", "access": "allowed"}, 0)):
            result = actions._radio_command("bluetooth", "on")
        self.assertIn("error", result)
        self.assertFalse(result["verified"])
        self.assertNotIn("now on", result["final_reply"])

    def test_radio_denied(self):
        with patch.object(actions, "_run_helper", return_value=({"current": "off", "desired": "on", "access": "denied_by_user"}, 3)):
            result = actions._radio_command("bluetooth", "on")
        self.assertIn("denied", result["final_reply"])

    def test_radio_missing(self):
        with patch.object(actions, "_run_helper", return_value=({"error": "not_found"}, 2)):
            self.assertIn("missing", actions._radio_command("bluetooth", "on")["error"])

    def test_volume_readback_mismatch(self):
        data = {"previous": "20", "current": "20", "muted": "false", "previous_muted": "false"}
        with patch.object(actions, "_run_helper", return_value=(data, 0)):
            self.assertIn("error", actions._volume_command("set", 40))

    def test_mute_readback_mismatch(self):
        data = {"previous": "20", "current": "20", "muted": "false", "previous_muted": "false"}
        with patch.object(actions, "_run_helper", return_value=(data, 0)):
            self.assertIn("error", actions._volume_command("mute", None))

    def test_volume_verified(self):
        data = {"previous": "20", "current": "30", "muted": "false", "previous_muted": "false"}
        with patch.object(actions, "_run_helper", return_value=(data, 0)):
            self.assertTrue(actions._volume_command("up", 10)["verified"])

    def test_invalid_value_no_mutation(self):
        with patch.object(actions, "_run_helper") as helper:
            for value in (-1, 101, True, "40"):
                self.assertIn("error", self.run_async(actions.control_system(self.context, "set_volume", value)))
            helper.assert_not_called()

    def test_power_confirmation_cannot_be_disabled(self):
        self.context.config.confirm_mutating_commands = False
        with patch.object(actions.subprocess, "run") as run:
            result = self.run_async(actions.control_system(self.context, "shutdown"))
        self.assertTrue(result["declined"])
        run.assert_not_called()

    def test_power_denial(self):
        self.context.confirm = AsyncMock(return_value=False)
        with patch.object(actions.subprocess, "run") as run:
            self.assertTrue(self.run_async(actions.control_system(self.context, "restart"))["declined"])
        run.assert_not_called()

    def test_saved_window_not_hud_foreground(self):
        with patch.object(actions, "_eligible_window", return_value=True), patch.object(actions.win32gui, "GetForegroundWindow", return_value=999) as foreground:
            self.assertEqual(actions._target_window(self.context, ""), (321, None))
        foreground.assert_not_called()

    def test_no_target_no_keys(self):
        with patch.object(actions, "_eligible_window", return_value=False), patch.object(actions.pyautogui, "hotkey") as keys:
            result = self.run_async(actions.control_window(self.context, "next_tab"))
        self.assertIn("error", result)
        keys.assert_not_called()

    def test_focus_failure_no_keys(self):
        with patch.object(actions, "_focus_window", return_value=False), patch.object(actions.pyautogui, "hotkey") as keys:
            self.assertIn("error", actions._send_keys(321, ("ctrl", "tab"), "next_tab"))
        keys.assert_not_called()

    def test_focus_race_no_keys(self):
        with patch.object(actions, "_focus_window", return_value=True), patch.object(actions.win32gui, "GetForegroundWindow", return_value=999), patch.object(actions.pyautogui, "hotkey") as keys:
            self.assertIn("error", actions._send_keys(321, ("ctrl", "tab"), "next_tab"))
        keys.assert_not_called()

    def test_shortcut_does_not_claim_app_success(self):
        with patch.object(actions, "_focus_window", return_value=True), patch.object(actions.win32gui, "GetForegroundWindow", return_value=321), patch.object(actions.win32gui, "GetWindowText", return_value="Test Browser"), patch.object(actions.pyautogui, "hotkey") as keys:
            result = actions._send_keys(321, ("ctrl", "tab"), "next_tab")
        keys.assert_called_once_with("ctrl", "tab")
        self.assertTrue(result["target_verified"])
        self.assertFalse(result["verified"])
        self.assertIn("not verified", result["final_reply"])

    def test_ambiguous_window_not_arbitrary(self):
        windows = [{"hwnd": 11, "title": "A - Chrome", "process": "chrome.exe"}, {"hwnd": 12, "title": "B - Chrome", "process": "chrome.exe"}]
        with patch.object(actions, "_list_windows", return_value=windows):
            hwnd, error = actions._target_window(self.context, "chrome")
        self.assertIsNone(hwnd)
        self.assertIn("More than one", error)

    def test_target_update_after_focus(self):
        self.context.set_target = Mock()
        with patch.object(actions, "_target_window", return_value=(777, None)), patch.object(actions, "_apply_window_action", return_value={"verified": True}):
            self.run_async(actions.control_window(self.context, "focus", "editor"))
        self.context.set_target.assert_called_once_with(777)

    def test_invalid_tab_no_keys(self):
        with patch.object(actions, "_target_window", return_value=(321, None)), patch.object(actions, "_send_keys") as keys:
            self.assertIn("error", self.run_async(actions.control_window(self.context, "go_to_tab", value=10)))
        keys.assert_not_called()

    def test_brightness_readback_mismatch(self):
        with patch.object(actions, "_read_brightness", side_effect=[20, 20]), patch.object(actions.subprocess, "run", return_value=Mock(returncode=0)):
            self.assertIn("error", actions._brightness_command("set_brightness", 60))

    def test_night_light_only_opens_settings(self):
        with patch.object(actions.os, "startfile") as start:
            result = self.run_async(actions.open_item(self.context, "night light"))
        start.assert_called_once_with("ms-settings:nightlight")
        self.assertIn("was not changed", result["final_reply"])

    def test_open_script_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.cmd"
            path.write_text("exit", encoding="utf-8")
            with patch.object(actions.os, "startfile") as start:
                self.assertIn("error", self.run_async(actions.open_item(self.context, str(path))))
            start.assert_not_called()

    def test_web_query_is_encoded(self):
        with patch.object(actions.os, "startfile") as start:
            self.run_async(actions.web_search(self.context, "a & b", "youtube"))
        self.assertEqual(start.call_args.args[0], "https://www.youtube.com/results?search_query=a+%26+b")

    def test_capture_missing_target_no_screenshot(self):
        result = self.run_async(capture_screen(ToolContext(ConfigModel().tools), "active_window"))
        self.assertIn("error", result)

    def test_missing_window_instruction_uses_hero_name(self):
        with patch.object(actions, "_eligible_window", return_value=False):
            _, error = actions._target_window(self.context, "")
        self.assertIn("summon Hero", error)

    def test_power_confirmation_uses_hero_name(self):
        self.context.confirm = AsyncMock(return_value=False)
        self.run_async(actions.control_system(self.context, "restart"))
        self.assertIn("Hero wants", self.context.confirm.await_args.args[1])

    def test_optional_ollama_is_lazy_and_does_not_parse_proxies_on_startup(self):
        from core.config_manager import OllamaConfig
        from core.ollama_client import OllamaClient
        client = OllamaClient(OllamaConfig(enabled=False))
        self.assertIsNone(client._client)

    def test_registry_rejects_before_handler(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry, index = create_registry(ConfigModel(), Path(tmp))
            try:
                for args in ({"action": "set_volume", "value": True}, {"action": "set_volume", "value": 101}, {"action": "invented"}, {"action": "mute", "extra": "x"}):
                    self.assertIn("error", self.run_async(registry.execute("control_system", args, self.context)))
                schemas = {s.name: s for s in registry.gemini_declarations()}
                self.assertEqual(schemas["control_system"].parameters.properties["value"].maximum, 100)
            finally:
                index.stop()

    def test_any_settings_uri_software_controls_and_uwp_apps_launch(self):
        # 1. Arbitrary ms-settings URIs and Settings pages work without allowlist rejection.
        for target, expected in (
            ("ms-settings:developers", "ms-settings:developers"),
            ("ms-settings:privacy-microphone", "ms-settings:privacy-microphone"),
            ("developer settings", "ms-settings:developers"),
            ("startup apps", "ms-settings:startupapps"),
            ("wallpaper settings", "ms-settings:personalization-background"),
            ("windows security", "windowsdefender:"),
            ("device manager", "devmgmt.msc"),
            ("disk management", "diskmgmt.msc"),
            ("services", "services.msc"),
            ("registry editor", "regedit.exe"),
            ("sound control panel", "mmsys.cpl"),
            ("firewall", "wf.msc"),
        ):
            with self.subTest(target=target), patch.object(actions.os, "startfile") as start:
                res = self.run_async(actions.open_item(self.context, target))
            self.assertNotIn("error", res)
            start.assert_called_once_with(expected)

        # 2. Multi-arg software control specs use Popen cleanly.
        with patch.object(actions.subprocess, "Popen") as popen:
            res_env = self.run_async(actions.open_item(self.context, "environment variables"))
        self.assertNotIn("error", res_env)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0][0], "rundll32.exe")

        # 3. Synthesized settings topic falls back to ms-settings: if specific slug fails.
        with patch.object(actions.os, "startfile", side_effect=[OSError("bad uri"), None]) as start:
            res_fb = self.run_async(actions.open_item(self.context, "exotic topic settings"))
        self.assertNotIn("error", res_fb)
        self.assertEqual(start.call_args_list[0].args[0], "ms-settings:exotic-topic")
        self.assertEqual(start.call_args_list[1].args[0], "ms-settings:")

        # 4. launch_application resolves software controls and Store/UWP Start Apps.
        with patch.object(actions.os, "startfile") as start:
            r_ctrl = self.run_async(actions.launch_application(self.context, "device manager"))
        self.assertEqual(r_ctrl["resolved_path"], "devmgmt.msc")
        start.assert_called_once_with("devmgmt.msc")

        with (
            patch.object(actions, "_start_menu_dirs", return_value=[]),
            patch.object(actions.shutil, "which", return_value=None),
            patch.object(actions.winreg, "OpenKey", side_effect=OSError),
            patch.object(actions, "_get_start_apps", return_value={"sound recorder": "Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe!App"}),
            patch.object(actions.os, "startfile") as start,
        ):
            r_uwp = self.run_async(actions.launch_application(self.context, "sound recorder"))
        self.assertEqual(
            r_uwp["resolved_path"],
            r"shell:AppsFolder\Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe!App",
        )
        start.assert_called_once_with(r"shell:AppsFolder\Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe!App")


if __name__ == "__main__":
    unittest.main(verbosity=2)
