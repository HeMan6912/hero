"""Offline local-command/router regressions; no config, native actions or network.

Run with .venv/Scripts/python.exe -m unittest discover -s tests
-p test_local_commands.py -v (on one command line).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.events import Message, ProviderError, StreamDone, TextDelta, ToolCall
from core.local_commands import ACTION_TOOLS, match_local_command


def _forbidden(*args, **kwargs):
    raise AssertionError("Tests must not access native services, memory storage, or providers")


@dataclass
class FakeToolContext:
    config: object
    confirm: object = None
    target_hwnd: int | None = None
    set_target: object = None
    gemini: object = None
    read_screen: object = None

    async def ask_confirmation(self, title, message):
        return await self.confirm(title, message) if self.confirm else False


class FakeRegistry:
    """Handler dispatch with the same ambient context as the native registry."""

    def __init__(self):
        self.handlers = {}
        self.contexts = []
        self.execute = AsyncMock(side_effect=self._dispatch)
        self.gemini_declarations = Mock(return_value=[])
        self.ollama_tools = Mock(return_value=[])

    def register(self, name, result):
        handler = AsyncMock(return_value=result)
        self.handlers[name] = handler
        return handler

    async def _dispatch(self, name, args, context):
        self.contexts.append(context)
        handler = self.handlers.get(name)
        if handler is None:
            return {"error": f"Unknown tool: {name}"}
        return await handler(context, **args)


class FakeMemory:
    def __init__(self):
        self.recall = AsyncMock(return_value=[])
        self.get_facts = Mock(return_value={})
        self.schedule_exchange = Mock()
        self.new_session = Mock()


class FakeProvider:
    def __init__(self, rounds=()):
        self.rounds = list(rounds)
        self.calls = []
        self.active_model = "fake-model"
        self.probe = AsyncMock(return_value="fake-model")
        self.warm_connection = AsyncMock()

    def stream(self, *args):
        self.calls.append(args)
        events = self.rounds.pop(0) if self.rounds else [TextDelta("Normal model answer.")]

        async def generate():
            for event in events:
                if isinstance(event, Exception):
                    raise event
                yield event

        return generate()


# Load the real router in isolation without importing native tool modules or
# memory/model backends. Restore module entries so other suites are unaffected.
def _load_router():
    replacements = {}
    for name, members in {
        "core.gemini_client": {"GeminiClient": Mock(side_effect=_forbidden)},
        "core.ollama_client": {"OllamaClient": Mock(side_effect=_forbidden)},
        "core.memory_store": {"MemoryStore": FakeMemory},
        "tools": {},
        "tools.tool_registry": {"ToolContext": FakeToolContext, "ToolRegistry": FakeRegistry},
        "tools.vision_tools": {"ocr_image": Mock(side_effect=_forbidden)},
    }.items():
        module = ModuleType(name)
        if name == "tools":
            module.__path__ = []
        for member, value in members.items():
            setattr(module, member, value)
        replacements[name] = module
    spec = importlib.util.spec_from_file_location("_offline_local_router", ROOT / "core" / "ai_router.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, replacements):
        spec.loader.exec_module(module)
    return module


router_module = _load_router()


class MatcherTests(unittest.TestCase):
    def assert_call(self, text, name, **args):
        result = match_local_command(text)
        self.assertIsInstance(result, ToolCall, text)
        self.assertEqual((result.name, result.args), (name, args), text)

    def test_explicit_radio_states_are_not_toggles(self):
        for spelling in ("bluetooth", "blutooth", "bluettoth"):
            for text in (f"turn on {spelling}", f"{spelling} on", f"enable {spelling}",
                         f"turn {spelling} on", f"Please, switch on {spelling}, please!"):
                with self.subTest(text=text):
                    self.assert_call(text, "control_system", action="bluetooth_on")
            for text in (f"turn off {spelling}", f"{spelling} off", f"disable {spelling}"):
                with self.subTest(text=text):
                    self.assert_call(text, "control_system", action="bluetooth_off")
        self.assert_call("toggle bluetooth", "control_system", action="toggle_bluetooth")
        for text in ("is bluetooth on?", "is bluetooth off?", "bluetooth on?", "bluetooth off?", "bluetooth status", "check bluetooth"):
            self.assert_call(text, "control_system", action="bluetooth_status")
        for spelling in ("wifi", "wi-fi", "wi fi"):
            self.assert_call(f"turn on {spelling}", "control_system", action="wifi_on")
            self.assert_call(f"disable {spelling}", "control_system", action="wifi_off")
            self.assert_call(f"is {spelling} on?", "control_system", action="wifi_status")
            self.assert_call(f"toggle {spelling}", "control_system", action="toggle_wifi")

    def test_window_tab_and_shortcut_commands(self):
        for action in ("minimize", "maximize", "restore", "focus", "close"):
            for target, expected in (("", ""), (" this window", ""), (" chrome", "chrome")):
                self.assert_call(action + target, "control_window", action=action, target=expected)
        self.assert_call("maximixe this window", "control_window", action="maximize", target="")
        self.assert_call("snap chrome to the left", "control_window", action="snap_left", target="chrome")
        self.assert_call("snap right", "control_window", action="snap_right", target="")
        for text, action in (
            ("minimize all windows", "minimize_all"), ("show desktop", "show_desktop"),
            ("switch to previous window", "switch_to_previous"), ("list windows", "list_windows"),
        ):
            self.assert_call(text, "control_window", action=action)
        for text, action in (
            ("switch tabs", "next_tab"), ("next tab", "next_tab"), ("previous tab", "previous_tab"),
            ("new tab", "new_tab"), ("close tab", "close_tab"), ("reopen tab", "reopen_tab"),
        ):
            self.assert_call(text, "control_window", action=action, target="")
        for value in (1, 3, 9):
            self.assert_call(f"go to tab {value}", "control_window", action="go_to_tab", target="", value=value)
        self.assert_call("next tab in chrome", "control_window", action="next_tab", target="chrome")
        for text in ("copy", "paste", "cut", "select all", "undo", "redo", "save", "find",
                     "refresh", "zoom in", "zoom out", "reset zoom", "escape"):
            self.assert_call(text, "send_shortcut", action=text.replace(" ", "_"), target="")
        self.assert_call("please copy in chrome please", "send_shortcut", action="copy", target="chrome")

    def test_clear_text_command(self):
        for text in (
            "clear the text", "clear text", "clear the text field", "clear input",
            "delete the text", "delet the text", "erase the text", "remove the text",
        ):
            with self.subTest(text=text):
                call = match_local_command(text)
                self.assertIsNotNone(call)
                self.assertEqual(call.name, "clear_text")
                self.assertEqual(call.args, {})
                self.assertIn("clear_text", ACTION_TOOLS)

    def test_audio_brightness_and_power(self):
        self.assert_call("set volume to 40%", "control_system", action="set_volume", value=40)
        self.assert_call("set brightness to 0%", "control_system", action="set_brightness", value=0)
        self.assert_call("brightness 100", "control_system", action="set_brightness", value=100)
        for kind in ("volume", "brightness"):
            for direction in ("up", "down"):
                self.assert_call(f"{kind} {direction}", "control_system", action=f"{kind}_{direction}")
                self.assert_call(f"{kind} {direction} by 15%", "control_system", action=f"{kind}_{direction}", value=15)
            self.assert_call(f"check {kind}", "control_system", action=f"{kind}_status")
        self.assert_call("increase volume 10", "control_system", action="volume_up", value=10)
        self.assert_call("lower brightness by 20", "control_system", action="brightness_down", value=20)
        for action in ("mute", "unmute"):
            self.assert_call(action, "control_system", action=action)
        self.assert_call("toggle mute", "control_system", action="toggle_mute")
        for action in ("lock", "shutdown", "restart", "sleep", "hibernate"):
            self.assert_call(action, "control_system", action=action)
        self.assert_call("next track", "control_system", action="media_next")
        self.assert_call("previous song", "control_system", action="media_previous")
        self.assert_call("play/pause", "control_system", action="media_play_pause")

    def test_known_open_targets_and_explicit_search(self):
        for folder in ("downloads", "documents", "desktop", "pictures", "music", "videos"):
            self.assert_call(f"open {folder}", "open_item", target=folder)
        for settings in ("settings", "bluetooth settings", "display settings", "night light settings"):
            self.assert_call(f"open {settings}", "open_item", target=settings)
        for app in ("chrome", "notepad", "calculator", "file explorer", "vs code", "spotify"):
            self.assert_call(f"open {app}", "launch_application", app_name=app)
        url = "https://example.com/CaseSensitive?q=Hello&n=1"
        self.assert_call(f"open {url}", "open_item", target=url)
        self.assert_call("open https://example.com/path?", "open_item", target="https://example.com/path?")
        for engine in ("google", "youtube", "bing"):
            self.assert_call(f"search {engine} for Python unittest", "web_search", engine=engine, query="Python unittest")
        self.assert_call("search google for how to fix wifi", "web_search", engine="google", query="how to fix wifi")

    def test_prose_negations_quotes_compounds_and_unknown_targets_do_not_match(self):
        texts = (
            "", "please", "don't turn on bluetooth", "do not turn off bluetooth", "never mute",
            "not maximize chrome", '"turn on bluetooth"', "'minimize'", "`copy`", "“next tab”",
            "explain turn on bluetooth", "how do I turn on bluetooth?", "turn on bluetooth because it is off",
            "turn on bluetooth and maximize chrome", "mute then minimize", "copy; paste", "copy\npaste",
            "maximize, minimize", "turn on bluetooth. maximize chrome", "minimize / maximize",
            "search google for cats and open chrome", "search google for cats, open chrome",
            "search google for cats & mute", "search google for cats + mute",
            "open something unknown", "open my budget report", "open unknown.exe", "launch randomapp",
            "open C:/Windows/notepad.exe", "open http://example.com", "open javascript:alert(1)",
            "open https://user:password@example.com", "open https://", "open https://example.com:99999",
            "open https://example.com next tab", "maximize chrome to see the details", "minimize everything except chrome",
            "copy the answer", "volume up 0", "volume down 101", "set volume to -2%",
            "set volume to 101%", "set brightness to 1000", "go to tab 0", "go to tab 10",
            "turn on night light", "next tab in unknownapp", "if bluetooth is off turn it on",
        )
        for text in texts:
            with self.subTest(text=text):
                self.assertIsNone(match_local_command(text))

    def test_attachments_disable_local_match_without_reading_them(self):
        self.assertIsNone(match_local_command("mute", ["never-read-this.png"]))
        self.assertIsNone(match_local_command("open chrome", ["document.pdf"]))
        self.assert_call("mute", "control_system", action="mute")


class RouterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Only synthetic configuration; neither ConfigManager nor a key file is used.
        self.cfg = SimpleNamespace(
            tools=object(), memory=SimpleNamespace(max_history_messages=40),
            gemini=SimpleNamespace(api_key="", max_tool_rounds=4),
            ollama=SimpleNamespace(enabled=False),
        )
        self.memory = FakeMemory()
        self.registry = FakeRegistry()
        self.ollama = FakeProvider()
        with patch.object(router_module, "OllamaClient", return_value=self.ollama):
            self.router = router_module.AIRouter(self.cfg, self.registry, self.memory)
        self.output = []
        self.finals = []
        self.errors = []
        self.done = []
        self.restarts = []
        self.router.text_delta.connect(self.output.append)
        self.router.finished.connect(self.finals.append)
        self.router.error.connect(lambda text, retry: self.errors.append((text, retry)))
        self.router.tool_call_done.connect(lambda name, ok, brief: self.done.append((name, ok, brief)))
        self.router.restart_stream.connect(lambda: self.restarts.append(True))

    def enable_gemini(self, rounds):
        self.gemini = FakeProvider(rounds)
        self.router._gemini = self.gemini
        return self.gemini

    def assert_no_provider_or_recall(self):
        self.memory.recall.assert_not_awaited()
        self.memory.get_facts.assert_not_called()
        self.ollama.probe.assert_not_awaited()
        self.ollama.warm_connection.assert_not_awaited()
        self.assertEqual(self.ollama.calls, [])
        if hasattr(self, "gemini"):
            self.assertEqual(self.gemini.calls, [])
            self.gemini.warm_connection.assert_not_awaited()

    async def test_direct_route_without_provider_has_full_history_and_saved_exchange(self):
        reply = "Bluetooth is on (verified)."
        handler = self.registry.register("control_system", {"ok": True, "state": "on", "final_reply": reply})
        self.enable_gemini([[AssertionError("Must not use provider")]])
        self.router._gemini = None  # No enabled provider is necessary.
        await self.router.send("turn on bluetooth")
        self.assert_no_provider_or_recall()
        self.assertEqual(handler.await_args.kwargs, {"action": "bluetooth_on"})
        self.assertEqual([m.role for m in self.router.history], ["user", "assistant", "tool", "assistant"])
        call = self.router.history[1].tool_calls[0]
        self.assertTrue(call.call_id)
        self.assertEqual(self.router.history[2].tool_call_id, call.call_id)
        self.assertEqual(json.loads(self.router.history[2].text)["final_reply"], reply)
        self.assertEqual(self.finals, [reply])
        self.assertEqual(self.output, [reply])
        self.memory.schedule_exchange.assert_called_once_with("turn on bluetooth", reply)
        self.assertFalse(self.router.busy)
        self.assertEqual(self.errors, [])

    async def test_direct_route_bypasses_available_cloud_and_offline_providers(self):
        self.enable_gemini([[AssertionError("No cloud call allowed")]])
        self.cfg.ollama.enabled = True
        self.registry.register("control_window", {"final_reply": "Window maximized (verified)."})
        await self.router.send("maximixe chrome")
        self.assert_no_provider_or_recall()
        self.assertEqual(self.registry.execute.await_args.args[:2],
                         ("control_window", {"action": "maximize", "target": "chrome"}))

    async def test_rejected_requests_never_execute_tools(self):
        self.enable_gemini([])
        for text in ('"turn on bluetooth"', "don't mute", "maximize and minimize", "open unknownapp",
                     "explain how to turn on bluetooth", "copy; paste"):
            with self.subTest(text=text):
                await self.router.send(text)
        self.registry.execute.assert_not_awaited()
        self.assertEqual(self.memory.recall.await_count, 6)
        self.assertEqual(len(self.gemini.calls), 6)

    async def test_attachments_use_normal_route_without_ocr_or_file_reads(self):
        self.enable_gemini([[TextDelta("Analyze attachment normally.")]])
        await self.router.send("mute", ["not-a-real-attachment.png"])
        self.registry.execute.assert_not_awaited()
        self.memory.recall.assert_awaited_once_with("mute")
        self.assertEqual(self.router.history[0].images, ["not-a-real-attachment.png"])

    async def test_target_captured_before_recall_and_propagated_after_set_target(self):
        getter = Mock(return_value=123)
        setter = Mock()
        self.router.target_window = getter
        self.router.set_target_window = setter
        confirm = AsyncMock(return_value=True)
        self.router.confirm = confirm

        async def recall(text):
            getter.assert_called_once_with()
            getter.return_value = 999  # UI focus changes while recall is in flight.
            return []

        self.memory.recall.side_effect = recall
        self.enable_gemini([[
            ToolCall("control_window", {"action": "focus", "target": "chrome"}, "focus-id"),
            ToolCall("control_window", {"action": "next_tab"}, "tab-id"),
            StreamDone("fake-model"),
        ]])
        handler = self.registry.register("control_window", {})

        async def native_action(context, action, target=""):
            self.assertIs(context.config, self.cfg.tools)
            self.assertIs(context.confirm, confirm)
            if action == "focus":
                self.assertEqual(context.target_hwnd, 123)
                context.set_target(456)
            else:
                self.assertEqual(context.target_hwnd, 456)
            return {"final_reply": f"{action}: shortcut sent; app result not verified"}

        handler.side_effect = native_action
        await self.router.send("Put Chrome in focus, then move one tab")
        getter.assert_called_once_with()
        setter.assert_called_once_with(456)
        self.assertEqual(self.router._turn_target, 456)
        self.assertEqual(len(self.gemini.calls), 1)
        self.assertEqual(len(self.finals), 1)

    async def test_direct_target_context_and_confirmation_are_preserved(self):
        self.router.target_window = Mock(return_value=321)
        self.router.confirm = AsyncMock(return_value=False)
        handler = self.registry.register("control_system", {})

        async def shutdown(context, action):
            self.assertEqual(action, "shutdown")
            self.assertEqual(context.target_hwnd, 321)
            approved = await context.ask_confirmation("Power", "Shut down?")
            return {"ok": False, "error": "Cancelled", "final_reply": "Shutdown cancelled."} if not approved else {}

        handler.side_effect = shutdown
        await self.router.send("shutdown")
        self.router.confirm.assert_awaited_once_with("Power", "Shut down?")
        self.assertEqual(self.finals, ["Shutdown cancelled."])
        self.assertFalse(self.done[0][1])
        self.assert_no_provider_or_recall()

    async def test_model_action_final_replaces_narration_without_second_model_round(self):
        self.enable_gemini([[
            TextDelta("Bluetooth successfully changed!"),
            ToolCall("control_system", {"action": "bluetooth_off"}, "radio-id"),
            StreamDone("fake-model"),
        ], [AssertionError("No second model round allowed")]])
        reply = "Bluetooth is off (verified)."
        self.registry.register("control_system", {"ok": True, "state": "off", "final_reply": reply})
        await self.router.send("Please disable the Bluetooth adapter on my PC")
        self.assertEqual(len(self.gemini.calls), 1)
        self.assertEqual(self.restarts, [True])
        self.assertEqual(self.output[-1], reply)
        self.assertEqual(self.finals, [reply])
        self.assertEqual(self.router.history[1].text, "")
        self.assertEqual(self.router.history[-1].text, reply)
        self.assertEqual(self.router.history[2].tool_call_id, "radio-id")
        self.memory.schedule_exchange.assert_called_once_with("Please disable the Bluetooth adapter on my PC", reply)

    async def test_model_multiple_action_failures_are_deterministic_not_success(self):
        self.enable_gemini([[
            TextDelta("Everything is done."),
            ToolCall("control_system", {"action": "bluetooth_on"}, "one"),
            ToolCall("control_window", {"action": "maximize"}, "two"),
        ]])
        self.registry.register("control_system", {"ok": False, "error": "No adapter", "final_reply": "Bluetooth unchanged: no adapter."})
        self.registry.register("control_window", {"error": "No target window"})
        await self.router.send("Enable the adapter and enlarge the window")
        self.assertEqual(len(self.gemini.calls), 1)
        self.assertEqual(self.finals, ["Bluetooth unchanged: no adapter.\ncontrol_window failed: No target window"])
        self.assertTrue(all(not ok for _, ok, _ in self.done))
        self.assertNotIn("Everything is done.", self.router.history[-1].text)

    async def test_exceptions_timeouts_invalid_and_false_results_are_failures(self):
        for outcome in (RuntimeError("Access denied"), TimeoutError(), None, {"ok": False}, {"success": False}):
            with self.subTest(outcome=outcome):
                handler = self.registry.register("control_system", outcome)
                if isinstance(outcome, Exception):
                    handler.side_effect = outcome
                else:
                    handler.return_value = outcome
                await self.router.send("turn on bluetooth")
                self.assertFalse(self.done[-1][1])
                self.assertIn("failed", self.finals[-1])
                self.assertNotIn("Bluetooth is on", self.finals[-1])
                payload = json.loads(self.router.history[-2].text)
                self.assertIn("final_reply", payload)
        self.assert_no_provider_or_recall()

    async def test_execute_returns_result_and_logs_only_safe_summary(self):
        handler = self.registry.register("execute_safe_command", {"ok": True, "state": "unchanged", "stdout": "private output"})
        secret = "private command text"
        with self.assertLogs(router_module.log, level="INFO") as logs:
            result = await self.router._execute_tool(ToolCall("execute_safe_command", {"command": secret}, "id"))
        self.assertEqual(result["state"], "unchanged")
        handler.assert_awaited_once()
        self.assertIn("private output", self.router.history[-1].text)
        self.assertNotIn(secret, "\n".join(logs.output))
        self.assertNotIn("private output", "\n".join(logs.output))
        self.assertIn("name=execute_safe_command ok=True action= state=unchanged", logs.output[0])

    async def test_search_without_final_reply_returns_data_locally(self):
        self.registry.register("web_search", {"url": "https://example.com/search"})
        await self.router.send("search google for python")
        self.assertIn("https://example.com/search", self.finals[0])
        self.assertIn("no app or state change verified", self.finals[0])
        self.assert_no_provider_or_recall()

    async def test_diagnostics_mixed_calls_and_missing_final_use_normal_loop(self):
        for first_calls in (
            [ToolCall("get_pc_diagnostics", {}, "diag")],
            [ToolCall("get_pc_diagnostics", {}, "diag"), ToolCall("control_system", {"action": "volume_status"}, "vol")],
            [ToolCall("open_item", {"target": "settings"}, "open")],
        ):
            with self.subTest(calls=first_calls):
                self.enable_gemini([first_calls, [TextDelta("Normal follow-up from actual results.")]])
                self.registry.register("get_pc_diagnostics", {"cpu": 20})
                self.registry.register("control_system", {"final_reply": "Volume is 40 (verified)."})
                self.registry.register("open_item", {"opened": "settings"})
                await self.router.send("Inspect the PC and explain its state")
                self.assertEqual(len(self.gemini.calls), 2)
                self.assertEqual(self.finals[-1], "Normal follow-up from actual results.")

    async def test_mixed_diagnostics_and_wifi_off_needs_no_followup_network(self):
        self.enable_gemini([[ToolCall("get_pc_diagnostics", {}, "diag"),
                             ToolCall("control_system", {"action": "wifi_off"}, "wifi")],
                            [AssertionError("Network has been disconnected")]])
        self.registry.register("get_pc_diagnostics", {"cpu": 20})
        self.registry.register("control_system", {"final_reply": "Wi-Fi is off (verified)."})
        await self.router.send("Check health and disconnect Wi-Fi")
        self.assertEqual(len(self.gemini.calls), 1)
        self.assertIn("Wi-Fi is off (verified).", self.finals[-1])
        self.assertIn('"cpu": 20', self.finals[-1])

    async def test_image_result_prevents_deterministic_completion_and_result_is_not_mutated(self):
        result = {"final_reply": "Captured.", "_image_path": "fake-capture.png"}
        self.enable_gemini([[ToolCall("control_window", {"action": "focus"}, "capture")], [TextDelta("Image analyzed.")]])
        self.registry.register("control_window", result)
        with patch.object(router_module.Path, "exists", return_value=True):
            await self.router.send("Inspect the focused app")
        self.assertEqual(len(self.gemini.calls), 2)
        self.assertEqual(result["_image_path"], "fake-capture.png")
        self.assertEqual(self.router.history[-2].images, ["fake-capture.png"])
        self.assertNotIn("_image_path", self.router.history[-3].text)

    async def test_attached_image_keeps_model_action_turn_on_normal_loop(self):
        self.enable_gemini([[ToolCall("control_window", {"action": "focus"}, "focus")], [TextDelta("Attachment considered.")]])
        self.registry.register("control_window", {"final_reply": "Focused (verified)."})
        await self.router.send("Focus chrome", ["fake.png"])
        self.assertEqual(len(self.gemini.calls), 2)
        self.assertEqual(self.finals[-1], "Attachment considered.")

    async def test_post_tool_provider_failure_keeps_evidence_and_never_replays(self):
        self.enable_gemini([
            [ToolCall("execute_safe_command", {"command": "fake-noop"}, "shell")],
            [ProviderError("Lost provider after tool")],
        ])
        self.cfg.ollama.enabled = True
        self.registry.register("execute_safe_command", {"stdout": "Tool ran."})
        with self.assertLogs(router_module.log, level="WARNING"):
            await self.router.send("Perform a custom diagnostic")
        self.assertEqual(self.registry.execute.await_count, 1)
        self.assertEqual(self.ollama.calls, [])
        self.ollama.probe.assert_not_awaited()
        self.assertEqual([m.role for m in self.router.history], ["user", "assistant", "tool", "assistant"])
        self.assertIn("Tool ran.", self.router.history[2].text)
        self.assertIn("will not be retried automatically", self.finals[-1])
        self.assertEqual(self.errors[-1], ("Lost provider after tool", False))
        await self.router.retry_last_offline()
        await self.router.retry_last()
        self.assertEqual(self.registry.execute.await_count, 1)
        self.assertEqual(self.ollama.calls, [])
        self.assertFalse(self.router.busy)

    async def test_pre_tool_provider_failure_still_falls_back_safely(self):
        self.enable_gemini([[TextDelta("Partial response"), ProviderError("Cloud unavailable")]])
        self.cfg.ollama.enabled = True
        self.ollama.rounds = [[TextDelta("Offline answer."), StreamDone("offline-fake")]]
        with self.assertLogs(router_module.log, level="WARNING"):
            await self.router.send("Explain safe provider routing")
        self.assertEqual(self.finals, ["Offline answer."])
        self.assertEqual(self.restarts, [True])
        self.assertEqual(len(self.ollama.calls), 1)
        self.registry.execute.assert_not_awaited()
        self.assertEqual(self.errors, [])

    async def test_pre_tool_failure_rolls_back_history_and_explicit_retry_works(self):
        self.enable_gemini([[ProviderError("Temporary failure")], [TextDelta("Retry answer.")]])
        existing = Message(role="assistant", text="Earlier safe history")
        self.router.history.append(existing)
        with self.assertLogs(router_module.log, level="WARNING"):
            await self.router.send("A normal question")
        self.assertEqual(self.router.history, [existing])
        self.assertFalse(self.router.busy)
        await self.router.retry_last()
        self.assertEqual(self.finals, ["Retry answer."])
        self.assertEqual(self.router.history[1].text, "A normal question")

    async def test_empty_and_busy_send_do_nothing(self):
        await self.router.send(" ")
        self.router._busy = True
        await self.router.send("mute")
        self.registry.execute.assert_not_awaited()
        self.assertEqual(self.router.history, [])
        self.assert_no_provider_or_recall()

    def test_prompt_uses_verified_dedicated_tools_and_no_stale_claims(self):
        prompt = self.router._system_prompt(["Assistant previously claimed Bluetooth was on."])
        for phrase in ("not evidence", "never a toggle", "control_system", "control_window", "send_shortcut",
                       "unverified change", "night-light", "not changed or verified", "never bypass"):
            self.assertIn(phrase, prompt)

    def test_visual_click_object_commands(self):
        c1 = match_local_command("he hero click settings")
        self.assertIsNotNone(c1)
        self.assertEqual(c1.name, "click_object")
        self.assertEqual(c1.args["object_name"], "settings")
        self.assertEqual(c1.args["click_type"], "click")

        c2 = match_local_command("hero click settings")
        self.assertIsNotNone(c2)
        self.assertEqual(c2.name, "click_object")
        self.assertEqual(c2.args["object_name"], "settings")

        c3 = match_local_command("click the settings icon")
        self.assertIsNotNone(c3)
        self.assertEqual(c3.name, "click_object")
        self.assertEqual(c3.args["object_name"], "settings")

        c4 = match_local_command("click the word settings")
        self.assertIsNotNone(c4)
        self.assertEqual(c4.name, "click_object")
        self.assertEqual(c4.args["object_name"], "settings")

        c5 = match_local_command("click file")
        self.assertIsNotNone(c5)
        self.assertEqual(c5.name, "click_object")
        self.assertEqual(c5.args["object_name"], "file")

        c6 = match_local_command("right click settings")
        self.assertIsNotNone(c6)
        self.assertEqual(c6.name, "click_object")
        self.assertEqual(c6.args["click_type"], "right_click")

        c7 = match_local_command("double click settings")
        self.assertIsNotNone(c7)
        self.assertEqual(c7.name, "click_object")
        self.assertEqual(c7.args["click_type"], "double_click")

        c8 = match_local_command("click at 500 300")
        self.assertIsNotNone(c8)
        self.assertEqual(c8.name, "mouse_click")
        self.assertEqual(c8.args["x"], 500)
        self.assertEqual(c8.args["y"], 300)

        # Extended item-clicking phrases and hyphenated modifiers
        for phrase, expected_obj, expected_type in (
            ("press play button", "play", "click"),
            ("right-click chrome icon", "chrome", "right_click"),
            ("double-click downloads folder", "downloads folder", "double_click"),
            ("click the first video", "first video", "click"),
            ("select the second link", "second link", "click"),
            ("click item settings", "settings", "click"),
        ):
            call = match_local_command(phrase)
            self.assertIsNotNone(call, phrase)
            self.assertEqual(call.name, "click_object", phrase)
            self.assertEqual(call.args["object_name"], expected_obj, phrase)
            self.assertEqual(call.args["click_type"], expected_type, phrase)

        # Single keyboard presses must still stay on type_keys, not click_object
        key_call = match_local_command("press enter")
        self.assertIsNotNone(key_call)
        self.assertEqual(key_call.name, "type_keys")

    def test_expanded_windows_settings_and_software_controls_match(self):
        for text, expected in (
            ("open developer settings", "developer settings"),
            ("open startup apps", "startup apps"),
            ("open privacy in settings", "privacy settings"),
            ("go to storage settings", "storage settings"),
            ("show taskbar settings", "taskbar settings"),
            ("check for updates", "windows update"),
            ("open device manager", "device manager"),
            ("open disk management", "disk management"),
            ("open control panel", "control panel"),
            ("open services", "services"),
            ("open registry editor", "registry editor"),
            ("open environment variables", "environment variables"),
            ("open sound control panel", "sound control panel"),
            ("open windows firewall", "windows firewall"),
            ("open microsoft store", "microsoft store"),
        ):
            with self.subTest(text=text):
                call = match_local_command(text)
                self.assertIsNotNone(call)
                self.assertEqual(call.name, "open_item")
                self.assertEqual(call.args, {"target": expected})
        # Hero's own settings remain dedicated to hero_ui.
        self.assertEqual(match_local_command("open hero settings").name, "hero_ui")


if __name__ == "__main__":
    unittest.main()
