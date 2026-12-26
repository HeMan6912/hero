"""Offline literal-input tests: every desktop/process/confirmation API is mocked."""
from __future__ import annotations

import asyncio
import ctypes
import socket
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import win32clipboard
from tools import system_actions
from tools import text_input as typing
from tools.tool_registry import ToolContext


class UnreadableConfig:
    confirm_mutating_commands = False

    def __getattribute__(self, name):
        raise AssertionError(f"Configuration must not be read: {name}")


_REAL_CONNECT = socket.socket.connect


def _no_remote_connect(sock, address):
    """Block outbound network, but allow asyncio's own loopback self-pipe.

    On Windows the proactor event loop creates a socketpair on 127.0.0.1; a
    blanket connect() ban would fail every async test for the wrong reason.
    """
    host = address[0] if isinstance(address, tuple) else address
    if host in ("127.0.0.1", "::1", "localhost"):
        return _REAL_CONNECT(sock, address)
    raise AssertionError("No network")


class TextInputTests(unittest.TestCase):
    def setUp(self):
        self.context = ToolContext(UnreadableConfig(), confirm=AsyncMock(return_value=True),
                                   target_hwnd=321, set_target=Mock())
        self.gui = Mock(spec=["GetWindowText", "GetClassName", "GetForegroundWindow"])
        self.gui.GetWindowText.return_value = "Review - Notepad"
        self.gui.GetClassName.return_value = "Notepad"
        self.gui.GetForegroundWindow.return_value = 321
        self.process_api = Mock(spec=["GetWindowThreadProcessId"])
        self.process_api.GetWindowThreadProcessId.return_value = (7, 1234)
        self.process = Mock(spec=["name", "create_time"])
        self.process.name.return_value = "notepad.exe"
        self.process.create_time.return_value = 123.0
        self.send = Mock(side_effect=lambda count, events, size: count)
        self.key_state = Mock(return_value=0)
        # No other native methods (in particular clipboard or key fallbacks) exist.
        self.user32 = SimpleNamespace(SendInput=self.send, GetAsyncKeyState=self.key_state)
        self.resolve = Mock(return_value=(321, None))
        self.eligible = Mock(return_value=True)
        self.focus = Mock(return_value=True)
        self.clipboard = Mock(spec=win32clipboard)
        self.pyperclip = Mock()
        self.legacy_keys = Mock()
        patches = [
            patch.object(typing, "win32gui", self.gui),
            patch.object(typing, "win32process", self.process_api),
            patch.object(typing.psutil, "Process", return_value=self.process),
            patch.object(typing, "_target_window", self.resolve),
            patch.object(typing, "_eligible_window", self.eligible),
            patch.object(typing, "_focus_window", self.focus),
            patch.object(typing.ctypes, "WinDLL", return_value=self.user32),
            patch.object(typing.ctypes, "windll", SimpleNamespace(user32=self.user32)),
            patch.object(typing.ctypes, "get_last_error", return_value=5),
            patch.object(system_actions, "pyautogui", self.legacy_keys),
            patch.dict(sys.modules, {"win32clipboard": self.clipboard, "pyperclip": self.pyperclip}),
            patch.object(socket, "create_connection", side_effect=AssertionError("No network")),
            patch.object(socket.socket, "connect", _no_remote_connect),
        ]
        self.native_loader = None
        for index, item in enumerate(patches):
            mocked = item.start()
            self.addCleanup(item.stop)
            if index == 6:
                self.native_loader = mocked

    def tearDown(self):
        self.clipboard.assert_not_called()
        self.assertEqual(self.clipboard.mock_calls, [])
        self.assertEqual(self.pyperclip.mock_calls, [])
        self.assertEqual(self.legacy_keys.mock_calls, [])

    def run_tool(self, text="Hello", target=""):
        result = asyncio.run(typing.type_text(self.context, text, target))
        self.assertIn("final_reply", result)
        self.assertFalse(result["verified"])
        return result

    def assert_no_input(self):
        self.send.assert_not_called()
        self.focus.assert_not_called()
        self.context.set_target.assert_not_called()

    def test_unicode_packets_include_surrogate_pairs_and_never_keys(self):
        text = "café 中文 🙂 𝄞"
        result = self.run_tool(text)
        self.assertNotIn("error", result)
        self.assertTrue(result["target_verified"])
        self.assertEqual(result["characters_sent"], len(text))
        self.assertEqual(result["input_events_sent"], len(text.encode("utf-16-le")))
        packets = []
        for call in self.send.call_args_list:
            count, events, size = call.args
            self.assertEqual(count, len(events))
            self.assertEqual(size, ctypes.sizeof(typing.INPUT))
            self.assertLessEqual(count, 4 * typing._BATCH_CHARACTERS)
            for event in events:
                self.assertEqual(event.type, typing.INPUT_KEYBOARD)
                self.assertEqual(event.ki.wVk, 0)
                self.assertEqual(event.ki.time, 0)
                self.assertEqual(event.ki.dwExtraInfo, 0)
                packets.append((event.ki.wScan, event.ki.dwFlags))
        encoded = text.encode("utf-16-le")
        units = [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]
        expected = [(unit, flags) for unit in units for flags in (4, 6)]
        self.assertEqual(packets, expected)
        self.assertIn(0xD83D, units)
        self.assertIn(0xDE42, units)
        self.assertIn("input sent", result["final_reply"])
        self.assertIn("not verified", result["final_reply"])
        self.assertNotIn(text, repr(result))
        self.context.set_target.assert_called_once_with(321)

    def test_native_input_layout_for_current_architecture(self):
        wide = ctypes.sizeof(ctypes.c_void_p) == 8
        self.assertEqual(ctypes.sizeof(typing.INPUT), 40 if wide else 28)
        self.assertEqual(ctypes.sizeof(typing.MOUSEINPUT), 32 if wide else 24)
        self.assertEqual(ctypes.sizeof(typing.KEYBDINPUT), 24 if wide else 16)
        self.assertEqual(ctypes.sizeof(typing.HARDWAREINPUT), 8)
        self.assertEqual(typing.INPUT.data.offset, 8 if wide else 4)
        self.assertEqual(typing.KEYBDINPUT.dwExtraInfo.offset, 16 if wide else 12)
        self.assertEqual(typing.MOUSEINPUT.dwExtraInfo.offset, 24 if wide else 20)
        self.assertEqual({name for name, _ in typing._INPUTUNION._fields_}, {"mi", "ki", "hi"})

    def test_complete_union_layout_for_both_pointer_widths(self):
        for pointer_type, expected_size, expected_offset in ((ctypes.c_uint32, 28, 4),
                                                             (ctypes.c_uint64, 40, 8)):
            with self.subTest(pointer=ctypes.sizeof(pointer_type)):
                def clone(structure):
                    return type("Clone", (ctypes.Structure,), {"_fields_": [
                        (name, pointer_type if name == "dwExtraInfo" else field_type)
                        for name, field_type in structure._fields_
                    ]})
                union = type("Union", (ctypes.Union,), {"_fields_": [
                    ("mi", clone(typing.MOUSEINPUT)), ("ki", clone(typing.KEYBDINPUT)),
                    ("hi", typing.HARDWAREINPUT),
                ]})
                layout = type("Input", (ctypes.Structure,), {"_fields_": [
                    ("type", typing.DWORD), ("data", union),
                ]})
                self.assertEqual(ctypes.sizeof(layout), expected_size)
                self.assertEqual(layout.data.offset, expected_offset)

    def test_sendinput_prototype_uses_full_input_pointer(self):
        self.run_tool()
        self.native_loader.assert_called_once_with("user32", use_last_error=True)
        self.assertEqual(self.send.argtypes, (ctypes.c_uint32, ctypes.POINTER(typing.INPUT), ctypes.c_int))
        self.assertEqual(self.send.restype, ctypes.c_uint32)

    def test_empty_and_non_strings_are_rejected_before_native_resolution(self):
        for value in ("", None, 123, True, b"hello", [], {}):
            with self.subTest(value=value):
                self.assertIn("error", self.run_tool(value))
        self.resolve.assert_not_called()
        self.context.confirm.assert_not_awaited()
        self.native_loader.assert_not_called()
        self.assert_no_input()

    def test_length_limit_is_unicode_characters_not_bytes(self):
        result = self.run_tool("🙂" * 4000)
        self.assertEqual(result["characters_sent"], 4000)
        self.assertEqual(result["input_events_sent"], 16000)
        self.send.reset_mock()
        self.context.set_target.reset_mock()
        self.focus.reset_mock()
        self.assertIn("4000", self.run_tool("a" * 4001)["error"])
        self.assert_no_input()

    def test_all_c0_c1_controls_newlines_and_tabs_are_denied(self):
        for code in [*range(32), *range(0x7F, 0xA0), 0x2028, 0x2029, 0x202E, 0xFEFF]:
            with self.subTest(code=code):
                result = self.run_tool("before" + chr(code) + "after")
                self.assertIn("error", result)
                self.assertEqual(result["input_events_sent"], 0)
        for value in ("echo hi\n", "a\r\nb", "a\tb"):
            self.assertIn("error", self.run_tool(value))
        self.resolve.assert_not_called()
        self.context.confirm.assert_not_awaited()
        self.assert_no_input()

    def test_invalid_surrogates_and_explicit_surrogate_strings_denied(self):
        for value in ("\ud800", "\udfff", "a\ud83d", "\ud83d\ude42"):
            with self.subTest(value=repr(value)):
                self.assertIn("error", self.run_tool(value))
        self.assert_no_input()

    def test_literal_punctuation_and_backslashes_are_not_commands_or_escapes(self):
        text = 'echo "hello"; rm -rf / && powershell | x > y \\n \\t'
        result = self.run_tool(text)
        self.assertNotIn("error", result)
        self.assertEqual(result["characters_sent"], len(text))

    def test_invalid_target_type_has_no_native_calls(self):
        self.assertIn("error", self.run_tool(target=None))
        self.resolve.assert_not_called()
        self.assert_no_input()

    def test_captured_and_named_target_are_resolved_once_not_foreground(self):
        self.gui.GetForegroundWindow.return_value = 999  # Hero is foreground initially.
        def focus(hwnd):
            self.gui.GetForegroundWindow.return_value = hwnd
            return True
        self.focus.side_effect = focus
        self.assertNotIn("error", self.run_tool(target="Specific editor"))
        self.resolve.assert_called_once_with(self.context, "Specific editor")
        self.context.set_target.assert_called_once_with(321)

    def test_missing_or_ambiguous_target_is_denied(self):
        for reason in ("No working window was captured.", "More than one window matched."):
            self.resolve.return_value = (None, reason)
            self.assertIn(reason, self.run_tool()["error"])
        self.context.confirm.assert_not_awaited()
        self.assert_no_input()

    def test_target_resolution_native_exception_is_honest(self):
        self.resolve.side_effect = OSError("private text must not leak")
        result = self.run_tool()
        self.assertIn("error", result)
        self.assertNotIn("private text", repr(result))
        self.assert_no_input()

    def test_hero_hud_or_ineligible_target_is_denied(self):
        self.eligible.return_value = False
        self.assertIn("external window", self.run_tool()["error"])
        self.eligible.return_value = True
        for title in ("Hero", "hero hud", "HUD", ""):
            self.gui.GetWindowText.return_value = title
            self.assertIn("error", self.run_tool())
        self.context.confirm.assert_not_awaited()
        self.assert_no_input()

    def test_terminal_host_processes_are_denied_case_insensitively(self):
        names = ["cmd", "powershell", "pwsh", "WindowsTerminal", "conhost", "OpenConsole",
                 "mintty", "bash", "wsl", "putty", "wezterm", "wezterm-gui", "alacritty",
                 "ConEmu64", "MobaXterm_Personal_26.0", "kitty", "ssh", "powershell_ise"]
        for name in names:
            with self.subTest(name=name):
                self.process.name.return_value = name.upper() + ".EXE"
                self.assertIn("terminal", self.run_tool()["error"])
        self.context.confirm.assert_not_awaited()
        self.assert_no_input()

    def test_console_window_class_denied_even_with_other_process_name(self):
        self.gui.GetClassName.return_value = "ConsoleWindowClass"
        self.assertIn("terminal", self.run_tool()["error"])
        self.assert_no_input()

    def test_unknown_process_fails_closed(self):
        for name in ("", "   ", None):
            self.process.name.return_value = name
            self.assertIn("identify", self.run_tool()["error"])
        self.process.name.side_effect = typing.psutil.AccessDenied(1234)
        self.assertIn("identify", self.run_tool()["error"])
        self.context.confirm.assert_not_awaited()
        self.assert_no_input()

    def test_process_lookup_or_pid_failure_is_denied(self):
        self.process_api.GetWindowThreadProcessId.side_effect = OSError("gone")
        self.assertIn("identify", self.run_tool()["error"])
        self.process_api.GetWindowThreadProcessId.side_effect = None
        self.process_api.GetWindowThreadProcessId.return_value = (7, 0)
        self.assertIn("identify", self.run_tool()["error"])
        self.assert_no_input()

    def test_direct_typing_skips_confirmation_by_default(self):
        from core.ai_router import AIRouter

        self.context.confirm = AsyncMock(return_value=False)
        result = self.run_tool("hello")
        self.context.confirm.assert_not_awaited()
        self.assertTrue(result["target_verified"])
        self.assertGreater(result["input_events_sent"], 0)
        natural = AIRouter._local_reply(result)
        self.assertIn("Typed that into Review - Notepad", natural)
        self.assertNotIn("Unicode input", natural)
        self.assertNotIn("not verified", natural)
        self.assertEqual(
            AIRouter._local_reply({"final_reply": "Launch requested for calculator; window readiness is not verified."}),
            "Opening calculator.",
        )

    def test_default_no_even_when_optional_shell_gate_is_disabled(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        self.context.confirm = None
        result = self.run_tool()
        self.assertTrue(result["declined"])
        self.native_loader.assert_not_called()
        self.assert_no_input()

    def test_confirmation_explicit_denial_and_non_boolean_approval(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        for value in (False, None, 1, "yes"):
            self.context.confirm.return_value = value
            self.assertTrue(self.run_tool()["declined"])
        self.assert_no_input()
        self.native_loader.assert_not_called()

    def test_confirmation_includes_target_count_default_no_and_no_enter(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        self.context.confirm.return_value = False
        self.run_tool("café 🙂")
        title, message = self.context.confirm.await_args.args
        self.assertIn("Confirm", title)
        self.assertIn("Review - Notepad", message)
        self.assertIn("6 characters", message)
        self.assertIn("No Enter or Tab", message)
        self.assertIn("Default: No", message)
        self.assert_no_input()

    def test_preview_is_bounded_and_text_not_returned(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        text = "private-literal-" * 30
        result = self.run_tool(text)
        message = self.context.confirm.await_args.args[1]
        self.assertIn("preview truncated", message)
        self.assertNotIn(text, message)
        self.assertNotIn("private-literal", repr(result))

    def test_confirmation_failure_does_not_send_or_leak_exception(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        self.context.confirm.side_effect = RuntimeError("secret user text")
        result = self.run_tool()
        self.assertIn("Confirmation failed", result["error"])
        self.assertNotIn("secret", repr(result))
        self.assert_no_input()

    def test_target_identity_or_title_changed_during_confirmation(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        async def approve(title, message):
            self.gui.GetWindowText.return_value = "Other document"
            return True
        self.context.confirm.side_effect = approve
        result = self.run_tool()
        self.assertIn("approved target changed", result["error"])
        self.assert_no_input()

    def test_process_becomes_terminal_after_confirmation(self):
        self.context.features = SimpleNamespace(confirm_before_typing=True)
        async def approve(title, message):
            self.process.name.return_value = "powershell.exe"
            return True
        self.context.confirm.side_effect = approve
        self.assertIn("error", self.run_tool())
        self.assert_no_input()

    def test_focus_failure_sends_nothing(self):
        self.focus.return_value = False
        self.assertIn("focus", self.run_tool()["error"])
        self.send.assert_not_called()
        self.context.set_target.assert_not_called()

    def test_foreground_race_before_first_batch_sends_nothing(self):
        self.gui.GetForegroundWindow.return_value = 999
        result = self.run_tool()
        self.assertIn("focus changed", result["error"])
        self.assertFalse(result["target_verified"])
        self.assertEqual(result["input_events_sent"], 0)
        self.send.assert_not_called()
        self.context.set_target.assert_not_called()

    def test_focus_change_between_batches_stops_without_duplicate_or_refocus(self):
        def send(count, events, size):
            self.gui.GetForegroundWindow.return_value = 999
            return count
        self.send.side_effect = send
        result = self.run_tool("abcdefghijklmnopqrstuv")
        self.assertEqual(self.send.call_count, 1)
        self.focus.assert_called_once_with(321)
        self.assertEqual(result["input_events_sent"], 16)
        self.assertEqual(result["characters_sent"], 8)
        self.assertFalse(result["target_verified"])
        self.assertIn("focus changed", result["error"])
        self.context.set_target.assert_not_called()

    def test_foreground_checked_immediately_before_each_send(self):
        history = []
        self.gui.GetForegroundWindow.side_effect = lambda: history.append("foreground") or 321
        self.key_state.side_effect = lambda key: history.append("modifier") or 0
        def send(count, events, size):
            self.assertEqual(history[-1], "foreground")
            history.append("send")
            return count
        self.send.side_effect = send
        result = self.run_tool("a" * 25)
        self.assertNotIn("error", result)
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(self.gui.GetForegroundWindow.call_count, 5)  # Includes final target check.

    def test_process_reuse_between_batches_stops(self):
        def send(count, events, size):
            self.process.create_time.return_value = 456.0
            return count
        self.send.side_effect = send
        result = self.run_tool("a" * 30)
        self.assertEqual(result["input_events_sent"], 16)
        self.assertEqual(self.send.call_count, 1)
        self.context.set_target.assert_not_called()

    def test_odd_partial_send_reports_only_complete_char_sequences_and_never_retries(self):
        self.send.side_effect = None
        self.send.return_value = 3  # A pair, then only high-surrogate keydown.
        result = self.run_tool("A🙂B" + "z" * 20)
        self.assertEqual(result["input_events_sent"], 3)
        self.assertEqual(result["characters_sent"], 1)
        self.assertEqual(result["utf16_units_sent"], 1)
        self.assertTrue(result["target_verified"])
        self.assertFalse(result["input_count_uncertain"])
        self.assertIn("3/", result["final_reply"])
        self.assertEqual(self.send.call_count, 1)
        self.context.set_target.assert_not_called()

    def test_partial_surrogate_sequence_not_counted_as_whole_character(self):
        self.send.side_effect = None
        self.send.return_value = 2  # Only the high-surrogate pair accepted.
        result = self.run_tool("🙂")
        self.assertEqual(result["input_events_sent"], 2)
        self.assertEqual(result["characters_sent"], 0)
        self.assertEqual(self.send.call_count, 1)

    def test_partial_second_batch_keeps_previous_accepted_count(self):
        self.send.side_effect = [16, 5]
        result = self.run_tool("a" * 30)
        self.assertEqual(result["input_events_sent"], 21)
        self.assertEqual(result["characters_sent"], 10)
        self.assertEqual(self.send.call_count, 2)
        self.context.set_target.assert_not_called()

    def test_zero_native_return_is_not_success_and_does_not_retry(self):
        self.send.side_effect = None
        self.send.return_value = 0
        result = self.run_tool()
        self.assertIn("error", result)
        self.assertEqual(result["input_events_sent"], 0)
        self.assertEqual(result["characters_sent"], 0)
        self.assertEqual(result["native_error"], 5)
        self.assertEqual(self.send.call_count, 1)
        self.context.set_target.assert_not_called()

    def test_native_exception_preserves_counts_and_admits_unknown_failed_call(self):
        self.send.side_effect = [16, OSError("private text")]
        result = self.run_tool("a" * 30)
        self.assertEqual(result["input_events_sent"], 16)
        self.assertEqual(result["characters_sent"], 8)
        self.assertTrue(result["input_count_uncertain"])
        self.assertIn("unknown", result["final_reply"])
        self.assertNotIn("private text", repr(result))
        self.assertEqual(self.send.call_count, 2)
        self.context.set_target.assert_not_called()

    def test_invalid_native_count_fails_closed(self):
        self.send.side_effect = None
        for count in (-1, 999, None):
            self.send.return_value = count
            self.assertTrue(self.run_tool()["input_count_uncertain"])
        self.assertEqual(self.send.call_count, 3)
        self.context.set_target.assert_not_called()

    def test_native_api_load_failure_sends_nothing(self):
        self.native_loader.side_effect = OSError("missing")
        result = self.run_tool()
        self.assertIn("Native", result["error"])
        self.assert_no_input()

    def test_foreground_native_failure_sends_nothing(self):
        self.gui.GetForegroundWindow.side_effect = OSError("failed")
        self.assertIn("error", self.run_tool())
        self.send.assert_not_called()
        self.context.set_target.assert_not_called()

    def test_held_modifiers_block_instead_of_injecting_release_keys(self):
        self.key_state.return_value = -32768
        self.assertIn("modifier", self.run_tool()["error"])
        self.send.assert_not_called()
        self.context.set_target.assert_not_called()

    def test_focus_lost_after_last_send_does_not_save_target(self):
        self.gui.GetForegroundWindow.side_effect = [321, 999]
        result = self.run_tool("a")
        self.assertEqual(result["input_events_sent"], 2)
        self.assertEqual(result["characters_sent"], 1)
        self.assertFalse(result["target_verified"])
        self.context.set_target.assert_not_called()

    def test_success_updates_named_target_only_after_send(self):
        self.context.target_hwnd = 42
        result = self.run_tool(target="Review - Notepad")
        self.assertNotIn("error", result)
        self.assertEqual(self.context.target_hwnd, 321)
        self.context.set_target.assert_called_once_with(321)

    def test_target_callback_failure_does_not_hide_sent_input(self):
        self.context.set_target.side_effect = RuntimeError("callback")
        result = self.run_tool("abc")
        self.assertEqual(result["input_events_sent"], 6)
        self.assertFalse(result["target_saved"])
        self.assertIn("callback", result["final_reply"])

    def test_busy_sender_does_not_input_or_update_target(self):
        with typing._INPUT_LOCK:
            result = self.run_tool()
        self.assertIn("Another", result["error"])
        self.assert_no_input()

    def test_native_work_is_off_event_loop_and_does_not_block_gui(self):
        entered, release = threading.Event(), threading.Event()
        thread_ids = []
        main_thread = threading.get_ident()
        def send(count, events, size):
            thread_ids.append(threading.get_ident())
            entered.set()
            if thread_ids[-1] != main_thread:
                release.wait(3)
            return count
        self.send.side_effect = send
        async def scenario():
            task = asyncio.create_task(typing.type_text(self.context, "Hello"))
            try:
                self.assertTrue(await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3))
                self.assertFalse(task.done())
            finally:
                release.set()
            return await task
        result = asyncio.run(scenario())
        self.assertNotIn("error", result)
        self.assertTrue(all(thread_id != main_thread for thread_id in thread_ids))

    def test_cancellation_stops_worker_before_later_batches(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        original = typing._send_text
        def tracked(*args):
            try:
                return original(*args)
            finally:
                finished.set()
        def send(count, events, size):
            entered.set()
            release.wait(3)
            return count
        self.send.side_effect = send
        async def scenario():
            with patch.object(typing, "_send_text", side_effect=tracked):
                task = asyncio.create_task(typing.type_text(self.context, "a" * 40))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                finally:
                    release.set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 2))
        asyncio.run(scenario())
        self.assertEqual(self.send.call_count, 1)
        self.context.set_target.assert_not_called()

    def test_clipboard_image_html_and_history_are_never_accessed(self):
        # The existing user clipboard is opaque; no backup/restore can preserve all formats.
        self.clipboard.GetClipboardData.side_effect = AssertionError("Do not read images or HTML")
        self.clipboard.SetClipboardData.side_effect = AssertionError("Do not overwrite clipboard")
        self.assertNotIn("error", self.run_tool("Unicode 🙂"))
        self.assertEqual(self.clipboard.mock_calls, [])
        self.assertEqual(self.pyperclip.mock_calls, [])
        self.assertEqual(self.legacy_keys.mock_calls, [])

    def test_terminal_hosts_allowed_when_safety_guards_off(self):
        from core.config_manager import FeaturesConfig

        self.process.name.return_value = "powershell.exe"
        self.gui.GetClassName.return_value = "ConsoleWindowClass"
        self.context.features = FeaturesConfig(safety_guards=False)
        result = self.run_tool("echo hello")
        self.assertNotIn("error", result)
        self.assertTrue(self.send.called)
        self.context.features = FeaturesConfig(safety_guards=True)
        self.assertIn("terminal", self.run_tool("echo hello")["error"])


class TextMatcherTests(unittest.TestCase):
    def test_only_deliberately_quoted_literal_syntax(self):
        call = typing.match_type_text('type "Hello 中文 🙂"')
        self.assertEqual(call.name, "type_text")
        self.assertEqual(call.args, {"text": "Hello 中文 🙂", "target": ""})
        call = typing.match_type_text('TYPE "Keep Case \\n" in "Notes - Notepad"')
        self.assertEqual(call.args, {"text": "Keep Case \\n", "target": "Notes - Notepad"})

    def test_not_prose_chains_unquoted_controls_or_attached_content(self):
        for command in ('type hello', 'please type "hello"', 'do not type "hello"',
                        'type "hello" then enter', 'type "a"; type "b"',
                        'type "a" in notepad', 'type ""', 'type "a\nb"',
                        'type "a\tb"', 'type "a" in " "', 'type "a"\n',
                        'type "a" "b"', None, 2):
            with self.subTest(command=command):
                self.assertIsNone(typing.match_type_text(command))
        self.assertIsNone(typing.match_type_text('type "hello"', ["attached.png"]))

    def test_quoted_command_looking_content_remains_literal(self):
        call = typing.match_type_text('type "echo x && rm y; \\n"')
        self.assertEqual(call.args["text"], "echo x && rm y; \\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
