"""Comprehensive offline test suite for user command variations and error handling."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.events import ToolCall
from core.local_commands import match_local_command, match_multitask_action, match_local_sequence


class CommandVariationTests(unittest.TestCase):
    def assert_match(self, text: str, name: str, **args):
        call = match_local_command(text)
        self.assertIsNotNone(call, f"Failed to match command: '{text}'")
        self.assertEqual(call.name, name, f"Tool name mismatch for '{text}': got {call.name}, expected {name}")
        self.assertEqual(call.args, args, f"Args mismatch for '{text}': got {call.args}, expected {args}")

    def test_wake_word_variations(self):
        variations = [
            "hero turn on bluetooth",
            "he hero turn on bluetooth",
            "hey hero turn on bluetooth",
            "ok hero turn on bluetooth",
            "hello hero turn on bluetooth",
            "hero, turn on bluetooth",
            "hero: turn on bluetooth",
            "turn on bluetooth hero",
            "turn on bluetooth, hero",
        ]
        for v in variations:
            with self.subTest(text=v):
                self.assert_match(v, "control_system", action="bluetooth_on")

    def test_conversational_openers_and_politeness(self):
        cases = [
            ("can you open calculator", "launch_application", {"app_name": "calculator"}),
            ("can you please open calculator", "launch_application", {"app_name": "calculator"}),
            ("could you please open notepad", "launch_application", {"app_name": "notepad"}),
            ("would you please minimize this window", "control_window", {"action": "minimize", "target": ""}),
            ("will you please mute volume", "control_system", {"action": "mute"}),
            ("help me open settings", "open_item", {"target": "settings"}),
            ("just open paint", "launch_application", {"app_name": "paint"}),
            ("kindly open task manager", "launch_application", {"app_name": "task manager"}),
            ("hero, please turn on bluetooth", "control_system", {"action": "bluetooth_on"}),
            ("hey hero can you please open calculator", "launch_application", {"app_name": "calculator"}),
            ("he hero, could you open chrome", "launch_application", {"app_name": "chrome"}),
        ]
        for text, name, args in cases:
            with self.subTest(text=text):
                self.assert_match(text, name, **args)

    def test_conversational_fillers_and_suffixes(self):
        cases = [
            ("open calculator please", "launch_application", {"app_name": "calculator"}),
            ("open chrome for me", "launch_application", {"app_name": "chrome"}),
            ("mute volume right now", "control_system", {"action": "mute"}),
            ("click settings now", "click_object", {"object_name": "settings", "click_type": "click"}),
            ("turn on wifi please", "control_system", {"action": "wifi_on"}),
        ]
        for text, name, args in cases:
            with self.subTest(text=text):
                self.assert_match(text, name, **args)

    def test_phonetic_speech_typos(self):
        cases = [
            ("open calclator", "launch_application", {"app_name": "calculator"}),
            ("open caculator", "launch_application", {"app_name": "calculator"}),
            ("open chrom", "launch_application", {"app_name": "chrome"}),
            ("open crome", "launch_application", {"app_name": "chrome"}),
            ("turn on blutooth", "control_system", {"action": "bluetooth_on"}),
            ("turn on bluettoth", "control_system", {"action": "bluetooth_on"}),
            ("open notepd", "launch_application", {"app_name": "notepad"}),
            ("open notepadd", "launch_application", {"app_name": "notepad"}),
            ("open setting", "open_item", {"target": "setting"}),
            ("open camra", "launch_application", {"app_name": "camera"}),
            ("open whats app", "launch_application", {"app_name": "whatsapp"}),
            ("open antigravity", "launch_application", {"app_name": "antigravity"}),
            ("open anti gravity", "launch_application", {"app_name": "antigravity"}),
        ]
        for text, name, args in cases:
            with self.subTest(text=text):
                self.assert_match(text, name, **args)

    def test_expanded_application_aliases(self):
        cases = [
            ("open visual studio code", "launch_application", {"app_name": "visual studio code"}),
            ("open chrome browser", "launch_application", {"app_name": "chrome browser"}),
            ("open command prompt", "launch_application", {"app_name": "command prompt"}),
            ("open mspaint", "launch_application", {"app_name": "mspaint"}),
            ("open windows photos", "launch_application", {"app_name": "windows photos"}),
            ("open vs code", "launch_application", {"app_name": "vs code"}),
            ("open code", "launch_application", {"app_name": "code"}),
            ("open cmd", "launch_application", {"app_name": "cmd"}),
        ]
        for text, name, args in cases:
            with self.subTest(text=text):
                self.assert_match(text, name, **args)

    def test_coordinate_and_mouse_formats(self):
        # Click with varied coordinate formatting
        for t in ["click at 500 300", "click at 500, 300", "click at (500, 300)", "click (500, 300)", "click at x=500 y=300"]:
            with self.subTest(text=t):
                self.assert_match(t, "mouse_click", action="click", x=500, y=300)

        # Double click coordinates
        for t in ["double click at 500 300", "double click at (500, 300)", "double tap at 500, 300"]:
            with self.subTest(text=t):
                self.assert_match(t, "mouse_click", action="double_click", x=500, y=300)

        # Right click coordinates
        for t in ["right click at 500 300", "right click at (500, 300)", "right tap 500, 300"]:
            with self.subTest(text=t):
                self.assert_match(t, "mouse_click", action="right_click", x=500, y=300)

        # Drag from to
        for t in ["drag from 200 200 to 800 800", "drag from (200, 200) to (800, 800)", "drag 200, 200 to 800, 800"]:
            with self.subTest(text=t):
                self.assert_match(t, "mouse_drag", start_x=200, start_y=200, end_x=800, end_y=800)

        # Drag to
        for t in ["drag to 800 500", "drag to (800, 500)", "drag it to 800, 500"]:
            with self.subTest(text=t):
                self.assert_match(t, "mouse_drag", end_x=800, end_y=500)

    def test_visual_object_clicking_variations(self):
        cases = [
            ("click settings", "settings", "click"),
            ("he hero click settings", "settings", "click"),
            ("hero click settings", "settings", "click"),
            ("click on settings", "settings", "click"),
            ("click at settings", "settings", "click"),
            ("click the settings icon", "settings", "click"),
            ("click on settings icon", "settings", "click"),
            ("click the word settings", "settings", "click"),
            ("click file", "file", "click"),
            ("click file menu", "file", "click"),
            ("double click settings", "settings", "double_click"),
            ("double click on terminal icon", "terminal", "double_click"),
            ("right click settings", "settings", "right_click"),
            ("right click on file menu", "file", "right_click"),
            ("click restart to update", "restart to update", "click"),
            ("click search bar", "search", "click"),
        ]
        for text, obj, ctype in cases:
            with self.subTest(text=text):
                call = match_local_command(text)
                self.assertIsNotNone(call, f"Failed on: {text}")
                self.assertEqual(call.name, "click_object")
                self.assertEqual(call.args["object_name"], obj)
                self.assertEqual(call.args["click_type"], ctype)

    def test_multitask_standalone_and_sequences(self):
        # Camera standalone
        self.assertEqual(match_multitask_action("hero take photo").name, "camera_action")
        self.assertEqual(match_multitask_action("he hero, can you please take a photo").name, "camera_action")
        self.assertEqual(match_multitask_action("open latest photo").args["action"], "open_latest")

        # WhatsApp standalone
        self.assertEqual(match_multitask_action("open whats app").name, "whatsapp_action")

        # Sequences
        seq1 = match_local_sequence("open camera, take photo, open photo")
        self.assertIsNotNone(seq1)
        self.assertEqual(len(seq1), 3)

        seq2 = match_local_sequence("open camera and then take photo")
        self.assertIsNotNone(seq2)
        self.assertEqual(len(seq2), 2)


if __name__ == "__main__":
    unittest.main()
