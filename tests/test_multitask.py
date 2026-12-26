"""Tests for multi-tasking, chained command execution, and camera/whatsapp tools."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.events import ToolCall
from core.local_commands import match_local_sequence, match_multitask_action
from tools import create_registry
from tools.multitask_tools import camera_action, whatsapp_action
from tools.tool_registry import ToolContext
from core.config_manager import ConfigModel


class MultitaskTests(unittest.IsolatedAsyncioTestCase):
    def test_camera_sequence_decomposition(self):
        text = "open camera , take phto ,open the photo ."
        calls = match_local_sequence(text)
        self.assertIsNotNone(calls)
        self.assertEqual(len(calls), 3)

        self.assertEqual(calls[0].name, "camera_action")
        self.assertEqual(calls[0].args, {"action": "open"})

        self.assertEqual(calls[1].name, "camera_action")
        self.assertEqual(calls[1].args, {"action": "take_photo"})

        self.assertEqual(calls[2].name, "camera_action")
        self.assertEqual(calls[2].args, {"action": "open_latest"})

    def test_camera_conjunction_sequence(self):
        text = "open camera then take photo and open the photo"
        calls = match_local_sequence(text)
        self.assertIsNotNone(calls)
        self.assertEqual(len(calls), 3)
        self.assertEqual([c.args["action"] for c in calls], ["open", "take_photo", "open_latest"])

    def test_whatsapp_sequence_decomposition(self):
        text = "open whats app , send hi to a recent chat i mesaged"
        calls = match_local_sequence(text)
        self.assertIsNotNone(calls)
        self.assertEqual(len(calls), 2)

        self.assertEqual(calls[0].name, "whatsapp_action")
        self.assertEqual(calls[0].args, {"action": "open"})

        self.assertEqual(calls[1].name, "whatsapp_action")
        self.assertEqual(calls[1].args, {"action": "send_recent", "message": "hi"})

    def test_whatsapp_custom_message(self):
        text = "open whatsapp, send good morning to a recent chat"
        calls = match_local_sequence(text)
        self.assertIsNotNone(calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].args, {"action": "send_recent", "message": "good morning"})

    def test_single_commands_do_not_produce_sequences(self):
        self.assertIsNone(match_local_sequence("open camera"))
        self.assertIsNone(match_local_sequence("take photo"))
        self.assertIsNone(match_local_sequence("open whatsapp"))

    def test_standalone_multitask_actions(self):
        self.assertEqual(match_multitask_action("open camera"), ToolCall("camera_action", {"action": "open"}))
        self.assertEqual(match_multitask_action("take phto"), ToolCall("camera_action", {"action": "take_photo"}))
        self.assertEqual(match_multitask_action("open the photo"), ToolCall("camera_action", {"action": "open_latest"}))
        self.assertEqual(match_multitask_action("open whats app"), ToolCall("whatsapp_action", {"action": "open"}))

    def test_registry_contains_new_tools(self):
        cfg = ConfigModel()
        from pathlib import Path
        registry, _ = create_registry(cfg, Path("."))
        self.assertIn("camera_action", registry.names)
        self.assertIn("whatsapp_action", registry.names)

    async def test_router_executes_multitask_sequence_end_to_end(self):
        from core.ai_router import AIRouter
        from core.config_manager import ConfigModel

        cfg = ConfigModel()
        registry = Mock()
        registry.execute = AsyncMock(side_effect=[
            {"ok": True, "action": "open", "final_reply": "Opened Camera."},
            {"ok": True, "action": "take_photo", "final_reply": "Captured photo: test.jpg."},
            {"ok": True, "action": "open_latest", "final_reply": "Opened latest photo: test.jpg."},
        ])
        memory = Mock()
        memory.recall = AsyncMock(return_value=[])
        memory.schedule_exchange = Mock()

        router = AIRouter(cfg, registry, memory)
        finals = []
        router.finished.connect(finals.append)

        await router.send("open camera , take phto ,open the photo .")

        self.assertEqual(registry.execute.await_count, 3)
        self.assertEqual(len(finals), 1)
        self.assertIn("Opened Camera.", finals[0])
        self.assertIn("Captured photo: test.jpg.", finals[0])
        self.assertIn("Opened latest photo: test.jpg.", finals[0])


class ChainStopTests(unittest.IsolatedAsyncioTestCase):
    def _router(self, results):
        from core.ai_router import AIRouter

        cfg = ConfigModel()
        registry = Mock()
        registry.execute = AsyncMock(side_effect=results)
        memory = Mock()
        memory.recall = AsyncMock(return_value=[])
        memory.schedule_exchange = Mock()
        router = AIRouter(cfg, registry, memory)
        finals = []
        router.finished.connect(finals.append)
        return router, registry, finals

    async def test_chain_stops_on_first_error_and_skips_the_rest(self):
        router, registry, finals = self._router([
            {"ok": True, "final_reply": "Opened Camera."},
            {"error": "No shutter key was sent.", "final_reply": "No shutter key was sent."},
            {"ok": True, "final_reply": "Opened latest photo: old.jpg."},
        ])
        await router.send("open camera, take photo, open the photo")
        self.assertEqual(registry.execute.await_count, 2)
        self.assertEqual(len(finals), 1)
        self.assertIn("Opened Camera.", finals[0])
        self.assertIn("Stopped at step 2", finals[0])
        self.assertIn("1 later step(s) were skipped", finals[0])
        self.assertNotIn("old.jpg", finals[0])

    async def test_denied_confirmation_stops_the_chain(self):
        router, registry, finals = self._router([
            {"ok": True, "final_reply": "Opened WhatsApp."},
            {"error": "WhatsApp message cancelled. Nothing was typed or sent.",
             "final_reply": "WhatsApp message cancelled. Nothing was typed or sent.",
             "cancelled": True},
        ])
        await router.send("open whatsapp, send hi to a recent chat")
        self.assertEqual(registry.execute.await_count, 2)
        self.assertIn("Stopped at step 2", finals[0])
        self.assertIn("No later steps remained", finals[0])

    async def test_successful_chain_reports_numbered_steps(self):
        router, registry, finals = self._router([
            {"ok": True, "final_reply": "Opened Camera."},
            {"ok": True, "verified": True, "final_reply": "Captured photo: test.jpg."},
            {"ok": True, "final_reply": "Opened latest photo: test.jpg."},
        ])
        await router.send("open camera then take photo and open the photo")
        self.assertEqual(registry.execute.await_count, 3)
        self.assertIn("1. Opened Camera.", finals[0])
        self.assertIn("2. Captured photo: test.jpg.", finals[0])
        self.assertIn("3. Opened latest photo: test.jpg.", finals[0])


class MultitaskSafetyTests(unittest.IsolatedAsyncioTestCase):
    """Camera/WhatsApp tools: guarded targets, confirmation, honest results.

    Every native API is mocked; no real window, keystroke or file is touched
    except inside a temporary Camera Roll directory.
    """

    def setUp(self):
        from contextlib import ExitStack
        from tools import multitask_tools as mt

        self.mt = mt
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.roll = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.confirm = AsyncMock(return_value=True)
        self.context = ToolContext(config=SimpleNamespace(), confirm=self.confirm)
        self.pag = Mock(spec=["press", "click"])
        self.user32 = SimpleNamespace(
            SendInput=Mock(side_effect=lambda count, events, size: count),
            GetAsyncKeyState=Mock(return_value=0),
        )
        for item in (
            patch.object(mt, "find_camera_window", return_value=None),
            patch.object(mt, "find_whatsapp_window", return_value=None),
            patch.object(mt, "_launch_and_wait", AsyncMock(return_value=None)),
            patch.object(mt, "_focus_window", return_value=True),
            patch.object(mt, "_foreground_guard", return_value=(1, "App")),
            patch.object(mt, "_ensure_dpi_aware"),
            patch.object(mt, "get_camera_roll_dir", return_value=self.roll),
            patch.object(mt, "pyautogui", self.pag),
            patch.object(mt, "_native_api", return_value=self.user32),
            patch.object(mt.os, "startfile"),
            patch.object(mt.webbrowser, "open", return_value=True),
            patch.object(mt.win32gui, "GetWindowRect", return_value=(0, 0, 1000, 800)),
            patch.object(mt.asyncio, "sleep", AsyncMock()),
        ):
            self.stack.enter_context(item)

    # ------------------------------------------------------------------ camera
    async def test_take_photo_without_camera_sends_nothing(self):
        result = await self.mt.camera_action(self.context, "take_photo")
        self.assertIn("error", result)
        self.assertIn("No shutter key was sent", result["error"])
        self.pag.press.assert_not_called()

    async def test_take_photo_requires_camera_focus(self):
        self.mt.find_camera_window.return_value = 555
        self.mt._focus_window.return_value = False
        result = await self.mt.camera_action(self.context, "take_photo")
        self.assertIn("error", result)
        self.pag.press.assert_not_called()

    async def test_guard_failure_sends_no_shutter(self):
        from tools.mouse_actions import _GuardError

        self.mt.find_camera_window.return_value = 555
        self.mt._foreground_guard.side_effect = _GuardError("Focus changed. No input was sent.")
        result = await self.mt.camera_action(self.context, "take_photo")
        self.assertIn("error", result)
        self.pag.press.assert_not_called()

    async def test_new_camera_roll_file_is_the_only_verification(self):
        self.mt.find_camera_window.return_value = 555
        (self.roll / "old.jpg").write_bytes(b"old")

        def shutter(key):
            (self.roll / "new.jpg").write_bytes(b"new")

        self.pag.press.side_effect = shutter
        result = await self.mt.camera_action(self.context, "take_photo")
        self.assertTrue(result["verified"])
        self.assertTrue(result["file"].endswith("new.jpg"))
        self.assertEqual(result["final_reply"], "Captured photo: new.jpg.")
        self.pag.press.assert_called_once_with("space")

    async def test_no_new_photo_is_reported_as_unverified(self):
        self.mt.find_camera_window.return_value = 555
        result = await self.mt.camera_action(self.context, "take_photo")
        self.assertNotIn("error", result)
        self.assertFalse(result["verified"])
        self.assertIn("not verified", result["final_reply"])
        self.pag.press.assert_called_once_with("space")

    async def test_open_reports_failure_when_camera_never_appears(self):
        result = await self.mt.camera_action(self.context, "open")
        self.assertIn("error", result)
        self.assertNotIn("Opened Windows Camera", result["final_reply"])

    async def test_capture_and_view_stops_when_capture_fails(self):
        result = await self.mt.camera_action(self.context, "capture_and_view")
        self.assertIn("error", result)
        self.mt.os.startfile.assert_not_called()

    async def test_capture_and_view_flags_possible_older_photo(self):
        self.mt.find_camera_window.return_value = 555
        (self.roll / "old.jpg").write_bytes(b"old")
        result = await self.mt.camera_action(self.context, "capture_and_view")
        self.assertNotIn("error", result)
        self.assertFalse(result["verified"])
        self.assertIn("may be an older one", result["final_reply"])

    # ---------------------------------------------------------------- whatsapp
    async def test_send_requires_confirmation_and_reports_unverified(self):
        self.mt.find_whatsapp_window.return_value = 777
        result = await self.mt.whatsapp_action(self.context, "send_recent", "hello")
        self.confirm.assert_awaited_once()
        title, message = self.confirm.await_args.args
        self.assertIn("Hero", title)
        self.assertIn("hello", message)
        self.assertIn("Enter", message)
        self.assertNotIn("error", result)
        self.assertFalse(result["verified"])
        self.assertIn("delivery is not verified", result["final_reply"])
        self.pag.press.assert_called_once_with("enter")
        self.assertTrue(self.user32.SendInput.called)

    async def test_denied_or_missing_confirmation_sends_nothing(self):
        for confirm in (AsyncMock(return_value=False), None):
            with self.subTest(confirm=confirm):
                self.pag.reset_mock()
                self.user32.SendInput.reset_mock()
                self.context.confirm = confirm
                self.mt.find_whatsapp_window.return_value = 777
                result = await self.mt.whatsapp_action(self.context, "send_recent", "hello")
                self.assertIn("error", result)
                self.pag.press.assert_not_called()
                self.pag.click.assert_not_called()
                self.user32.SendInput.assert_not_called()
        self.context.confirm = self.confirm

    async def test_focus_change_after_approval_sends_nothing(self):
        from tools.mouse_actions import _GuardError

        self.mt.find_whatsapp_window.return_value = 777
        self.mt._foreground_guard.side_effect = _GuardError("Focus changed. No input was sent.")
        result = await self.mt.whatsapp_action(self.context, "send_recent", "hello")
        self.assertIn("error", result)
        self.user32.SendInput.assert_not_called()
        self.pag.press.assert_not_called()

    async def test_unicode_message_uses_sendinput_batches(self):
        self.mt.find_whatsapp_window.return_value = 777
        text = "héllo 🌟"
        result = await self.mt.whatsapp_action(self.context, "send_recent", text)
        self.assertNotIn("error", result)
        units = len(text.encode("utf-16-le")) // 2
        total_events = sum(call.args[0] for call in self.user32.SendInput.call_args_list)
        self.assertEqual(total_events, units * 2)
        self.pag.press.assert_called_once_with("enter")

    async def test_partial_send_stops_before_enter(self):
        self.mt.find_whatsapp_window.return_value = 777
        self.user32.SendInput.side_effect = [16, 5]  # second batch only partly accepted
        result = await self.mt.whatsapp_action(self.context, "send_recent", "abcdefghijklmnop")
        self.assertIn("error", result)
        self.assertTrue(result["partial"])
        self.assertEqual(result["characters_sent"], 8)
        self.assertIn("Enter was not pressed", result["error"])
        self.pag.press.assert_not_called()

    async def test_missing_app_opens_web_and_types_nothing(self):
        result = await self.mt.whatsapp_action(self.context, "send_recent", "hello")
        self.assertEqual(result["status"], "opened_only")
        self.assertIn("Nothing was typed or sent", result["final_reply"])
        self.mt.webbrowser.open.assert_called_once_with("https://web.whatsapp.com")
        self.pag.press.assert_not_called()
        self.user32.SendInput.assert_not_called()

    async def test_empty_and_overlong_messages_rejected_before_dialog(self):
        for text in ("", "   ", "x" * 2001):
            with self.subTest(length=len(text)):
                result = await self.mt.whatsapp_action(self.context, "send_recent", text)
                self.assertIn("error", result)
        self.confirm.assert_not_awaited()


class WindowFinderTests(unittest.TestCase):
    def _finder(self, windows):
        from tools import multitask_tools as mt

        gui = Mock(spec=["EnumWindows", "IsWindowVisible", "GetWindowText"])
        gui.IsWindowVisible.return_value = True
        gui.GetWindowText.side_effect = lambda hwnd: windows[hwnd][0]
        gui.EnumWindows.side_effect = lambda cb, _: [cb(hwnd, None) for hwnd in windows]
        process_api = Mock(spec=["GetWindowThreadProcessId"])
        process_api.GetWindowThreadProcessId.side_effect = lambda hwnd: (0, windows[hwnd][1])
        names = {100: "chrome.exe", 200: "WindowsCamera.exe",
                 300: "unknown.exe", 400: "notepad.exe"}
        with patch.object(mt, "win32gui", gui), \
             patch.object(mt, "win32process", process_api), \
             patch.object(mt.psutil, "Process",
                          side_effect=lambda pid: SimpleNamespace(name=names[pid])):
            return mt.find_camera_window()

    def test_app_process_wins_over_browser_title_mention(self):
        windows = {
            10: ("Camera settings - Google Chrome", 100),
            20: ("Camera", 200),
        }
        self.assertEqual(self._finder(windows), 20)

    def test_exact_title_fallback_only(self):
        windows = {
            30: ("Camera", 300),
            40: ("My camera notes - Notepad", 400),
        }
        self.assertEqual(self._finder(windows), 30)
        self.assertEqual(self._finder({40: ("My camera notes - Notepad", 400)}), None)


class ExpandedMultitaskTests(unittest.TestCase):
    def test_screenshot_and_ai_mode_or_copy(self):
        c_copy = match_multitask_action("take screenshot and copy")
        self.assertEqual(
            c_copy,
            ToolCall("capture_screen", {"target": "full_screen", "copy_to_clipboard": True}),
        )

        seq = match_local_sequence("take a screen shot and search that on ai mode")
        self.assertIsNotNone(seq)
        self.assertEqual(len(seq), 2)
        self.assertEqual(seq[0], ToolCall("capture_screen", {"target": "full_screen", "copy_to_clipboard": True}))
        self.assertEqual(seq[1], ToolCall("open_item", {"target": "https://www.google.com/search?udm=50&aep=11"}))

    def test_split_screen_and_app_chains(self):
        split = match_local_sequence("hey hero, split screen chrome and vscode please")
        self.assertEqual(
            split,
            [
                ToolCall("launch_application", {"app_name": "chrome"}),
                ToolCall("control_window", {"action": "snap_left", "target": "chrome"}),
                ToolCall("launch_application", {"app_name": "vscode"}),
                ToolCall("control_window", {"action": "snap_right", "target": "vscode"}),
            ],
        )

        app_max = match_local_sequence("open chrome and maximize")
        self.assertEqual(
            app_max,
            [
                ToolCall("launch_application", {"app_name": "chrome"}),
                ToolCall("control_window", {"action": "maximize", "target": "chrome"}),
            ],
        )

        app_term = match_local_sequence("open vscode then toggle terminal")
        self.assertEqual(
            app_term,
            [
                ToolCall("launch_application", {"app_name": "vscode"}),
                ToolCall("send_shortcut", {"action": "toggle_terminal", "target": "vscode"}),
            ],
        )

    def test_comet_multi_site_and_presets(self):
        comet = match_local_sequence("open youtube and github in comet")
        self.assertEqual(
            comet,
            [
                ToolCall("open_item", {"target": "youtube", "browser": "comet"}),
                ToolCall("open_item", {"target": "github", "browser": "comet"}),
            ],
        )

        coding = match_local_sequence("coding mode")
        self.assertEqual([c.name for c in coding], ["launch_application", "launch_application", "optimize_system"])

        study = match_local_sequence("study mode")
        self.assertEqual([c.name for c in study], ["control_system", "launch_application", "timer_reminder"])

        focus = match_local_sequence("focus mode")
        self.assertEqual(
            focus,
            [
                ToolCall("control_system", {"action": "mute"}),
                ToolCall("control_window", {"action": "minimize_all"}),
            ],
        )

        brief = match_local_sequence("morning briefing")
        self.assertEqual([c.name for c in brief], ["get_weather", "get_pc_diagnostics", "network_diagnostics"])

    def test_general_multitask_chains_and_contradiction_guards(self):
        audio = match_local_sequence("unmute, set volume to 60, play music")
        self.assertEqual(
            audio,
            [
                ToolCall("control_system", {"action": "unmute"}),
                ToolCall("control_system", {"action": "set_volume", "value": 60}),
                ToolCall("play_music", {"song_name": ""}),
            ],
        )

        net = match_local_sequence("clean ram then check internet")
        self.assertEqual(
            net,
            [
                ToolCall("optimize_system", {"action": "clean_ram"}),
                ToolCall("network_diagnostics", {}),
            ],
        )

        bt_open = match_local_sequence("turn on bluetooth and open settings")
        self.assertEqual(
            bt_open,
            [
                ToolCall("control_system", {"action": "bluetooth_on"}),
                ToolCall("open_item", {"target": "settings"}),
            ],
        )

        for rejected in (
            "maximize and minimize",
            "bluetooth on and bluetooth off",
            "don't mute and open chrome",
            "copy; paste",
        ):
            with self.subTest(text=rejected):
                self.assertIsNone(match_local_sequence(rejected))


class VisualScreenDownloadMultitaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_screen_image_download_sequences_and_open_latest(self):
        from core.local_commands import match_local_command
        from tools.advanced_controls import manage_files

        seq1 = match_local_sequence("download the red sunset image on the right side of the screen and open it")
        self.assertIsNotNone(seq1)
        self.assertEqual(len(seq1), 1)
        self.assertEqual(seq1[0].name, "save_screen_image")
        self.assertTrue(seq1[0].args["open_after"])
        self.assertIn("red sunset image on the right", seq1[0].args["description"])

        seq2 = match_local_sequence("scroll down, download the cat photo on the left, and open it")
        self.assertIsNotNone(seq2)
        self.assertEqual([c.name for c in seq2], ["mouse_scroll", "save_screen_image"])
        self.assertTrue(seq2[1].args["open_after"])

        dl_cmd = match_local_command("open latest downloaded image")
        self.assertIsNotNone(dl_cmd)
        self.assertEqual(dl_cmd.name, "manage_files")
        self.assertEqual(dl_cmd.args["action"], "open_latest")

        with tempfile.TemporaryDirectory() as tmp:
            dl = Path(tmp)
            old_img = dl / "old.png"
            old_img.write_bytes(b"old")
            os.utime(old_img, (1000, 1000))
            new_img = dl / "newest.jpg"
            new_img.write_bytes(b"new")
            os.utime(new_img, (2000, 2000))
            ctx = ToolContext(config=ConfigModel().tools)
            with patch("tools.advanced_controls.os.startfile") as start_mock:
                res = await manage_files(ctx, "open_latest", source=str(dl), destination="image")
            self.assertTrue(res["verified"])
            start_mock.assert_called_once_with(str(new_img))

    async def test_save_screen_image_browser_download_and_crop_fallback(self):
        from PIL import Image
        from tools import multitask_tools as mt

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dl_dir = tmp_dir / "Downloads"
            dl_dir.mkdir()
            shot_path = tmp_dir / "shot.png"
            Image.new("RGB", (800, 600), (40, 120, 200)).save(shot_path)

            # 1. Browser "Save image as" -> Save dialog Enter -> downloaded file appears and opens
            provider = SimpleNamespace(
                locate_region=AsyncMock(return_value={"x": 600, "y": 250, "x1": 500, "y1": 150, "x2": 720, "y2": 380, "label": "sunset image"}),
                locate_on_screen=AsyncMock(return_value={"x": 630, "y": 280, "label": "Save image as"}),
            )
            ctx = ToolContext(config=ConfigModel().tools, features=ConfigModel().features, gemini=provider)
            downloaded = dl_dir / "sunset.jpg"

            def fake_press(key):
                if key == "enter":
                    downloaded.write_bytes(b"jpeg-bytes-12345")

            with (
                patch.object(mt, "get_downloads_dir", return_value=dl_dir),
                patch.object(mt, "capture_full_screen", return_value={"path": str(shot_path)}),
                patch.object(mt, "discard_capture"),
                patch.object(mt, "_virtual_screen", return_value=(0, 0, 800, 600)),
                patch.object(mt, "_foreground_guard", return_value=(123, "Sunset - Google Chrome")),
                patch.object(mt, "_inject_click") as click_mock,
                patch.object(mt, "_is_save_dialog", side_effect=[True, True]),
                patch.object(mt.win32gui, "GetForegroundWindow", return_value=456),
                patch.object(mt.pyautogui, "press", side_effect=fake_press),
                patch.object(mt.os, "startfile") as open_mock,
                patch.object(mt.asyncio, "sleep", AsyncMock()),
            ):
                res = await mt.save_screen_image(ctx, "sunset image on the right", open_after=True)
            self.assertTrue(res["verified"], res)
            self.assertEqual(res["method"], "browser_download")
            self.assertTrue(res["opened"])
            self.assertEqual(click_mock.call_count, 2)
            open_mock.assert_called_once_with(str(downloaded))

            # 2. Crop fallback when site blocks Save As
            dl_dir2 = tmp_dir / "DownloadsCrop"
            dl_dir2.mkdir()
            provider2 = SimpleNamespace(
                locate_region=AsyncMock(return_value={"x": 400, "y": 300, "x1": 200, "y1": 150, "x2": 600, "y2": 450, "label": "galaxy photo"}),
                locate_on_screen=AsyncMock(return_value=None),
            )
            ctx2 = ToolContext(config=ConfigModel().tools, features=ConfigModel().features, gemini=provider2)
            with (
                patch.object(mt, "get_downloads_dir", return_value=dl_dir2),
                patch.object(mt, "capture_full_screen", return_value={"path": str(shot_path)}),
                patch.object(mt, "discard_capture"),
                patch.object(mt, "_virtual_screen", return_value=(0, 0, 800, 600)),
                patch.object(mt, "_foreground_guard", return_value=(123, "Gallery App")),
                patch.object(mt, "_inject_click"),
                patch.object(mt, "_is_save_dialog", return_value=False),
                patch.object(mt.win32gui, "GetForegroundWindow", return_value=123),
                patch.object(mt.pyautogui, "press"),
                patch.object(mt.os, "startfile") as open_mock2,
                patch.object(mt.asyncio, "sleep", AsyncMock()),
            ):
                res2 = await mt.save_screen_image(ctx2, "galaxy photo in center", open_after=True)
            self.assertTrue(res2["verified"], res2)
            self.assertEqual(res2["method"], "screen_crop")
            self.assertTrue(Path(res2["path"]).exists())
            open_mock2.assert_called_once_with(res2["path"])

    async def test_close_all_apps_close_hero_and_timed_shutdown_chain(self):
        from tools import system_actions as actions
        from tools.productivity_tools import hero_ui

        chain = match_local_sequence("close all apps and close hero and shut down windows in 15sec")
        self.assertEqual(
            chain,
            [
                ToolCall("control_window", {"action": "close_all"}),
                ToolCall("hero_ui", {"action": "quit"}),
                ToolCall("control_system", {"action": "shutdown", "delay_seconds": 15}),
            ],
        )

        ctx = ToolContext(config=ConfigModel().tools, features=ConfigModel().features)
        ctx.ui_control = lambda act: {"action": act, "verified": True, "final_reply": "Closing Hero."}

        fake_windows = [
            {"hwnd": 101, "title": "Chrome"},
            {"hwnd": 202, "title": "Notepad"},
        ]
        with (
            patch.object(actions, "_list_windows", return_value=fake_windows),
            patch.object(actions.win32gui, "PostMessage") as post_mock,
        ):
            closed = await actions.control_window(ctx, "close_all")
        self.assertTrue(closed["verified"])
        self.assertEqual(closed["count"], 2)
        self.assertEqual(post_mock.call_count, 2)

        ui_res = await hero_ui(ctx, "quit")
        self.assertEqual(ui_res["action"], "quit")

        with patch.object(actions.subprocess, "run", return_value=Mock(returncode=0)) as run_mock:
            pwr = await actions.control_system(ctx, "shutdown", delay_seconds=15)
        self.assertEqual(pwr["status"], "requested")
        self.assertIn("15 seconds", pwr["final_reply"])
        self.assertEqual(run_mock.call_args.args[0], ["shutdown", "/s", "/t", "15"])


if __name__ == "__main__":
    unittest.main()
