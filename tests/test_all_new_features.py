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


class OpenskyPortedFeatureTests(unittest.IsolatedAsyncioTestCase):
    def test_local_command_routing(self) -> None:
        self.assertEqual(match_local_command("check my computer", []).name, "check_my_computer")
        self.assertEqual(match_local_command("a little more", []).name, "repeat_scroll")
        self.assertEqual(match_local_command("label Hello", []).args["text"], "Hello")
        self.assertEqual(match_local_command("list workflows", []).args["action"], "list")
        saved = match_local_command('save workflow demo-wf ["find on page","type {{q}}"]', [])
        self.assertEqual(saved.args["action"], "save")
        self.assertEqual(saved.args["name"], "demo-wf")
        self.assertEqual(saved.args["steps"], ["find on page", "type {{q}}"])
        ran = match_local_command("run workflow demo-wf with python", [])
        self.assertEqual(ran.args, {"action": "run", "name": "demo-wf", "value": "python"})
        self.assertEqual(match_local_command("delete workflow demo-wf", []).args["action"], "delete")

    async def test_check_my_computer_and_label(self) -> None:
        from tools.opensky_features import check_my_computer, opensky_label, clear_scroll_direction, repeat_scroll
        res = await check_my_computer(None)
        self.assertGreaterEqual(res["total"], 5)
        self.assertIn("Readiness Scorecard", res["final_reply"])
        lbl = await opensky_label(None, text="Hello Hero")
        self.assertTrue(lbl["verified"])
        clear_scroll_direction()
        rep = await repeat_scroll(None)
        self.assertFalse(rep["scrolled"])

    async def test_workflow_lifecycle(self) -> None:
        from tools.opensky_features import workflow_runner
        name = "unit-test-wf"
        await workflow_runner(None, action="delete", name=name)
        s = await workflow_runner(None, action="save", name=name, steps=["find on page", "type {{q}}"])
        self.assertTrue(s["verified"])
        l = await workflow_runner(None, action="list")
        self.assertIn(name, l["workflows"])
        d = await workflow_runner(None, action="delete", name=name)
        self.assertEqual(d["deleted"], name)


class SmartPointerFeatureTests(unittest.TestCase):
    def test_restore_pos_math_and_hover_routing(self) -> None:
        from tools.smart_pointer import _compute_restore_pos, WHEEL_REST_MS
        self.assertEqual(WHEEL_REST_MS, 100)
        # Small hand drift preserved
        self.assertEqual(_compute_restore_pos((100, 100), (500, 500), (512, 495)), (112, 95))
        # Huge jump ignored (stale cursor reading)
        self.assertEqual(_compute_restore_pos((100, 100), (500, 500), (900, 900)), (100, 100))
        # Unchanged home position stays exact
        self.assertEqual(_compute_restore_pos((100, 100), (500, 500), (100, 100)), (100, 100))
        # Hands-free hover & multi-touch command routing
        self.assertEqual(hf_mod.match_handsfree_command("hover 4"), {"action": "hover_cell", "cell": 4})
        self.assertEqual(hf_mod.match_handsfree_command("point to 9"), {"action": "hover_cell", "cell": 9})
        self.assertEqual(hf_mod.match_handsfree_command("click 1, 5, 9"), {"action": "multi_click_cells", "target": "1,5,9"})
        self.assertEqual(hf_mod.match_handsfree_command("tap 2 and 6"), {"action": "multi_click_cells", "target": "2,6"})
        self.assertEqual(hf_mod.match_handsfree_command("two finger scroll down"), {"action": "scroll", "direction": "down", "step": "medium"})
        self.assertEqual(hf_mod.match_normal_explorer_command("three finger swipe up"), {"action": "shortcut", "target": "three finger swipe up"})
        self.assertEqual(hf_mod.match_normal_explorer_command("four finger swipe right"), {"action": "shortcut", "target": "four finger swipe right"})


class NativeWin32AndRedactionTests(unittest.IsolatedAsyncioTestCase):
    def test_clean_control_name_redacts_secrets(self) -> None:
        from tools.native_win32 import clean_control_name
        self.assertEqual(clean_control_name("  Save Changes  "), "Save Changes")
        self.assertEqual(clean_control_name("sk-proj-1234567890abcdef"), "")
        self.assertEqual(clean_control_name("ghp_abcdef1234567890abcdef123456"), "")
        self.assertEqual(clean_control_name("user@example.com"), "")
        self.assertEqual(clean_control_name("https://example.com/secret"), "")
        self.assertEqual(clean_control_name("Enter password"), "")
        self.assertEqual(clean_control_name("OTP 482910"), "")
        self.assertEqual(clean_control_name("1234 5678"), "")

    def test_native_win32_helpers_safe(self) -> None:
        from tools.native_win32 import (
            _to_abs_virtual,
            get_own_integrity,
            is_swapped_buttons,
            prewarm_uia_async,
        )
        ax, ay = _to_abs_virtual(0, 0)
        self.assertTrue(0 <= ax <= 65535 and 0 <= ay <= 65535)
        self.assertIsInstance(is_swapped_buttons(), bool)
        self.assertIsNotNone(get_own_integrity())
        prewarm_uia_async()  # idempotent background warm-up

    async def test_workflow_wait_and_expect_steps(self) -> None:
        from unittest.mock import patch
        from tools.opensky_features import workflow_runner

        name = "unit-test-state-wf"
        await workflow_runner(None, action="delete", name=name)
        await workflow_runner(
            None,
            action="save",
            name=name,
            steps=["wait", "wait for selected General", "expect checked Auto Save"],
        )
        fake_hit = {"label": "General", "x": 100, "y": 100, "rect": (80, 90, 40, 20), "type": "tab", "score": 100, "source": "uia"}
        with patch("tools.system_actions.uia_find_element", return_value=fake_hit):
            res = await workflow_runner(None, action="run", name=name)
        self.assertTrue(res["verified"])
        self.assertEqual(len(res["executed"]), 3)
        self.assertIn("400 ms", res["executed"][0])
        self.assertIn("selected", res["executed"][1])
        self.assertIn("checked", res["executed"][2])
        await workflow_runner(None, action="delete", name=name)


class MulticlickLoopTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_and_local_command_routing(self) -> None:
        from tools.multiclick_loop import parse_multiclick_targets
        self.assertEqual(
            parse_multiclick_targets("multiclick Settings, Wi-Fi then Bluetooth and On"),
            ["Settings", "Wi-Fi", "Bluetooth", "On"],
        )
        call = match_local_command("multiclick Settings, Wi-Fi, Bluetooth", [])
        self.assertIsNotNone(call)
        self.assertEqual(call.name, "multiclick_loop")
        self.assertEqual(call.args["targets"], "Settings, Wi-Fi, Bluetooth")

        # Natural compound click phrase from user screenshot collapses into multiclick_loop
        from core.local_commands import match_local_sequence
        seq = match_local_sequence("Right click the screen and click refresh")
        self.assertIsNotNone(seq)
        self.assertEqual(len(seq), 1)
        self.assertEqual(seq[0].name, "multiclick_loop")
        from tools.multiclick_loop import parse_multiclick_steps
        steps = parse_multiclick_steps(seq[0].args["targets"])
        self.assertEqual(steps, [{"action": "right_click", "target": "screen"}, {"action": "click", "target": "refresh"}])

    async def test_loop_reuses_verification_screenshot_exact_n_plus_1(self) -> None:
        from tools.multiclick_loop import multiclick_loop

        # 4 distinct frames for 3 clicks (initial + 3 verification shots)
        frames = [
            _jpeg_bytes(Image.new("RGB", (320, 180), (10, 10, 10))),
            _jpeg_bytes(Image.new("RGB", (320, 180), (80, 20, 20))),
            _jpeg_bytes(Image.new("RGB", (320, 180), (20, 120, 20))),
            _jpeg_bytes(Image.new("RGB", (320, 180), (20, 20, 200))),
        ]
        grab_idx = {"i": 0}
        seen_images: list[bytes] = []
        clicks: list[tuple[int, int]] = []

        def fake_grab():
            img = frames[grab_idx["i"]]
            grab_idx["i"] += 1
            return img, (0, 0, 1920, 1080)

        def fake_locate(img, target, idx, total, prev_t, prev_ch):
            seen_images.append(img)
            coords = {"Settings": (100, 200), "Wi-Fi": (500, 500), "Bluetooth": (900, 800)}
            x, y = coords[target]
            return {"found": True, "x": x, "y": y, "label": target, "reason": "ok"}

        def fake_click(px, py):
            clicks.append((px, py))

        res = await multiclick_loop(
            None,
            "Settings, Wi-Fi, Bluetooth",
            settle_sec=0.0,
            _grab_fn=fake_grab,
            _locate_fn=fake_locate,
            _click_fn=fake_click,
        )
        self.assertEqual(res["clicked"], 3)
        self.assertEqual(res["total"], 3)
        # Exactly N+1 = 4 screenshots for 3 clicks
        self.assertEqual(res["captures"], 4)
        self.assertEqual(grab_idx["i"], 4)
        # Step 1 got frame[0], Step 2 reused verify shot frame[1], Step 3 reused verify shot frame[2]
        self.assertIs(seen_images[0], frames[0])
        self.assertIs(seen_images[1], frames[1])
        self.assertIs(seen_images[2], frames[2])
        self.assertTrue(res["verified"])
        self.assertEqual(len(clicks), 3)

    async def test_retry_up_to_3_when_click_not_verified(self) -> None:
        from tools.multiclick_loop import multiclick_loop

        same = _jpeg_bytes(Image.new("RGB", (320, 180), (15, 15, 15)))
        changed = _jpeg_bytes(Image.new("RGB", (320, 180), (200, 50, 50)))
        frames = [same, same, changed]  # try 1 fails to change, try 2 succeeds
        idx = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def _grab_retry():
            img = frames[idx["i"]]
            idx["i"] += 1
            return img, (0, 0, 1920, 1080)

        res = await multiclick_loop(
            None,
            "Refresh",
            settle_sec=0.0,
            max_attempts=3,
            _grab_fn=_grab_retry,
            _locate_fn=lambda *a: {"found": True, "x": 500, "y": 500, "label": "Refresh", "reason": "ok"},
            _click_fn=lambda px, py, *a: clicks.append((px, py)),
        )
        self.assertEqual(len(clicks), 2)
        self.assertEqual(res["steps"][0]["attempts"], 2)
        self.assertTrue(res["verified"])

        # Never changes -> caps at exactly 3 tries
        clicks2: list[tuple[int, int]] = []
        res2 = await multiclick_loop(
            None,
            "Stubborn",
            settle_sec=0.0,
            max_attempts=3,
            _grab_fn=lambda: (same, (0, 0, 1920, 1080)),
            _locate_fn=lambda *a: {"found": True, "x": 400, "y": 400, "label": "Stubborn", "reason": "ok"},
            _click_fn=lambda px, py, *a: clicks2.append((px, py)),
        )
        self.assertEqual(len(clicks2), 3)
        self.assertEqual(res2["steps"][0]["attempts"], 3)
        self.assertFalse(res2["verified"])

    def test_homescreen_desktop_detection(self) -> None:
        from tools.multiclick_loop import _is_desktop_target, parse_multiclick_steps
        self.assertTrue(_is_desktop_target(parse_multiclick_steps("right click homescreen and click refresh")))
        self.assertTrue(_is_desktop_target(parse_multiclick_steps("right click desktop, click refresh")))
        self.assertFalse(_is_desktop_target(parse_multiclick_steps("click Settings, click Wi-Fi")))


class PaintDrawTests(unittest.IsolatedAsyncioTestCase):
    def test_paint_routing_and_builtin_sketches(self) -> None:
        from tools.paint_draw import build_paint_strokes
        for cmd in (
            "draw a house on paint",
            "draw star in paint app",
            "open paint and draw a car",
            "sketch a flower on ms paint",
        ):
            call = match_local_command(cmd, [])
            self.assertIsNotNone(call, f"Failed to match: {cmd}")
            self.assertEqual(call.name, "draw_on_paint")
        for shape in (
            "house", "sun", "stickman", "tree", "flower", "car", "circle", "star", "heart",
            "pentagon", "hexagon", "heptagon", "octagon", "cube", "cylinder", "cone", "pyramid",
            "crescent", "cloud", "cross", "checkmark", "lightning", "infinity", "crown",
            "envelope", "flag", "rocket", "balloon", "umbrella", "fish", "butterfly", "cat", "robot",
            "nike logo", "windows logo", "youtube logo", "instagram logo", "olympic rings",
            "peace sign", "triforce", "pokeball", "tesla logo", "apple logo",
        ):
            strokes = build_paint_strokes(shape, 500, 400, size=240)
            self.assertIsNotNone(strokes, shape)
            self.assertGreaterEqual(len(strokes), 1)

    async def test_draw_on_paint_executes_local_strokes(self) -> None:
        from tools.paint_draw import draw_on_paint
        captured: list = []
        res = await draw_on_paint(
            None,
            "house",
            size=260,
            _ensure_fn=lambda: (1234, (100, 200, 1200, 800)),
            _draw_fn=lambda strokes: (captured.extend(strokes) or len(strokes)),
        )
        self.assertTrue(res["verified"])
        self.assertEqual(res["source"], "local")
        self.assertEqual(len(captured), 5)

    def test_paint_typo_cleanup_and_open_paint_routing(self) -> None:
        from unittest.mock import patch
        from tools.paint_draw import _clean_subject, build_paint_strokes
        self.assertEqual(_clean_subject("a cicle in the center"), "circle")
        self.assertEqual(_clean_subject("analyse the screen , draw a circle in the centerr"), "circle")
        self.assertIsNotNone(build_paint_strokes("cicle in the center", 960, 560, size=260))
        with patch("tools.paint_draw._find_paint_hwnd", return_value=9999):
            call = match_local_command("draw a cicle in the center", [])
            self.assertIsNotNone(call)
            self.assertEqual(call.name, "draw_on_paint")
            call2 = match_local_command("analyse the screen , draw a circle in the centerr", [])
            self.assertIsNotNone(call2)
            self.assertEqual(call2.name, "draw_on_paint")


class PaintModeTests(unittest.IsolatedAsyncioTestCase):
    def test_scene_composer_and_mode_commands(self) -> None:
        pm = importlib.import_module("tools.paint_mode")
        self.assertEqual(pm.match_paint_mode_command("paint mode"), {"action": "start"})
        self.assertEqual(pm.match_paint_mode_command("stop drawing"), {"action": "stop_drawing"})
        self.assertEqual(pm.match_paint_mode_command("paint shortcuts"), {"action": "shortcuts"})
        pm._MODE_ACTIVE = True
        try:
            self.assertEqual(pm.match_paint_mode_command("use red"), {"action": "color", "value": "red"})
            self.assertEqual(pm.match_paint_mode_command("use fill bucket"), {"action": "tool", "value": "fill"})
            self.assertEqual(pm.match_paint_mode_command("clear canvas"), {"action": "canvas", "value": "clear"})
            self.assertEqual(pm.match_paint_mode_command("fill yellow"), {"action": "fill", "value": "yellow"})
            self.assertEqual(pm.match_paint_mode_command("write Hello"), {"action": "write", "value": "Hello"})
            self.assertEqual(pm.match_paint_mode_command("save drawing as art.png"), {"action": "save", "value": "art.png"})
            self.assertEqual(pm.match_paint_mode_command("new layer"), {"action": "canvas", "value": "new_layer"})
            self.assertEqual(pm.match_paint_mode_command("layers"), {"action": "uia_button", "value": "Layers"})
            self.assertEqual(pm.match_paint_mode_command("remove background"), {"action": "uia_button", "value": "Remove background"})
            self.assertEqual(pm.match_paint_mode_command("crop"), {"action": "canvas", "value": "crop"})
            self.assertEqual(pm.split_scene_objects("draw a house, a sun, and a tree"), ["house", "sun", "tree"])
            slots = pm.compose_scene_slots(3, (100, 200, 1300, 800))
            self.assertEqual(len(slots), 3)
            self.assertEqual(len({(s[0], s[1]) for s in slots}), 3)
            self.assertEqual(pm.match_paint_mode_command("exit paint mode"), {"action": "stop"})
        finally:
            pm._MODE_ACTIVE = False

    async def test_paint_mode_lifecycle_and_stop_event(self) -> None:
        pm = importlib.import_module("tools.paint_mode")
        r_status = await pm.paint_mode(None, action="status")
        self.assertTrue(r_status["verified"])
        r_sc = await pm.paint_mode(None, action="shortcuts")
        self.assertIn("Ctrl + Z", r_sc["final_reply"])
        r_halt = await pm.paint_mode(None, action="stop_drawing")
        self.assertTrue(pm.STOP_EVENT.is_set())
        self.assertTrue(r_halt["stopped"])
        r_off = await pm.paint_mode(None, action="stop")
        self.assertFalse(r_off["active"])
        pm.STOP_EVENT.clear()

    def test_paint_draw_modifiers(self) -> None:
        pm = importlib.import_module("tools.paint_mode")
        m1 = pm.parse_draw_modifiers("draw a big red heart on the top right")
        self.assertEqual((m1["color"], m1["size"], m1["position"], m1["subject"]), ("red", 420, "top right", "heart"))
        m2 = pm.parse_draw_modifiers("draw 3 yellow stars on the left")
        self.assertEqual((m2["count"], m2["color"], m2["position"], m2["subject"]), (3, "yellow", "left", "star"))
        m3 = pm.parse_draw_modifiers("draw a small blue cicle")
        self.assertEqual((m3["size"], m3["color"], m3["subject"]), (180, "blue", "circle"))

    def test_paint_extras_routing(self) -> None:
        pm = importlib.import_module("tools.paint_mode")
        pm._MODE_ACTIVE = True
        try:
            self.assertEqual(pm.match_paint_mode_command("shape oval"), {"action": "shape", "value": "oval"})
            self.assertEqual(pm.match_paint_mode_command("vector shape heart"), {"action": "shape", "value": "heart"})
            self.assertEqual(pm.match_paint_mode_command("brush calligraphy"), {"action": "brush_type", "value": "calligraphy"})
            self.assertEqual(pm.match_paint_mode_command("rotate 90"), {"action": "rotate", "value": "rotate 90"})
            self.assertEqual(pm.match_paint_mode_command("flip horizontal"), {"action": "rotate", "value": "flip horizontal"})
        finally:
            pm._MODE_ACTIVE = False


class MacroAndFastOcrTests(unittest.IsolatedAsyncioTestCase):
    def test_macro_command_routing_and_ocr_matcher(self) -> None:
        from tools.fast_ocr import match_ocr_words
        self.assertEqual(match_local_command("record macro demo", []).name, "macro_recorder")
        self.assertEqual(match_local_command("stop recording", []).args["action"], "stop")
        self.assertEqual(match_local_command("play macro demo", []).args["action"], "play")
        self.assertEqual(match_local_command("list macros", []).args["action"], "list")
        self.assertEqual(match_local_command("delete macro demo", []).args["action"], "delete")

        words = [
            {"t": "Save", "x": 100, "y": 50, "w": 40, "h": 20},
            {"t": "Changes", "x": 146, "y": 50, "w": 60, "h": 20},
            {"t": "Cancel", "x": 240, "y": 50, "w": 50, "h": 20},
        ]
        hit = match_ocr_words(words, "Save Changes")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["source"], "win_ocr")
        self.assertEqual(hit["x"], 153)
        self.assertEqual(hit["y"], 60)
        # Ambiguous duplicates must return None (safe)
        self.assertIsNone(match_ocr_words(words + [{"t": "Cancel", "x": 300, "y": 50, "w": 50, "h": 20}], "Cancel"))

    async def test_macro_status_and_empty_stop(self) -> None:
        mr = importlib.import_module("tools.macro_recorder")
        st = await mr.macro_recorder(None, action="status")
        self.assertTrue(st["verified"])
        sp = await mr.macro_recorder(None, action="stop")
        self.assertFalse(sp["recording"])

    def test_open_in_context_routing(self) -> None:
        self.assertEqual(match_local_command("open in terminal", []).name, "open_in_context")
        self.assertEqual(match_local_command("open in terminal", []).args["app"], "terminal")
        self.assertEqual(match_local_command("open terminal here", []).args["app"], "terminal")
        self.assertEqual(match_local_command("open in powershell", []).args["app"], "powershell")
        self.assertEqual(match_local_command("open cmd here", []).args["app"], "cmd")
        self.assertEqual(match_local_command("open in vs code", []).args["app"], "vscode")
        self.assertEqual(match_local_command("open in antigravity", []).args["app"], "antigravity")
        self.assertEqual(match_local_command("open in cursor", []).args["app"], "cursor")
        self.assertEqual(match_local_command("copy folder path", []).args["app"], "copy_path")


if __name__ == "__main__":
    unittest.main()
