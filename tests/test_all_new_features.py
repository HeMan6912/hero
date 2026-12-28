"""Comprehensive unit tests covering all new Hero features:
- Shorts / Reels Mode (pixel tracker, velocity math, loop/ad parsing, top chrome crop, cleanup)
- Hands-Free / Voice Mouse Mode (recursive 3x3 grid, draw/drag, Explorer & Chrome shortcuts, isolation)
- Power Suite (#2 find_and_act, #3 quick_media_pdf, #5 app_shortcuts, #6 autopilot_routine)
- 1,049+ Command Pack (exact, aliases, search, stats, fuzzy typo tolerance, live PC info)
- Gemini error classifier (HTTP 429/500/503/504/404/400, Timeout, ConnectionResetError, aiohttp)
"""

from __future__ import annotations

import asyncio
import importlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from core.gemini_client import GeminiClient
from core.local_commands import match_local_command
from tools.command_pack_500 import command_pack, command_pack_stats, match_command_pack, _run_info_sync
from tools.power_suite import _search_roots, app_shortcuts, autopilot_routine, find_and_act, quick_media_pdf

shorts_mod = importlib.import_module("tools.shorts_mode")
hf_mod = importlib.import_module("tools.handsfree_mode")


def _jpeg_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class ShortsModeFeatureTests(unittest.TestCase):
    def setUp(self) -> None:
        shorts_mod._CACHED_TRACK = None

    def test_measure_red_bar_solid_black_is_none(self) -> None:
        self.assertIsNone(shorts_mod._measure_red_bar_pct(_jpeg_bytes(Image.new("RGB", (960, 540), (0, 0, 0)))))

    def test_measure_red_bar_and_normalized_cache(self) -> None:
        # Draw a synthetic gray track from x=400..640 and bright red fill from x=400..520 (50%)
        im1 = Image.new("RGB", (960, 540), (10, 10, 10))
        d = ImageDraw.Draw(im1)
        d.rectangle((400, 486, 640, 488), fill=(80, 80, 80))
        d.rectangle((400, 486, 520, 488), fill=(235, 30, 50))
        p1 = shorts_mod._measure_red_bar_pct(_jpeg_bytes(im1))
        self.assertIsNotNone(p1)
        self.assertAlmostEqual(p1, 50.0, delta=4.0)
        self.assertIsNotNone(shorts_mod._CACHED_TRACK)

        # Bright white bottom edge with red-to-magenta gradient fill at ~25%
        im2 = Image.new("RGB", (960, 540), (245, 245, 245))
        d2 = ImageDraw.Draw(im2)
        d2.rectangle((400, 486, 460, 488), fill=(210, 35, 110))
        p2 = shorts_mod._measure_red_bar_pct(_jpeg_bytes(im2))
        self.assertIsNotNone(p2)
        self.assertAlmostEqual(p2, 25.0, delta=5.0)

    def test_compute_remaining_velocity_and_fallbacks(self) -> None:
        rem, conf, note = shorts_mod._compute_remaining_from_progress(10, 20, 3.0, 9.0, "low")
        self.assertEqual(rem, 24.0)
        self.assertEqual(conf, "high")
        self.assertIn("30s", note)

        rem_fb, conf_fb, note_fb = shorts_mod._compute_remaining_from_progress(None, None, 3.0, 15.0, "medium")
        self.assertEqual((rem_fb, conf_fb, note_fb), (15.0, "medium", ""))

        rem_end, conf_end, _ = shorts_mod._compute_remaining_from_progress(95, 96, 3.0, 5.0, "low")
        self.assertEqual((rem_end, conf_end), (0.0, "high"))

    def test_crop_top_chrome_removes_top_strip(self) -> None:
        raw = _jpeg_bytes(Image.new("RGB", (960, 540), (20, 20, 20)))
        cropped = shorts_mod._crop_top_chrome(raw, 0.10)
        with Image.open(io.BytesIO(cropped)) as im:
            self.assertEqual(im.size, (960, 486))

    def test_ad_and_ai_json_parsers(self) -> None:
        self.assertEqual(shorts_mod._parse_ad_json('{"is_ad": true, "reason": "Sponsored"}'), (True, "Sponsored"))
        self.assertFalse(shorts_mod._parse_ad_json('{"is_ad": false, "reason": "ok"}')[0])
        self.assertFalse(shorts_mod._parse_ad_json("random garbage")[0])

        parsed = shorts_mod._parse_ai_json('{"video_visible": true, "is_ad": false, "remaining_seconds": 999, "confidence": "bad"}')
        self.assertEqual(parsed["remaining_seconds"], 180.0)
        self.assertEqual(parsed["confidence"], "medium")
        self.assertFalse(shorts_mod._parse_ai_json('{"video_visible": false}')["video_visible"])
        self.assertEqual(shorts_mod._parse_ai_json("video already ended")["remaining_seconds"], 0.0)

    def test_local_command_routing_shorts(self) -> None:
        self.assertEqual(match_local_command("shorts mode", []).args["action"], "start")
        self.assertEqual(match_local_command("reels mode", []).args["action"], "start")
        self.assertEqual(match_local_command("exit the mode", []).args["action"], "stop")
        self.assertEqual(match_local_command("shorts mode status", []).args["action"], "status")


class HandsFreeFeatureTests(unittest.TestCase):
    def test_recursive_grid_math_and_clamping(self) -> None:
        r0 = (0, 0, 1920, 1080)
        self.assertEqual(hf_mod.cell_subrect(r0, 1), (0, 0, 640, 360))
        self.assertEqual(hf_mod.cell_subrect(r0, 5), (640, 360, 640, 360))
        self.assertEqual(hf_mod.cell_subrect(r0, 9), (1280, 720, 640, 360))
        self.assertEqual(hf_mod.cell_center(r0, 5), (960, 540))
        self.assertEqual(hf_mod.cell_subrect(r0, 0), hf_mod.cell_subrect(r0, 1))
        self.assertEqual(hf_mod.cell_subrect(r0, 99), hf_mod.cell_subrect(r0, 9))

    def test_handsfree_voice_commands(self) -> None:
        self.assertEqual(hf_mod.match_handsfree_command("5"), {"action": "zoom_cell", "cell": 5})
        self.assertEqual(hf_mod.match_handsfree_command("click 3"), {"action": "click_cell", "cell": 3})
        self.assertEqual(hf_mod.match_handsfree_command("double click 7"), {"action": "double_click_cell", "cell": 7})
        self.assertEqual(hf_mod.match_handsfree_command("right click 2"), {"action": "right_click_cell", "cell": 2})
        self.assertEqual(hf_mod.match_handsfree_command("drag 1 to 9"), {"action": "drag_cells", "cell": 1, "target_cell": 9})
        self.assertEqual(hf_mod.match_handsfree_command("drag right big"), {"action": "drag_dir", "direction": "right", "step": "big"})
        self.assertEqual(hf_mod.match_handsfree_command("draw a big star"), {"action": "draw", "target": "star", "step": "big", "direction": "right"})
        self.assertEqual(hf_mod.match_handsfree_command("draw arrow down"), {"action": "draw", "target": "arrow", "step": "medium", "direction": "down"})
        self.assertEqual(hf_mod.match_handsfree_command("tiny left"), {"action": "move", "direction": "left", "step": "tiny"})
        self.assertEqual(hf_mod.match_handsfree_command("auto scroll up"), {"action": "auto_scroll", "direction": "up"})
        self.assertEqual(hf_mod.match_handsfree_command("stop scrolling"), {"action": "stop_scroll"})
        self.assertEqual(hf_mod.match_handsfree_command("zoom out"), {"action": "zoom_out"})
        self.assertEqual(hf_mod.match_handsfree_command("reset grid"), {"action": "reset_grid"})
        self.assertIsNone(hf_mod.match_handsfree_command("open chrome"))

    def test_normal_mode_isolation_and_shortcut_integrity(self) -> None:
        self.assertEqual(hf_mod.match_normal_explorer_command("properties"), {"action": "shortcut", "target": "properties"})
        self.assertEqual(hf_mod.match_normal_explorer_command("sort menu"), {"action": "jump", "target": "explorer_sort"})
        self.assertEqual(hf_mod.match_normal_explorer_command("dev tools"), {"action": "shortcut", "target": "dev tools"})
        self.assertEqual(hf_mod.match_normal_explorer_command("go to downloads"), {"action": "goto_folder", "target": "downloads"})
        # Must NOT collide with bare hands-free words or existing Hero commands
        for word in ("5", "click", "up", "open downloads", "show desktop", "open settings", "reset zoom"):
            self.assertIsNone(hf_mod.match_normal_explorer_command(word), word)

        missing_exp = [s for s in hf_mod._NORMAL_MODE_SHORTCUTS if s not in hf_mod._SHORTCUTS]
        missing_chr = [s for s in hf_mod._CHROME_NORMAL_SHORTCUTS if s not in hf_mod._SHORTCUTS]
        self.assertEqual(missing_exp, [])
        self.assertEqual(missing_chr, [])

    def test_stop_handsfree_sync_resets_state(self) -> None:
        hf_mod._ACTIVE = True
        hf_mod._GRID_VISIBLE = True
        hf_mod._HISTORY.append((0, 0, 100, 100))
        was = hf_mod.stop_handsfree_mode_sync()
        self.assertTrue(was)
        self.assertFalse(hf_mod._ACTIVE)
        self.assertFalse(hf_mod._GRID_VISIBLE)
        self.assertEqual(hf_mod._HISTORY, [])


class PowerSuiteFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_shortcuts_all_profiles(self) -> None:
        expected = [
            ("chrome.exe", "browser"),
            ("explorer.exe", "explorer"),
            ("code.exe", "ide"),
            ("wt.exe", "terminal"),
            ("winword.exe", "office"),
            ("notepad.exe", "notepad"),
            ("vlc.exe", "media"),
            ("discord.exe", "chat"),
            ("unknown_app_xyz.exe", "windows"),
        ]
        for exe, grp in expected:
            res = await app_shortcuts(None, action="show", app_name=exe)
            self.assertEqual(res["group"], grp, exe)
            self.assertGreaterEqual(len(res["shortcuts"]), 6)

    async def test_find_and_act_roots_and_missing(self) -> None:
        roots = _search_roots()
        self.assertGreaterEqual(len(roots), 1)
        res = await find_and_act(None, query="zzznonexistentfile999888777", action="find")
        self.assertEqual(res["matches"], [])

    async def test_quick_media_pdf_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "img.png"
            Image.new("RGB", (320, 240), (40, 100, 210)).save(p)

            inf = await quick_media_pdf(None, action="image_info", target=str(p))
            self.assertEqual((inf["info"]["width"], inf["info"]["height"]), (320, 240))

            pdf = await quick_media_pdf(None, action="images_to_pdf", paths=[str(p)])
            self.assertTrue(Path(pdf["output"]).exists())

            conv = await quick_media_pdf(None, action="convert_image", target=str(p), output_format="webp")
            self.assertTrue(Path(conv["output"]).exists())

            comp = await quick_media_pdf(None, action="compress_image", target=str(p), quality=65, scale=0.5)
            self.assertTrue(Path(comp["output"]).exists())

            z = await quick_media_pdf(None, action="zip", target=str(p))
            self.assertTrue(Path(z["output"]).exists())

            uz = await quick_media_pdf(None, action="unzip", target=str(z["output"]))
            self.assertTrue(Path(uz["output"]).exists())

    async def test_autopilot_routine_lifecycle(self) -> None:
        name = "__unit_test_routine__"
        await autopilot_routine(None, action="remove", name=name)
        added = await autopilot_routine(None, action="add", name=name, trigger="time", task="notify", time_hhmm="23:59", message="ok")
        self.assertTrue(added["verified"])
        tog = await autopilot_routine(None, action="toggle", name=name)
        self.assertFalse(tog["routine"]["enabled"])
        rem = await autopilot_routine(None, action="remove", name=name)
        self.assertEqual(rem["removed"], 1)


class CommandPackFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def test_stats_exact_fuzzy_and_search(self) -> None:
        st = command_pack_stats()
        self.assertGreaterEqual(st["total"], 1000)
        self.assertEqual(match_command_pack("how many commands").args, {"action": "stats"})
        self.assertEqual(match_command_pack("display settings").args["action"], "settings")
        self.assertEqual(match_command_pack("device manager").args["action"], "tool")
        self.assertEqual(match_command_pack("open github").args["action"], "url")
        self.assertEqual(match_command_pack("excel autosum").args["action"], "hotkey")
        self.assertEqual(match_command_pack("discord mute mic").args["action"], "hotkey")
        self.assertEqual(match_command_pack("vlc fullscreen").args["action"], "hotkey")
        # Fuzzy typo tolerance
        self.assertEqual(match_command_pack("disply settings").args["command"], "display settings")
        self.assertEqual(match_command_pack("bluetoth settings").args["command"], "bluetooth settings")
        self.assertEqual(match_command_pack("devce manager").args["command"], "device manager")
        # Short strings never fuzzy-match
        self.assertIsNone(match_command_pack("hi"))
        self.assertIsNone(match_command_pack("ok"))
        # Built-in search
        res = await command_pack(None, action="search", command="excel")
        self.assertGreaterEqual(res["total_matches"], 10)

    def test_live_info_queries(self) -> None:
        for cmd in ("my ip", "hostname", "username", "windows version", "cpu count", "uptime", "ram usage", "disk space", "python version", "free ram", "today date", "current time", "day of week", "week number"):
            out = _run_info_sync(cmd)
            self.assertTrue(len(out) > 4, cmd)


class GeminiClassifierFeatureTests(unittest.TestCase):
    def test_error_classification_matrix(self) -> None:
        class _HttpErr(Exception):
            def __init__(self, code: int) -> None:
                super().__init__(f"HTTP {code}")
                self.code = code

        self.assertTrue(GeminiClient._classify("m", _HttpErr(429), "p").skip_model)
        self.assertTrue(GeminiClient._classify("m", _HttpErr(503), "p").skip_model)
        self.assertTrue(GeminiClient._classify("m", _HttpErr(500), "p").retryable)
        self.assertTrue(GeminiClient._classify("m", _HttpErr(504), "p").retryable)
        self.assertTrue(GeminiClient._classify("m", _HttpErr(404), "p").skip_model)
        self.assertFalse(GeminiClient._classify("m", _HttpErr(400), "p").retryable)
        self.assertTrue(GeminiClient._classify("m", ConnectionResetError(10054, "reset"), "p").retryable)
        self.assertTrue(GeminiClient._classify("m", asyncio.TimeoutError(), "p").retryable)
        self.assertTrue(GeminiClient._classify("m", RuntimeError("TransferEncodingError"), "p").retryable)
        self.assertTrue(GeminiClient._classify("m", OSError("net"), "p").retryable)


if __name__ == "__main__":
    unittest.main()
