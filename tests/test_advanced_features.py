"""Tests for Screen Recorder, Color Picker, Media Toolkit, QR Tool, Translator, File Ops, Hotkeys, Workspaces, and Mini Edge Orb."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDropEvent
from PyQt6.QtWidgets import QApplication

from core.config_manager import ConfigModel, FeaturesConfig
from core.local_commands import match_local_command
from tools.advanced_controls import launch_workspace, manage_files, send_hotkey
from tools.media_screen_tools import (
    encode_qr_matrix,
    media_toolkit,
    pick_color,
    qr_tool,
    record_screen,
    render_qr_png,
    translate_screen_or_text,
)
from tools.productivity_tools import manage_process
from tools.tool_registry import ToolContext


class AdvancedFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        cfg = ConfigModel()
        self.ctx = ToolContext(config=cfg.tools, features=cfg.features)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pure_python_qr_matrix_and_png(self) -> None:
        mat = encode_qr_matrix("https://hero.local/test")
        dim = len(mat)
        self.assertGreaterEqual(dim, 21)
        self.assertEqual(len(mat[0]), dim)
        # Verify top-left 7x7 finder outer ring + dark module at (dim-8, 8)
        self.assertTrue(mat[0][0] and mat[0][6] and mat[6][0] and mat[6][6])
        self.assertTrue(mat[dim - 8][8])

        out_png = self.tmp / "qr.png"
        with patch("tools.media_screen_tools.os.startfile"):
            res = asyncio.run(qr_tool(self.ctx, "generate", data="WIFI:S:Test;;", output_path=str(out_png)))
        self.assertTrue(res["verified"])
        self.assertTrue(out_png.exists())

    def test_color_picker_returns_hex_rgb_and_copies(self) -> None:
        fake_grab = Mock(pixel=Mock(return_value=(30, 144, 255)))  # BGR -> RGB(255, 144, 30)
        fake_sct = Mock()
        fake_sct.__enter__ = Mock(return_value=fake_sct)
        fake_sct.__exit__ = Mock(return_value=False)
        fake_sct.grab.return_value = fake_grab
        with (
            patch("tools.media_screen_tools.mss.mss", return_value=fake_sct),
            patch("tools.media_screen_tools.pyperclip.copy") as copy_mock,
        ):
            res = asyncio.run(pick_color(self.ctx, x=100, y=200, copy=True))
        self.assertEqual(res["hex"], "#FF901E")
        self.assertEqual(res["rgb"], "rgb(255, 144, 30)")
        copy_mock.assert_called_once_with("#FF901E")

    def test_media_toolkit_convert_compress_and_pdf(self) -> None:
        src = self.tmp / "photo.png"
        Image.new("RGB", (600, 400), (20, 120, 220)).save(src)
        conv = asyncio.run(media_toolkit(self.ctx, "convert_image", source=str(src), output_format="webp"))
        self.assertEqual(conv["converted_count"], 1)
        self.assertTrue((self.tmp / "photo.webp").exists())

        comp = asyncio.run(media_toolkit(self.ctx, "compress_image", source=str(src), quality=70, max_width=200))
        self.assertTrue(Path(comp["path"]).exists())
        with Image.open(comp["path"]) as im2:
            self.assertEqual(im2.width, 200)

        pdf_out = self.tmp / "bundle.pdf"
        pdf_res = asyncio.run(media_toolkit(self.ctx, "images_to_pdf", source=str(src), target=str(pdf_out)))
        self.assertTrue(pdf_res["verified"])
        self.assertTrue(pdf_out.exists())

    def test_screen_recorder_gif_and_status(self) -> None:
        fake_grab = Mock(width=100, height=80, bgra=bytes([0, 128, 255, 255] * (100 * 80)))
        fake_sct = Mock()
        fake_sct.__enter__ = Mock(return_value=fake_sct)
        fake_sct.__exit__ = Mock(return_value=False)
        fake_sct.monitors = [{"left": 0, "top": 0, "width": 100, "height": 80}, {"left": 0, "top": 0, "width": 100, "height": 80}]
        fake_sct.grab.return_value = fake_grab
        with (
            patch("tools.media_screen_tools.mss.mss", return_value=fake_sct),
            patch("tools.media_screen_tools._recordings_dir", return_value=self.tmp),
        ):
            res = asyncio.run(record_screen(self.ctx, action="record", duration_seconds=0.35, fps=6, format="gif"))
        self.assertTrue(res["verified"], res)
        self.assertTrue(Path(res["path"]).exists())
        st = asyncio.run(record_screen(self.ctx, action="status"))
        self.assertFalse(st["recording"])

    def test_qr_scan_and_translate_use_provider(self) -> None:
        img = self.tmp / "qr_screen.png"
        render_qr_png("hello", img, box_size=4)
        self.ctx.gemini = SimpleNamespace(
            ask_vision_or_text=AsyncMock(side_effect=["https://example.org", "Hola mundo"])
        )
        with patch("tools.media_screen_tools.pyperclip.copy") as copy_mock:
            scan = asyncio.run(qr_tool(self.ctx, "scan", image_path=str(img)))
        self.assertEqual(scan["decoded"], "https://example.org")
        copy_mock.assert_called_once_with("https://example.org")

        tr = asyncio.run(translate_screen_or_text(self.ctx, text="Hello world", target_language="Spanish"))
        self.assertEqual(tr["translation"], "Hola mundo")

    def test_manage_files_ops_and_recycle_bin(self) -> None:
        folder = self.tmp / "work"
        mk = asyncio.run(manage_files(self.ctx, "mkdir", destination=str(folder)))
        self.assertTrue(Path(mk["path"]).is_dir())
        f1 = folder / "a.txt"
        f1.write_text("hello world!" * 50, encoding="utf-8")

        renamed = asyncio.run(manage_files(self.ctx, "rename", source=str(f1), destination="b.txt"))
        f2 = Path(renamed["destination"])
        self.assertTrue(f2.exists())

        copied = asyncio.run(manage_files(self.ctx, "copy", source=str(f2), destination=str(self.tmp / "c.txt")))
        self.assertTrue(Path(copied["destination"]).exists())

        zipped = asyncio.run(manage_files(self.ctx, "zip", source=str(folder)))
        zip_path = Path(zipped["path"])
        self.assertTrue(zip_path.exists())
        unzipped = asyncio.run(manage_files(self.ctx, "unzip", source=str(zip_path), destination=str(self.tmp / "out")))
        self.assertGreaterEqual(unzipped["extracted_count"], 1)

        large = asyncio.run(manage_files(self.ctx, "largest_files", source=str(self.tmp)))
        self.assertGreater(len(large["files"]), 0)

        with patch("tools.advanced_controls.ctypes.windll.shell32.SHEmptyRecycleBinW", return_value=0) as emp:
            rb = asyncio.run(manage_files(self.ctx, "empty_recycle_bin"))
        self.assertTrue(rb["verified"])
        emp.assert_called_once()

    def test_send_hotkey_and_workspace_and_process_restart(self) -> None:
        with (
            patch("tools.advanced_controls._foreground_guard", return_value=(100, "Chrome")),
            patch("tools.advanced_controls.pyautogui.hotkey") as hk,
        ):
            res = asyncio.run(send_hotkey(self.ctx, "ctrl+shift+t"))
        self.assertEqual(res["keys"], "ctrl+shift+t")
        hk.assert_called_once_with("ctrl", "shift", "t")

        bad = asyncio.run(send_hotkey(self.ctx, "ctrl+alt+del"))
        self.assertIn("error", bad)

        with (
            patch("tools.productivity_tools._scan_processes_sync", return_value=[{"pid": 888888, "name": "explorer.exe", "ram_mb": 40.0}]),
            patch("psutil.Process") as proc_cls,
            patch("tools.productivity_tools.os.startfile") as start_mock,
        ):
            proc_cls.return_value.exe.return_value = r"C:\Windows\explorer.exe"
            rst = asyncio.run(manage_process(self.ctx, "restart", target="explorer"))
        self.assertEqual(rst["terminated_count"], 1)
        start_mock.assert_called_once_with(r"C:\Windows\explorer.exe")

        with patch("tools.advanced_controls.open_item", AsyncMock(return_value={"final_reply": "ok"})) as oi:
            ws = asyncio.run(launch_workspace(self.ctx, "study"))
        self.assertEqual(ws["workspace"], "study")
        oi.assert_awaited_once_with(self.ctx, "study docs")

    def test_local_matchers_and_mini_edge_orb(self) -> None:
        from ui.components.hud_widgets import MiniEdgeOrb
        from ui.spotlight_window import SpotlightWindow

        self.assertEqual(match_local_command("start screen recording").name, "record_screen")
        self.assertEqual(match_local_command("record screen for 10 seconds").args["duration_seconds"], 10.0)
        self.assertEqual(match_local_command("pick color").name, "pick_color")
        self.assertEqual(match_local_command("generate qr code for https://hero.ai").name, "qr_tool")
        self.assertEqual(match_local_command("scan qr code").args, {"action": "scan"})
        self.assertEqual(match_local_command("empty recycle bin").args, {"action": "empty_recycle_bin"})
        self.assertEqual(match_local_command("clean temp files").args, {"action": "clean_temp"})
        self.assertEqual(match_local_command("coding mode").args, {"workspace": "coding"})
        self.assertEqual(match_local_command("press ctrl+shift+t").args, {"keys": "ctrl+shift+t"})
        self.assertEqual(match_local_command("restart explorer").args, {"action": "restart", "target": "explorer"})
        self.assertEqual(match_local_command("translate clipboard to spanish").args["target_language"], "Spanish")

        orb = MiniEdgeOrb("right")
        sample = self.tmp / "dropped.txt"
        sample.write_text("hi", encoding="utf-8")
        dropped_batches: list = []
        orb.files_dropped.connect(dropped_batches.append)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(sample))])
        enter_ev = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        orb.dragEnterEvent(enter_ev)
        self.assertTrue(enter_ev.isAccepted())
        drop_ev = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        orb.dropEvent(drop_ev)
        self.assertEqual(len(dropped_batches), 1)
        orb.close()

        win = SpotlightWindow(ConfigModel().ui)
        live_events: list[bool] = []
        win.live_talk_toggled.connect(live_events.append)
        win.set_live_talk_enabled(True)
        self.assertTrue(win._live_btn.isChecked())
        win._live_btn.click()
        self.assertEqual(live_events, [False])
        win.close()

    def test_bluetooth_wifi_audio_and_delayed_commands(self) -> None:
        from core.local_commands import match_local_sequence
        from tools.advanced_controls import cancel_all_delayed_actions, schedule_action
        from tools.connectivity_audio import audio_devices, bluetooth_devices, wifi_devices

        self.addCleanup(cancel_all_delayed_actions)

        # 1. Local matchers (including 'in N sec' and 'switch mic and speacker to bt devices')
        self.assertEqual(match_local_command("available bluettoh devices").args, {"action": "scan"})
        self.assertEqual(match_local_command("connect bluetooth to rockerz").args, {"action": "connect", "device_name": "rockerz"})
        self.assertEqual(match_local_command("available wifi networks").args, {"action": "scan"})
        self.assertEqual(match_local_command("connect wifi to Ragavan_5G").args, {"action": "connect", "network_name": "ragavan_5g"})
        self.assertEqual(match_local_command("switch speacker to bluetooth").args, {"action": "switch_output", "device_name": "bluetooth"})
        self.assertEqual(match_local_command("switch mic to bt").args, {"action": "switch_input", "device_name": "bt"})
        seq_bt = match_local_sequence("switch mic and speacker to bt devices")
        self.assertIsNotNone(seq_bt)
        self.assertEqual(seq_bt[0].name, "audio_devices")
        self.assertEqual(seq_bt[0].args, {"action": "switch_both", "device_name": "bt"})

        delayed = match_local_command("switch tab in 10sec")
        self.assertIsNotNone(delayed)
        self.assertEqual(delayed.name, "schedule_action")
        self.assertEqual(delayed.args, {"command": "switch tab", "delay_seconds": 10.0})

        delayed_seq = match_local_sequence("after 5sec mute and minimize all")
        self.assertIsNotNone(delayed_seq)
        self.assertEqual(delayed_seq[0].name, "schedule_action")
        self.assertEqual(delayed_seq[0].args["delay_seconds"], 5.0)

        # 2. Bluetooth scan & connect mocked cleanly
        bt_lines = [
            "bt=1|1|BT#1|HARMONICS Twins S16",
            "bt=1|0|BT#2|Rockerz 255 Pro",
            "bt=0|0|BT#3|Nearby Buds",
            "count=3",
        ]
        with patch("tools.connectivity_audio._run_helper_lines", return_value=(bt_lines, 0)):
            bt_res = asyncio.run(bluetooth_devices(self.ctx, "scan"))
        self.assertTrue(bt_res["verified"])
        self.assertIn("HARMONICS Twins S16", bt_res["final_reply"])
        self.assertIn("Nearby Buds", bt_res["final_reply"])

        with (
            patch("tools.connectivity_audio._radio_command", return_value={"current": "on"}),
            patch("tools.connectivity_audio._run_helper_lines", return_value=(["name=Rockerz 255 Pro", "services_updated=2"], 0)),
        ):
            bt_conn = asyncio.run(bluetooth_devices(self.ctx, "connect", "rockerz"))
        self.assertTrue(bt_conn["verified"])
        self.assertIn("Rockerz 255 Pro", bt_conn["final_reply"])

        # 3. Wi-Fi scan & connect mocked cleanly
        fake_wifi = {
            "connected_ssid": "HomeWiFi",
            "signal": "92%",
            "state": "connected",
            "networks": [{"ssid": "HomeWiFi", "signal": "92%", "auth": "WPA2"}],
            "saved_profiles": ["HomeWiFi"],
        }
        with patch("tools.connectivity_audio._parse_wifi_state", return_value=fake_wifi):
            w_res = asyncio.run(wifi_devices(self.ctx, "list"))
        self.assertIn("HomeWiFi", w_res["final_reply"])

        with (
            patch("tools.connectivity_audio._radio_command", return_value={"current": "on"}),
            patch("tools.connectivity_audio._parse_wifi_state", return_value=fake_wifi),
            patch("tools.connectivity_audio._netsh_wlan", return_value=("Connection request was completed successfully.", 0)) as nw,
        ):
            w_conn = asyncio.run(wifi_devices(self.ctx, "connect", "homewifi"))
        self.assertTrue(w_conn["verified"])
        nw.assert_called_once_with("connect", "name=HomeWiFi")

        # 4. Audio speaker & mic switching mocked cleanly
        aud_lines = [
            "device=output|1|out_realtek|Speaker (Realtek(R) Audio)",
            "device=output|0|out_bt|Headphones (2- HARMONICS Twins S16)",
            "device=input|1|in_intel|Microphone Array (Intel)",
            "device=input|0|in_bt|Headset (2- HARMONICS Twins S16)",
        ]
        with patch("tools.connectivity_audio._run_helper_lines", side_effect=[(aud_lines, 0), (["switched=true"], 0), (["switched=true"], 0)]) as helper:
            a_res = asyncio.run(audio_devices(self.ctx, "switch_both", "bt"))
        self.assertTrue(a_res["verified"])
        self.assertIn("HARMONICS Twins S16", a_res["final_reply"])
        self.assertEqual(helper.call_count, 3)

        # 5. Delayed execution runs callback after exact wait
        async def _verify_delay():
            ran = []
            notified = []
            ctx_d = ToolContext(config=ConfigModel().tools, features=ConfigModel().features)
            ctx_d.schedule_run = AsyncMock(side_effect=lambda c: (ran.append(c), {"final_reply": f"Ran {c}"})[1])
            ctx_d.notify = lambda t, m: notified.append((t, m))
            res = await schedule_action(ctx_d, "switch tab", 0.05)
            self.assertTrue(res["scheduled"])
            await asyncio.sleep(0.15)
            self.assertEqual(ran, ["switch tab"])
            self.assertEqual(len(notified), 1)

        asyncio.run(_verify_delay())

    def test_jarvis_pc_awareness_and_full_controls(self) -> None:
        import json
        from core.ai_router import AIRouter
        from core.config_manager import ConfigModel
        from core.local_commands import match_local_command
        from tools.jarvis_pc import get_pc_profile_summary, inspect_pc, pc_control
        from tools.tool_registry import ToolRegistry

        # 1. Local command matchers
        self.assertEqual(match_local_command("jarvis status").args, {"scope": "overview"})
        self.assertEqual(match_local_command("check drives").args, {"scope": "storage"})
        self.assertEqual(match_local_command("check gpu").args, {"scope": "gpu"})
        self.assertEqual(match_local_command("dark mode").args, {"action": "dark_mode"})
        self.assertEqual(match_local_command("kill port 8080").args, {"action": "kill_port", "target": "8080"})
        self.assertEqual(match_local_command("extend screen").args, {"action": "display_mode", "target": "extend"})
        self.assertEqual(match_local_command("winget search python").args, {"action": "winget_search", "target": "python"})
        self.assertEqual(match_local_command("update all apps").args, {"action": "winget_upgrade", "target": "all"})

        # 2. Cached profile summary + cache_only non-blocking path
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            cache_file = root_dir / "pc_profile.json"
            cache_file.write_text(
                json.dumps({
                    "updated_at": 9999999999.0,
                    "manufacturer": "HP",
                    "model": "HP Laptop 15s",
                    "os": "Windows 11",
                    "build": "26340",
                    "cpu": "Intel Core i3-1115G4",
                    "cores": 2,
                    "threads": 4,
                    "ram_total_gb": 8.0,
                    "gpus": [{"name": "Intel UHD Graphics", "driver": "31.0", "vram_mb": 1024}],
                    "drives": [{"drive": "C:", "free_gb": 50.0, "total_gb": 200.0}],
                    "software_count": 42,
                }),
                encoding="utf-8",
            )
            import tools.jarvis_pc as jpc

            orig_cache = jpc._PROFILE_CACHE
            try:
                jpc._PROFILE_CACHE = None
                summary = get_pc_profile_summary(root_dir, cache_only=True)
                self.assertIn("HP Laptop 15s", summary)
                self.assertIn("Intel Core i3-1115G4", summary)
                self.assertIn("Intel UHD Graphics", summary)
                self.assertIn("42", summary)

                # AIRouter prompt always includes PC buddy awareness and live PC info
                cfg = ConfigModel()
                mem = SimpleNamespace(data_dir=root_dir, get_facts=lambda: {})
                router = AIRouter(cfg, ToolRegistry(), mem)
                prompt_on = router._system_prompt([])
                self.assertIn("Helpful PC buddy", prompt_on)
                self.assertIn("HP Laptop 15s", prompt_on)
            finally:
                jpc._PROFILE_CACHE = orig_cache

        # Plain-language short error formatting
        self.assertIn("normal everyday person", prompt_on)
        short = AIRouter._plain_short_error("Traceback (most recent call last):\n  File x\nError details here")
        self.assertNotIn("\n", short)
        self.assertEqual(short, "Traceback (most recent call last):")
        noisy_code = AIRouter._plain_short_error("App failed (code 1)\nsecond line details")
        self.assertEqual(noisy_code, "App failed")

        # 3. Real storage inspection + mocked ports/battery/wifi inspection
        st = asyncio.run(inspect_pc(self.ctx, "storage"))
        self.assertTrue(st["verified"])
        self.assertIn("Storage drives:", st["final_reply"])

        fake_conn = SimpleNamespace(status="LISTEN", type=1, laddr=SimpleNamespace(port=8123), pid=4321)
        fake_proc = Mock()
        fake_proc.name.return_value = "python.exe"
        with (
            patch("tools.jarvis_pc.psutil.net_connections", return_value=[fake_conn]),
            patch("tools.jarvis_pc.psutil.Process", return_value=fake_proc),
        ):
            ports = asyncio.run(inspect_pc(self.ctx, "ports", "8123"))
        self.assertTrue(ports["verified"])
        self.assertIn(":8123 -> python.exe", ports["final_reply"])

        # 4. pc_control power_plan / kill_port / winget_search mocked cleanly
        fake_power = SimpleNamespace(
            returncode=0,
            stdout="Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced) *",
            stderr="",
        )
        with patch("tools.jarvis_pc.subprocess.run", return_value=fake_power):
            pw = asyncio.run(pc_control(self.ctx, "power_plan", "status"))
        self.assertTrue(pw["verified"])
        self.assertEqual(pw["active"], "Balanced")

        with (
            patch("tools.jarvis_pc.psutil.net_connections", return_value=[fake_conn]),
            patch("tools.jarvis_pc.psutil.Process", return_value=fake_proc),
        ):
            kp = asyncio.run(pc_control(self.ctx, "kill_port", "8123"))
        self.assertTrue(kp["verified"])
        fake_proc.terminate.assert_called_once()

        fake_wg = SimpleNamespace(returncode=0, stdout="Python 3.12  Python.Python.3.12", stderr="")
        with patch("tools.jarvis_pc.subprocess.run", return_value=fake_wg):
            wg = asyncio.run(pc_control(self.ctx, "winget_search", "python"))
        self.assertTrue(wg["verified"])
        self.assertIn("Python.Python.3.12", wg["final_reply"])

    def test_skydive_overlay_and_autopilot_loop(self) -> None:
        import io
        from PIL import Image
        from tools.skydive import is_skydive_active, request_skydive_stop, skydive_overlay, skydive_pilot
        from ui.skydive_overlay import SkydiveOverlay

        # 1. Local matchers
        self.assertEqual(match_local_command("skydive open chrome settings").args, {"goal": "open chrome settings"})
        self.assertEqual(match_local_command("highlight submit button").args, {"action": "highlight", "target": "submit"})
        self.assertEqual(match_local_command("point to wifi").args, {"action": "highlight", "target": "wifi"})
        self.assertEqual(match_local_command("clear highlights").args, {"action": "clear"})
        self.assertEqual(match_local_command("stop skydive").args, {"action": "stop"})

        # 2. Click-through transparent Qt overlay renders cleanly offscreen
        ov = SkydiveOverlay()
        try:
            self.assertTrue(bool(ov.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            ov.show_highlight((100, 120, 260, 180), label="Settings", banner="Skydive · Step 1/4", duration_ms=1000)
            ov.repaint()
            ov.set_banner("Skydive · Step 2/4")
            ov.clear()
            self.assertTrue(ov.isHidden())
        finally:
            ov.close()

        # 3. Mocked screen capture + Gemini region highlight & multi-step autopilot
        img_buf = io.BytesIO()
        Image.new("RGB", (800, 600), (20, 25, 40)).save(img_buf, format="JPEG")
        fake_grab = (img_buf.getvalue(), 800, 600, (0, 0, 1920, 1080))
        events = []
        mock_gem = Mock()
        mock_gem.locate_region = AsyncMock(return_value={"x": 400, "y": 300, "x1": 360, "y1": 280, "x2": 440, "y2": 320, "label": "Save"})
        mock_gem.plan_screen_step = AsyncMock(side_effect=[
            {"status": "act", "action": "click", "x": 400, "y": 300, "reason": "Click Save"},
            {"status": "done", "reason": "Saved the form."},
        ])
        sky_feats = ConfigModel().features
        sky_feats.skydive_overlay = True
        ctx_sky = ToolContext(config=ConfigModel().tools, features=sky_feats, gemini=mock_gem)
        ctx_sky.overlay_control = lambda act, data: events.append((act, data))

        with patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_grab)):
            hl = asyncio.run(skydive_overlay(ctx_sky, "highlight", "Save button"))
        self.assertTrue(hl["verified"])
        self.assertEqual(events[0][0], "highlight")

        events.clear()
        with (
            patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_grab)),
            patch("tools.skydive._run_step_input_sync", return_value=(960, 540)),
            patch("tools.skydive.pyautogui.position", return_value=(960, 540)),
        ):
            res = asyncio.run(skydive_pilot(ctx_sky, "Click Save on the form", max_steps=4))
        self.assertTrue(res["verified"])
        self.assertEqual(res["steps"], 1)
        self.assertIn("Saved the form", res["final_reply"])
        self.assertFalse(is_skydive_active())
        self.assertEqual(events[-1][0], "clear")

        # 4. Mouse takeover detection pauses cleanly on next step
        mock_gem.plan_screen_step = AsyncMock(side_effect=[
            {"status": "act", "action": "click", "x": 400, "y": 300, "reason": "Click Save"},
            {"status": "done", "reason": "Done"},
        ])
        with (
            patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_grab)),
            patch("tools.skydive._run_step_input_sync", return_value=(960, 540)),
            patch("tools.skydive.pyautogui.position", return_value=(100, 100)),
        ):
            takeover = asyncio.run(skydive_pilot(ctx_sky, "Mouse takeover test", max_steps=4))
        self.assertTrue(takeover.get("stopped"))
        self.assertIn("mouse", takeover["final_reply"].lower())

        # 5. Mid-run abort stops before executing next step
        mock_gem.plan_screen_step = AsyncMock(side_effect=lambda *a, **kw: (request_skydive_stop(), {"status": "act", "action": "click", "x": 100, "y": 100})[1])
        with patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_grab)):
            stopped = asyncio.run(skydive_pilot(ctx_sky, "Interrupted task", max_steps=4))
        self.assertTrue(stopped.get("stopped"))

    def test_expanded_pc_control_actions_and_matchers(self) -> None:
        from tools.jarvis_pc import pc_control

        # 1. Local matchers
        self.assertEqual(match_local_command("mute mic").args, {"action": "mic_mute"})
        self.assertEqual(match_local_command("unmute mic").args, {"action": "mic_unmute"})
        self.assertEqual(match_local_command("set mic volume 75%").args, {"action": "mic_volume", "target": "75"})
        self.assertEqual(match_local_command("show hidden files").args, {"action": "hidden_files", "target": "on"})
        self.assertEqual(match_local_command("hide desktop icons").args, {"action": "desktop_icons", "target": "off"})
        self.assertEqual(match_local_command("do not disturb on").args, {"action": "notifications", "target": "off"})
        self.assertEqual(match_local_command("battery saver on").args, {"action": "battery_saver", "target": "on"})
        self.assertEqual(match_local_command("screen timeout 10 min").args, {"action": "screen_timeout", "target": "10"})
        self.assertEqual(match_local_command("mouse speed 12").args, {"action": "mouse_speed", "target": "12"})
        self.assertEqual(match_local_command("disable startup spotify").args, {"action": "startup_disable", "target": "spotify"})
        self.assertEqual(match_local_command("eject drive F").args, {"action": "eject_drive", "target": "F"})
        self.assertEqual(match_local_command("run hero as admin").args, {"action": "relaunch_as_admin"})

        # 2. Mic helper execution (mocked), wallpaper missing guard, and timeout/eject/battery saver
        with patch("tools.system_actions._run_helper", return_value=({"current": "80", "muted": "true"}, 0)) as rh:
            mic = asyncio.run(pc_control(self.ctx, "mic_mute"))
        self.assertTrue(mic["verified"])
        self.assertTrue(mic["mic_muted"])
        rh.assert_called_once_with("mic", "mute")

        fake_ok = SimpleNamespace(returncode=0, stdout="OK", stderr="")
        with patch("tools.jarvis_pc.subprocess.run", return_value=fake_ok) as srun:
            bs = asyncio.run(pc_control(self.ctx, "battery_saver", "on"))
            st = asyncio.run(pc_control(self.ctx, "screen_timeout", "15"))
            ej = asyncio.run(pc_control(self.ctx, "eject_drive", "F"))
        self.assertTrue(bs["verified"])
        self.assertTrue(st["verified"])
        self.assertEqual(st["minutes"], 15)
        self.assertTrue(ej["verified"])
        self.assertGreaterEqual(srun.call_count, 4)

        bad_wall = asyncio.run(pc_control(self.ctx, "set_wallpaper", r"Z:\nonexistent\missing.png"))
        self.assertIn("error", bad_wall)

    def test_unrestricted_multitasking_chains_waits_and_shorthands(self) -> None:
        from core.local_commands import match_local_sequence
        from tools.advanced_controls import schedule_action

        # 1. Multi-app launch & close shorthands
        open_multi = match_local_sequence("open chrome, vscode and notepad")
        self.assertEqual([c.args["app_name"] for c in open_multi], ["chrome", "vscode", "notepad"])
        close_multi = match_local_sequence("close chrome and notepad")
        self.assertEqual([(c.args["action"], c.args["target"]) for c in close_multi], [("close", "chrome"), ("close", "notepad")])

        # 2. Same-tool distinct ops ("and" without commas) + contradiction guard still active
        same_tool_and = match_local_sequence("open chrome and open vscode")
        self.assertEqual([c.args["app_name"] for c in same_tool_and], ["chrome", "vscode"])
        self.assertIsNone(match_local_sequence("maximize and minimize"))

        # 3. Inline wait steps + arrow/numbered chains mixing new PC controls & Skydive
        seq_wait = match_local_sequence("mute mic -> wait 2sec -> dark mode -> highlight search button")
        self.assertIsNotNone(seq_wait)
        self.assertEqual([c.name for c in seq_wait], ["pc_control", "schedule_action", "pc_control", "skydive_overlay"])
        self.assertEqual(seq_wait[1].args, {"command": "__wait__", "delay_seconds": 2.0})

        numbered = match_local_sequence("1. hide desktop icons 2. flush dns 3. connect bluetooth to rockerz")
        self.assertIsNotNone(numbered)
        self.assertEqual([c.name for c in numbered], ["pc_control", "pc_control", "bluetooth_devices"])

        # Two tasks one-by-one phrasing, task labels, pronoun handoff, and item clicking
        one_by_one = match_local_sequence("do two tasks one by one: first open notepad then type hello")
        self.assertIsNotNone(one_by_one)
        self.assertEqual([c.name for c in one_by_one], ["launch_application", "type_text"])
        self.assertEqual(one_by_one[1].args["text"], "hello")

        task_labels = match_local_sequence("task 1: open chrome, task 2: click the first video")
        self.assertIsNotNone(task_labels)
        self.assertEqual([c.name for c in task_labels], ["launch_application", "click_object"])
        self.assertEqual(task_labels[1].args["object_name"], "first video")

        seq_pronoun = match_local_sequence("open chrome then maximize it")
        self.assertIsNotNone(seq_pronoun)
        self.assertEqual([c.name for c in seq_pronoun], ["launch_application", "control_window"])
        self.assertEqual(seq_pronoun[1].args["target"], "chrome")

        # Hybrid Combine AI splitter: leading local step + trailing AI task
        from core.local_commands import split_hybrid_sequence
        from ui.components.markdown_view import MarkdownView

        hybrid = split_hybrid_sequence("open notepad and write a short welcome note")
        self.assertIsNotNone(hybrid)
        lead_calls, tail_prompt = hybrid
        self.assertEqual([c.name for c in lead_calls], ["launch_application"])
        self.assertEqual(lead_calls[0].args["app_name"], "notepad")
        self.assertEqual(tail_prompt, "write a short welcome note")
        self.assertIsNone(split_hybrid_sequence("maximize and minimize"))

        # Multi-line replies preserve line breaks cleanly in MarkdownView
        md_preserved = MarkdownView._preserve_line_breaks("First line\nSecond line")
        self.assertIn("First line  \nSecond line", md_preserved)

        # End-to-end Hybrid Combine AI routing: local step 1 + valid turn handoff to Gemini
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from core.ai_router import AIRouter
        from core.config_manager import ConfigModel
        from core.events import StreamDone, TextDelta

        async def _verify_hybrid_router():
            cfg = ConfigModel()
            cfg.gemini.api_key = "test-key"
            cfg.features.combine_ai = True
            registry = Mock()
            registry.names = ["launch_application"]
            registry.gemini_declarations = Mock(return_value=[])
            registry.ollama_tools = Mock(return_value=[])
            registry.execute = AsyncMock(return_value={"verified": True, "final_reply": "Opened Notepad."})
            mem = Mock()
            mem.get_facts = Mock(return_value={})
            mem.recall = AsyncMock(return_value=[])
            mem.schedule_exchange = Mock()
            router = AIRouter(cfg, registry, mem)

            async def _fake_stream(history, system, tools):
                yield TextDelta("Here is your welcome note.")
                yield StreamDone(model="gemini-test")

            fake_gemini = Mock()
            fake_gemini.active_model = "gemini-test"
            fake_gemini.stream = Mock(side_effect=_fake_stream)
            router._gemini = fake_gemini
            replies = []
            router.finished.connect(replies.append)
            with patch("tools.jarvis_pc.get_pc_profile_summary", return_value=""):
                await router.send("open notepad and write a short welcome note")
            registry.execute.assert_awaited_once()
            self.assertEqual(registry.execute.await_args.args[0], "launch_application")
            self.assertEqual(replies[-1], "Here is your welcome note.")
            sent_history = fake_gemini.stream.call_args.args[0]
            self.assertEqual(sent_history[-1].text, "write a short welcome note")
            self.assertEqual(sent_history[-2].role, "assistant")

        asyncio.run(_verify_hybrid_router())

        # Continuous Live Talk & Self-Training tests
        import tempfile
        from core.memory_store import MemoryStore
        from core.events import ToolCall

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            cfg_m = ConfigModel()
            cfg_m.features.self_training = True
            mem_real = MemoryStore(cfg_m.memory, Path(tmpdir))
            try:
                async def _verify_self_training():
                    reg = Mock()
                    reg.names = ["launch_application"]
                    reg.gemini_declarations = Mock(return_value=[])
                    reg.ollama_tools = Mock(return_value=[])
                    reg.execute = AsyncMock(return_value={"verified": True, "final_reply": "Opened Notepad."})
                    router = AIRouter(cfg_m, reg, mem_real)
                    router.set_live_apps([{"name": "Explorer", "category": "explorer", "hwnd": 42, "is_active": True}])

                    async def _ai_notepad(history, system, tools):
                        yield ToolCall(name="launch_application", args={"app_name": "notepad"}, call_id="c1")
                        yield StreamDone(model="gemini-test")

                    fake_gem = Mock()
                    fake_gem.active_model = "gemini-test"
                    fake_gem.stream = Mock(side_effect=_ai_notepad)
                    router._gemini = fake_gem

                    # Turn 1 & 2 train the habit via AI
                    await router.send("launch writing pad")
                    await router.send("launch writing pad")
                    self.assertEqual(fake_gem.stream.call_count, 2)

                    # Turn 3 recalls self-trained pattern locally in 0ms without Gemini!
                    await router.send("launch writing pad")
                    self.assertEqual(fake_gem.stream.call_count, 2)
                    self.assertIn("launch writing pad", mem_real.get_learned_summary())

                    # Correction invalidates the habit safely
                    mem_real.record_user_correction("launch writing pad", "no i meant wordpad")
                    self.assertIsNone(mem_real.match_learned_pattern("launch writing pad", "explorer"))

                asyncio.run(_verify_self_training())
            finally:
                mem_real.close()

        # 4. Inline __wait__ executes cleanly without sleeping for a real external command
        w_res = asyncio.run(schedule_action(self.ctx, "__wait__", 0.02))
        self.assertTrue(w_res["verified"])
        self.assertEqual(w_res["waited"], 0.02)

    def test_bob_notch_island_ai_cursor_and_coding_sessions(self) -> None:
        from tools.notch_features import coding_sessions
        from ui.notch_island import TopNotchIsland
        from ui.skydive_overlay import SkydiveOverlay

        # 1. Local matchers
        self.assertEqual(match_local_command("coding sessions").args, {"action": "list"})
        self.assertEqual(match_local_command("focus cursor").args, {"action": "focus", "target": "cursor"})
        self.assertEqual(match_local_command("show notch").args, {"action": "notch_show"})
        self.assertEqual(match_local_command("hide notch").args, {"action": "notch_hide"})

        # 2. Top-only movable TopNotchIsland + Notch-attached compact Hero Chat offscreen test
        notch = TopNotchIsland()
        try:
            self.assertEqual(notch.height(), notch._COLLAPSED_H)
            notch.set_coding_sessions([{"name": "VS Code", "title": "hero - VS Code", "hwnd": 101, "memory_mb": 210.0, "kind": "ide"}])
            notch.set_stats_summary("RAM 55%")
            notch.set_voice_state("recording", 0.8)
            notch.set_status("Skydive · Step 1", busy=True)
            notch._tick()
            notch.repaint()
            self.assertGreater(notch._smooth_level, 0.0)
            moved_pos = []
            notch.position_changed.connect(lambda x, y: moved_pos.append((x, y)))
            notch.set_custom_position(220, 140)
            # Even when a non-zero Y is requested, Notch stays locked along the top edge
            self.assertTrue(notch._is_top_docked())
            self.assertEqual(notch.x(), 220)
            self.assertEqual(notch.y(), notch.screen().geometry().top())
            notch._expand()
            self.assertEqual(notch.height(), notch._EXPANDED_H)
            cmds = []
            notch.command_submitted.connect(cmds.append)
            notch._cmd_input.setText("dark mode")
            notch._submit_cmd()
            self.assertEqual(cmds, ["dark mode"])
            notch.repaint()
            notch._collapse()
            self.assertEqual(notch.height(), notch._COLLAPSED_H)
            notch.snap_top_center(emit_signal=True)
            self.assertEqual(moved_pos[-1], (-1, -1))

            # Combined borderless Notch+Chat SpotlightWindow (540x400 flush to top Notch edge)
            from PyQt6.QtCore import QRect
            from core.config_manager import UIConfig
            from ui.spotlight_window import SpotlightWindow

            cfg = UIConfig(width=540, max_height=400, dock_side="center", fade_ms=0, auto_hide=False)
            hud = SpotlightWindow(cfg)
            try:
                anchor = QRect(300, notch.screen().geometry().top(), notch._COLLAPSED_W, notch._COLLAPSED_H)
                hud.set_notch_anchor(anchor)
                hud.show_animated()
                QApplication.processEvents()
                self.assertEqual(hud.width(), 540 + 28)
                self.assertGreaterEqual(hud.height(), 400)
                self.assertLessEqual(hud.height(), 400 + 14)
                self.assertLessEqual(hud._input.height(), 30)
                self.assertEqual(hud.y(), notch.screen().geometry().top())
                self.assertAlmostEqual(hud.geometry().center().x(), anchor.center().x(), delta=2)
                moved_anchor = QRect(380, notch.screen().geometry().top(), notch._COLLAPSED_W, notch._COLLAPSED_H)
                hud.follow_notch(moved_anchor)
                QApplication.processEvents()
                self.assertAlmostEqual(hud.geometry().center().x(), moved_anchor.center().x(), delta=2)

                # Verify minimal Notch+Chat visible controls fit cleanly without overlaps
                c = hud._container
                controls = [
                    hud._orb, hud._provider_badge, hud._history_btn, hud._new_chat_btn,
                    hud._settings_btn, hud._apps_dot_btn, hud._wake_btn, hud._mic_btn,
                    hud._input, hud._snip_btn, hud._read_btn, hud._attach_btn,
                    hud._live_btn, hud._send_btn,
                ]
                self.assertIsNone(hud._shadow_effect)
                self.assertLess(hud._apps_dot_btn.x(), hud._attach_btn.x())
                rects = []
                for ctrl in controls:
                    self.assertTrue(ctrl.isVisible(), f"{type(ctrl).__name__} should be visible")
                    r = QRect(ctrl.mapTo(c, ctrl.rect().topLeft()), ctrl.size())
                    self.assertGreater(r.width(), 0)
                    self.assertGreater(r.height(), 0)
                    self.assertTrue(c.contentsRect().contains(r), f"{type(ctrl).__name__} {r} outside {c.contentsRect()}")
                    for oc, or_ in rects:
                        self.assertFalse(r.intersects(or_), f"{type(ctrl).__name__} {r} overlaps {type(oc).__name__} {or_}")
                    rects.append((ctrl, r))
            finally:
                hud.close()
        finally:
            notch.close()

        # 4. Live Running Apps Dot (bottom-left corner), popup switcher & active-app command prep
        from tools.notch_features import describe_app_command_context, scan_running_apps_sync
        from ui.apps_dock_dot import LiveAppsDot

        fake_apps = [
            {"name": "Chrome", "exe": "chrome.exe", "category": "browser", "pid": 1001, "hwnd": 555, "title": "YouTube - Google Chrome", "memory_mb": 340.0, "is_active": True},
            {"name": "VS Code", "exe": "code.exe", "category": "ide", "pid": 1002, "hwnd": 556, "title": "hero - Visual Studio Code", "memory_mb": 420.0, "is_active": False},
        ]
        ctx_text = describe_app_command_context(fake_apps)
        self.assertIn("Chrome", ctx_text)
        self.assertIn("browser tabs", ctx_text)
        self.assertIn("VS Code", ctx_text)

        live_scanned = scan_running_apps_sync(5)
        self.assertIsInstance(live_scanned, list)

        dot = LiveAppsDot()
        try:
            dot.show()
            QApplication.processEvents()
            scr_geo = dot.screen().availableGeometry()
            self.assertLessEqual(dot.x(), scr_geo.left() + 30)
            self.assertGreaterEqual(dot.y(), scr_geo.bottom() - dot.height() - 30)
            dot.set_apps(fake_apps)
            dot.toggle_popup()
            QApplication.processEvents()
            self.assertTrue(dot.popup.isVisible())
            self.assertIn("Chrome", dot.popup._prep_lbl.text())
            self.assertEqual(dot.popup._count_lbl.text(), "2 live")
            selected = []
            dot.app_selected.connect(selected.append)
            dot.popup._select(555)
            self.assertFalse(dot.popup.isVisible())
            self.assertEqual(selected, [555])
        finally:
            dot.close()

        # 3. Animated Bob-style Ghost AI Cursor on SkydiveOverlay
        ov = SkydiveOverlay()
        try:
            ov.move_ai_cursor(320, 240, tag="Hero", banner="Skydive · Step 1")
            ov.repaint()
            self.assertIsNotNone(ov._cursor_pos)
            ov.clear()
            self.assertIsNone(ov._cursor_pos)
        finally:
            ov.close()

        # 4. coding_sessions list & focus (mocked cleanly)
        fake_sessions = [
            {"name": "Cursor", "kind": "ai-ide", "pid": 111, "hwnd": 222, "title": "main.py - Cursor", "memory_mb": 340.0},
        ]
        with (
            patch("tools.notch_features.scan_coding_sessions_sync", return_value=fake_sessions),
            patch("tools.notch_features.focus_coding_hwnd_sync", return_value={"focused": "main.py - Cursor", "hwnd": 222, "verified": True, "final_reply": "Focused main.py - Cursor."}),
        ):
            ls = asyncio.run(coding_sessions(self.ctx, "list"))
            fc = asyncio.run(coding_sessions(self.ctx, "focus", "cursor"))
        self.assertTrue(ls["verified"])
        self.assertIn("Cursor", ls["final_reply"])
        self.assertTrue(fc["verified"])

    def test_freefall_background_dry_run_guide_and_multi_provider_vision(self) -> None:
        import io
        from PIL import Image
        from core.compat_client import OpenAICompatClient
        from core.config_manager import CompatAIConfig, ConfigModel
        from tools.skydive import skydive_pilot

        # 1. Local mode matchers (Background, Dry-Run, Guide)
        bg = match_local_command("background mode click reply in Chrome")
        self.assertEqual(bg.name, "skydive_pilot")
        self.assertEqual(bg.args, {"goal": "click reply", "mode": "background", "target": "Chrome"})

        dry = match_local_command("dry run submit settings form")
        self.assertEqual(dry.args, {"goal": "submit settings form", "mode": "dry_run"})

        gd = match_local_command("guide me to turn on hotspot")
        self.assertEqual(gd.args, {"goal": "turn on hotspot", "mode": "guide"})

        # 2. Background mode drives target window via _post_background_input_sync WITHOUT touching pyautogui
        img_buf = io.BytesIO()
        Image.new("RGB", (640, 480), (15, 20, 30)).save(img_buf, format="JPEG")
        fake_win_grab = (img_buf.getvalue(), 640, 480, (100, 100, 800, 600))
        mock_planner = AsyncMock(side_effect=[
            {"status": "act", "action": "click", "x": 320, "y": 240, "reason": "Click Play"},
            {"status": "done", "reason": "Clicked Play in background."},
        ])
        ctx_bg = ToolContext(config=ConfigModel().tools, features=ConfigModel().features, target_hwnd=12345)
        ctx_bg.vision_planner = mock_planner

        with (
            patch("tools.skydive._resolve_background_hwnd", return_value=(12345, "Notepad")),
            patch("tools.skydive._capture_window_jpeg_sync", return_value=fake_win_grab),
            patch("tools.skydive._post_background_input_sync", return_value=True) as post_fn,
            patch("tools.skydive.pyautogui.click") as real_click,
        ):
            res_bg = asyncio.run(skydive_pilot(ctx_bg, "Click Play", mode="background", target="Notepad", max_steps=4))
        self.assertTrue(res_bg["verified"])
        self.assertEqual(res_bg["mode"], "background")
        post_fn.assert_called_once()
        real_click.assert_not_called()

        # 3. Dry-run and Guide modes plan & highlight without sending any OS input
        mock_dry = AsyncMock(side_effect=[
            {"status": "act", "action": "click", "x": 200, "y": 150, "reason": "Open Menu"},
            {"status": "done", "reason": "Finished preview"},
        ])
        ctx_dry = ToolContext(config=ConfigModel().tools, features=ConfigModel().features)
        ctx_dry.vision_planner = mock_dry
        with (
            patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_win_grab)),
            patch("tools.skydive._run_step_input_sync") as run_inp,
        ):
            res_dry = asyncio.run(skydive_pilot(ctx_dry, "Open Menu", mode="dry_run", max_steps=3))
        self.assertTrue(res_dry["verified"])
        self.assertIn("[DRY RUN]", res_dry["final_reply"])
        run_inp.assert_not_called()

        ctx_guide = ToolContext(config=ConfigModel().tools, features=ConfigModel().features)
        ctx_guide.vision_planner = AsyncMock(return_value={"status": "act", "action": "click", "x": 150, "y": 120, "reason": "Click Hotspot"})
        with (
            patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_win_grab)),
            patch("tools.skydive._run_step_input_sync") as run_inp2,
        ):
            res_gd = asyncio.run(skydive_pilot(ctx_guide, "Turn on hotspot", mode="guide", max_steps=3))
        self.assertTrue(res_gd["verified"])
        self.assertEqual(res_gd["mode"], "guide")
        run_inp2.assert_not_called()

        # 4. OpenAICompatClient configuration & message/tool translation check
        ccfg = CompatAIConfig(enabled=True, base_url="http://127.0.0.1:1234/v1", model="qwen2.5-vl")
        client = OpenAICompatClient(ccfg)
        self.assertTrue(client.configured)
        self.assertEqual(client._endpoint(), "http://127.0.0.1:1234/v1/chat/completions")

    def test_uia_offline_highlight_self_training_v2_and_trailing_hybrid(self) -> None:
        import tempfile
        from core.ai_router import AIRouter
        from core.config_manager import ConfigModel
        from core.events import StreamDone, TextDelta, ToolCall
        from core.local_commands import split_hybrid_sequence, split_trailing_hybrid
        from core.memory_store import MemoryStore
        from tools.skydive import skydive_overlay

        # 1. Offline UIA highlight works without Gemini API key
        events = []
        ctx_uia = ToolContext(config=ConfigModel().tools, features=ConfigModel().features, gemini=None)
        ctx_uia.overlay_control = lambda act, data: events.append((act, data))
        uia_hit = {"x": 310, "y": 215, "rect": (260, 195, 100, 40), "type": "Button", "label": "Apply", "score": 108, "source": "uia"}
        with patch("tools.skydive.uia_find_element", return_value=uia_hit):
            hl = asyncio.run(skydive_overlay(ctx_uia, "highlight", "Apply button"))
        self.assertTrue(hl["verified"])
        self.assertEqual(hl["source"], "uia")
        self.assertEqual(events[0][0], "highlight")

        # 2. Hybrid Combine-AI supports inline waits & AI-first trailing actions
        hw = split_hybrid_sequence("open notepad, wait 1s, and write a short poem")
        self.assertIsNotNone(hw)
        self.assertEqual([c.name for c in hw[0]], ["launch_application", "schedule_action"])
        self.assertEqual(hw[1], "write a short poem")

        ht = split_trailing_hybrid("explain python decorators and then open notepad")
        self.assertIsNotNone(ht)
        self.assertEqual(ht[0], "explain python decorators")
        self.assertEqual([c.name for c in ht[1]], ["launch_application"])

        # 3. Self-Training v2: multi-step sequence learning + canonical filler recall + digit guard
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            cfg = ConfigModel()
            cfg.gemini.api_key = "test-key"
            cfg.features.self_training = True
            cfg.features.combine_ai = True
            mem = MemoryStore(cfg.memory, Path(tmpdir))
            try:
                async def _verify():
                    reg = Mock()
                    reg.names = ["open_item", "control_system", "launch_application"]
                    reg.gemini_declarations = Mock(return_value=[])
                    reg.ollama_tools = Mock(return_value=[])
                    reg.execute = AsyncMock(return_value={"verified": True, "final_reply": "Done."})
                    router = AIRouter(cfg, reg, mem)

                    async def _multi_step(history, system, tools):
                        yield ToolCall(name="open_item", args={"target": "settings"}, call_id="s1")
                        yield ToolCall(name="control_system", args={"action": "set_volume", "value": 40}, call_id="s2")
                        yield StreamDone(model="gemini-test")

                    fake_gem = Mock()
                    fake_gem.active_model = "gemini-test"
                    fake_gem.stream = Mock(side_effect=_multi_step)
                    router._gemini = fake_gem

                    await router.send("morning desk routine")
                    await router.send("morning desk routine")
                    self.assertEqual(fake_gem.stream.call_count, 2)

                    # Filler-word variation recalls 2-step sequence locally in 0ms!
                    await router.send("please run my morning desk routine now")
                    self.assertEqual(fake_gem.stream.call_count, 2)
                    self.assertGreaterEqual(reg.execute.await_count, 6)

                    # Digit change must never fuzzy-match wrong trained command
                    self.assertIsNone(mem.match_learned_sequence("morning desk routine 2"))

                    # Trailing hybrid AI-first execution
                    async def _explain(history, system, tools):
                        yield TextDelta("Decorators wrap functions cleanly.")
                        yield StreamDone(model="gemini-test")

                    fake_gem.stream = Mock(side_effect=_explain)
                    replies = []
                    router.finished.connect(replies.append)
                    with patch("tools.jarvis_pc.get_pc_profile_summary", return_value=""):
                        await router.send("explain python decorators and then open notepad")
                    self.assertTrue(any("Decorators wrap functions cleanly." in r for r in replies))
                    self.assertEqual(reg.execute.await_args_list[-1].args[0], "launch_application")

                asyncio.run(_verify())
            finally:
                mem.close()

        # 4. Skydive stall guard stops cleanly after 3 identical repeats + UIA hint enrichment
        import io
        from PIL import Image
        from tools.skydive import skydive_pilot

        img_b = io.BytesIO()
        Image.new("RGB", (800, 600), (15, 20, 30)).save(img_b, format="JPEG")
        fake_grab = (img_b.getvalue(), 800, 600, (0, 0, 1920, 1080))
        ctx_stall = ToolContext(config=ConfigModel().tools, features=ConfigModel().features, target_hwnd=1234)
        seen_goals = []

        async def _repeating_plan(payload, goal, history, image_size):
            seen_goals.append(goal)
            return {"status": "act", "action": "click", "x": 200, "y": 200, "reason": "Retry Submit"}

        ctx_stall.vision_planner = _repeating_plan
        with (
            patch("tools.skydive._grab_jpeg_for_vision", AsyncMock(return_value=fake_grab)),
            patch("tools.skydive._run_step_input_sync", return_value=(480, 360)),
            patch("tools.skydive.pyautogui.position", return_value=(480, 360)),
            patch("tools.skydive.win32gui.IsWindow", return_value=True),
            patch("tools.skydive.uia_list_elements", return_value=[{"type": "Button", "name": "Submit", "id": "", "cx": 480, "cy": 360}]),
        ):
            stalled = asyncio.run(skydive_pilot(ctx_stall, "Click Submit", max_steps=6))
        self.assertIn("Stalled", stalled.get("error", ""))
        self.assertEqual(stalled.get("steps"), 2)
        self.assertTrue(any("Live UI controls on target window: Button 'Submit'" in g for g in seen_goals))

        # 5. Free API provider presets + comma-separated model failover on HTTP 429
        from core.compat_client import COMPAT_PROVIDER_PRESETS, OpenAICompatClient
        from core.config_manager import CompatAIConfig
        from core.events import Message, StreamDone, TextDelta

        preset_ids = {p["id"] for p in COMPAT_PROVIDER_PRESETS}
        self.assertTrue({"groq", "openrouter", "cerebras", "sambanova", "mistral", "github", "nvidia", "lmstudio"}.issubset(preset_ids))
        multi_cfg = CompatAIConfig(
            enabled=True,
            base_url="https://api.groq.com/openai/v1",
            api_key="k1, k2",
            model="model-a, model-b",
        )
        multi_client = OpenAICompatClient(multi_cfg)
        self.assertEqual(multi_client._model_candidates(), ["model-a", "model-b"])
        self.assertEqual(multi_client._key_candidates(), ["k1", "k2"])

        class _FakeResp:
            def __init__(self, status_code, lines=None, body_bytes=b"rate limited"):
                self.status_code = status_code
                self._lines = lines or []
                self._body = body_bytes

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aread(self):
                return self._body

            async def aiter_lines(self):
                for ln in self._lines:
                    yield ln

        calls_seen = []

        class _FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method, url, headers=None, json=None):
                calls_seen.append((json["model"], headers.get("Authorization")))
                if len(calls_seen) == 1:
                    return _FakeResp(429)
                return _FakeResp(
                    200,
                    lines=[
                        'data: {"choices":[{"delta":{"content":"Hello from fallback model!"}}]}',
                        "data: [DONE]",
                    ],
                )

        async def _verify_compat_failover():
            out = []
            with patch("core.compat_client.httpx.AsyncClient", _FakeAsyncClient):
                async for ev in multi_client.stream([Message(role="user", text="hi")], "", []):
                    out.append(ev)
            return out

        evs = asyncio.run(_verify_compat_failover())
        self.assertEqual(calls_seen[0], ("model-a", "Bearer k1"))
        self.assertEqual(calls_seen[1], ("model-b", "Bearer k1"))
        self.assertTrue(any(isinstance(e, TextDelta) and e.text == "Hello from fallback model!" for e in evs))
        self.assertTrue(any(isinstance(e, StreamDone) and e.model == "model-b" for e in evs))

        # 6. Inline color picker, inline confirm bar & inline notice (zero popup windows)
        from core.config_manager import UIConfig
        from ui.spotlight_window import SpotlightWindow, _THEME_PRESETS

        QApplication.instance() or QApplication([])
        hud = SpotlightWindow(UIConfig())
        try:
            for attr in ("background", "border", "accent", "text", "muted_text"):
                self.assertIsNotNone(getattr(hud, f"_set_color_swatch_{attr}", None))
                self.assertIsNotNone(getattr(hud, f"_set_color_{attr}", None))
            emerald = next(p for p in _THEME_PRESETS if p["name"] == "Emerald")
            hud._apply_theme_preset(emerald)
            self.assertEqual(hud._set_color_accent.text(), "#9ece6a")
            self.assertEqual(hud._collect_settings_values()["ui"]["accent"], "#9ece6a")

            hud.show()
            hud.show_settings_panel(True)
            QApplication.processEvents()
            for tab_i in range(hud._settings_stack.count()):
                hud._switch_settings_tab(tab_i)
                QApplication.processEvents()
                cur_page = hud._settings_stack.currentWidget()
                self.assertLessEqual(
                    abs(hud._settings_stack.sizeHint().height() - cur_page.sizeHint().height()),
                    2,
                )
            hud._switch_settings_tab(0)
            hud._pick_theme_color("accent")
            self.assertFalse(hud._inline_color_panel.isHidden())
            hud._set_active_inline_color("#ff6b6b")
            self.assertEqual(hud._set_color_accent.text(), "#ff6b6b")
            self.assertEqual(hud._collect_settings_values()["ui"]["accent"], "#ff6b6b")
            self.assertIn("#ff6b6b", hud._set_color_swatch_accent.styleSheet())

            hud.show_toast("Inline status test")
            self.assertFalse(hud._inline_notice.isHidden())
            self.assertTrue(hud._toast.isHidden())

            async def _check_inline_confirm():
                task = asyncio.create_task(hud.confirm_inline("Warning", "Proceed?"))
                await asyncio.sleep(0.01)
                self.assertFalse(hud._inline_confirm.isHidden())
                hud._resolve_inline_confirm(True)
                return await task

            self.assertTrue(asyncio.run(_check_inline_confirm()))
            self.assertTrue(hud._inline_confirm.isHidden())
        finally:
            hud.close()

        # 7. TopNotchIsland non-overlapping pills + verbose app name shortening
        from PyQt6.QtGui import QFontMetrics
        from tools.notch_features import _pretty_app_label
        from ui.notch_island import TopNotchIsland

        self.assertEqual(_pretty_app_label("PowerToys.Settings.exe", "PowerToys")[0], "PowerToys")
        notch2 = TopNotchIsland()
        try:
            notch2.set_coding_sessions([{"name": "VS Code", "title": "app", "hwnd": 10, "memory_mb": 100.0, "kind": "ide"}])
            notch2.set_stats_summary("RAM 70%")
            notch2.set_active_app("PowerToys.Settings")
            notch2.show()
            QApplication.processEvents()
            r_top = notch2._top_label.geometry()
            r_stat = notch2._stats_pill.geometry()
            r_cnt = notch2._count_pill.geometry()
            self.assertGreaterEqual(r_top.left(), 25)
            self.assertFalse(r_top.intersects(r_stat))
            self.assertFalse(r_stat.intersects(r_cnt))
            self.assertLessEqual(r_cnt.right(), notch2._COLLAPSED_W - 26)
            self.assertLessEqual(QFontMetrics(notch2._stats_pill.font()).horizontalAdvance("RAM 70%"), r_stat.width() + 1)
            self.assertIn("PowerToys", notch2._top_label.text())

            # Inline running apps dot toggles switcher inside HUD with no popup window
            hud_dot = SpotlightWindow(UIConfig(width=540, max_height=400, dock_side="center", fade_ms=0, auto_hide=False))
            try:
                hud_dot.set_live_apps([{"name": "Chrome", "hwnd": 555, "title": "Google Chrome", "is_active": True}])
                hud_dot.show()
                QApplication.processEvents()
                hud_dot._apps_dot_btn.click()
                QApplication.processEvents()
                self.assertFalse(hud_dot._inline_apps_panel.isHidden())
            finally:
                hud_dot.close()
        finally:
            notch2.close()

        # 8. Cursor multitasking: right-click context menu selection, named drag, drawing & hover/modifiers
        from core.local_commands import match_local_sequence
        from tools import mouse_actions as ma

        rc_dl = match_local_sequence("right click the image and select save image as")
        self.assertIsNotNone(rc_dl)
        self.assertEqual(len(rc_dl), 1)
        self.assertEqual(rc_dl[0].name, "multiclick_loop")
        self.assertEqual(rc_dl[0].args["targets"], "right click image, click save image as")
        rc_shorthand = match_local_sequence("right click photo then download, wait 1s, hit enter")
        self.assertIsNotNone(rc_shorthand)
        self.assertEqual(rc_shorthand[1].name, "click_object")
        self.assertEqual(rc_shorthand[1].args["object_name"], "download")
        self.assertEqual(rc_shorthand[2].name, "schedule_action")
        self.assertEqual(rc_shorthand[3].name, "type_keys")

        drag_named = match_local_command("drag report.pdf to recycle bin")
        self.assertEqual(drag_named.name, "mouse_drag")
        self.assertEqual(drag_named.args, {"source": "report.pdf", "target": "recycle bin"})

        drag_dir = match_local_command("drag slider right by 180")
        self.assertEqual(drag_dir.args, {"source": "slider", "direction": "right", "distance": 180})

        draw_cmd = match_local_command("draw a star at 600 400 size 100")
        self.assertEqual(draw_cmd.args, {"shape": "star", "start_x": 600, "start_y": 400, "size": 100})

        mod_cmd = match_local_command("ctrl click the settings tab")
        self.assertEqual(mod_cmd.args["modifier"], "ctrl")
        hover_cmd = match_local_command("hover over play")
        self.assertEqual(hover_cmd.args["click_type"], "hover")

        # Shape stroke generation & execution under mocked pyautogui
        strokes = ma._build_shape_strokes("smiley", 500, 400, 100)
        self.assertEqual(len(strokes), 4)
        fake_pag = Mock(spec=["moveTo", "mouseDown", "mouseUp", "dragTo", "click", "keyDown", "keyUp", "position"])
        fake_pag.position.return_value = (500, 400)
        ctx_m = ToolContext(config=ConfigModel().tools, features=ConfigModel().features, target_hwnd=999)
        with (
            patch.object(ma, "_foreground_guard", return_value=(999, "Paint")),
            patch.object(ma, "_virtual_screen", return_value=(0, 0, 1920, 1080)),
            patch.object(ma, "pyautogui", fake_pag),
            patch.object(ma, "_locate_target", AsyncMock(side_effect=[(200, 300, "File"), (900, 700, "Trash")])),
        ):
            d_res = asyncio.run(ma.mouse_drag(ctx_m, shape="heart", start_x=500, start_y=400, size=100))
            self.assertNotIn("error", d_res)
            self.assertEqual(d_res["shape"], "heart")
            fake_pag.mouseDown.assert_called()
            fake_pag.mouseUp.assert_called()

            drag_res = asyncio.run(ma.mouse_drag(ctx_m, source="File", target="Trash"))
            self.assertNotIn("error", drag_res)
            fake_pag.dragTo.assert_called_once_with(900, 700, duration=0.5, button="left")

            clk_res = asyncio.run(ma.mouse_click(ctx_m, action="click", x=100, y=200, modifier="ctrl"))
            self.assertNotIn("error", clk_res)
            fake_pag.keyDown.assert_called_once_with("ctrl")
            fake_pag.keyUp.assert_called_once_with("ctrl")

        # 9. Close multiple/all-except apps, minimise all, combined app launch & two-half split screen
        from tools import system_actions as sys_act

        self.assertEqual(match_local_command("minimise all apps").args["action"], "minimize_all")
        self.assertEqual(match_local_command("minimize all apps").args["action"], "minimize_all")
        self.assertEqual(match_local_command("close all apps except chrome").args, {"action": "close_all", "target": "except:chrome"})
        self.assertEqual(match_local_command("make a two half screen").args, {"action": "split_screen"})

        close_many = match_local_sequence("close more apps chrome, notepad and spotify")
        self.assertEqual([c.args for c in close_many], [
            {"action": "close", "target": "chrome"},
            {"action": "close", "target": "notepad"},
            {"action": "close", "target": "spotify"},
        ])

        launch_comb = match_local_sequence("launch combined apps chrome + vscode + calculator")
        self.assertEqual([c.args["app_name"] for c in launch_comb], ["chrome", "vscode", "calculator"])

        split_pair = match_local_sequence("make a two half screen with chrome and notepad")
        self.assertEqual([(c.name, c.args) for c in split_pair], [
            ("launch_application", {"app_name": "chrome"}),
            ("control_window", {"action": "snap_left", "target": "chrome"}),
            ("launch_application", {"app_name": "notepad"}),
            ("control_window", {"action": "snap_right", "target": "notepad"}),
        ])

        # Verify split_screen positions two open windows side-by-side cleanly
        fake_wins = [
            {"hwnd": 101, "title": "Google Chrome", "process": "chrome.exe"},
            {"hwnd": 102, "title": "Notes - Notepad", "process": "notepad.exe"},
        ]
        pos_calls = []
        with (
            patch.object(sys_act, "_list_windows", return_value=fake_wins),
            patch.object(sys_act, "_work_area_for", return_value=(0, 0, 1920, 1040)),
            patch.object(sys_act, "_focus_window", return_value=True),
            patch.object(sys_act.win32gui, "IsIconic", return_value=False),
            patch.object(sys_act.win32gui, "GetWindowText", side_effect=lambda h: "Google Chrome" if h == 101 else "Notes - Notepad"),
            patch.object(sys_act.win32gui, "SetWindowPos", side_effect=lambda h, ins, x, y, w, hh, fl: pos_calls.append((h, x, y, w, hh))),
        ):
            sp_res = asyncio.run(sys_act.control_window(ctx_m, "split_screen"))
        self.assertTrue(sp_res["verified"])
        self.assertEqual(pos_calls, [(101, 0, 0, 960, 1040), (102, 960, 0, 960, 1040)])

        # 10. Hide background / cloaked / tool-window apps from Hero's live apps list
        from tools import notch_features as nf

        self.assertTrue(nf._is_ignored_bg_exe("RuntimeBroker.exe", is_active=False))
        self.assertTrue(nf._is_ignored_bg_exe("PowerToys.QuickAccess.exe", is_active=False))
        self.assertTrue(nf._is_ignored_bg_exe("Widgets.exe", is_active=True))
        self.assertTrue(nf._is_ignored_bg_exe("SystemSettings.exe", is_active=False))
        self.assertFalse(nf._is_ignored_bg_exe("SystemSettings.exe", is_active=True))
        self.assertFalse(nf._is_ignored_bg_exe("chrome.exe", is_active=False))

        # 11. Verified multi-step visual multitasking (open Google Chat -> screenshot -> AI click -> verify)
        import io
        from PIL import Image
        from core.ai_router import AIRouter
        from core.local_commands import split_hybrid_sequence
        from tools import skydive

        hyb = split_hybrid_sequence("open google chat and open the recent message")
        self.assertIsNotNone(hyb)
        lead_calls, rem = hyb
        self.assertEqual([(c.name, c.args) for c in lead_calls], [("open_item", {"target": "google chat"})])
        self.assertEqual(rem, "open the recent message")
        self.assertTrue(AIRouter._is_visual_followup("open the recent message"))
        self.assertTrue(AIRouter._is_visual_followup("click the send button"))
        self.assertFalse(AIRouter._is_visual_followup("write a short welcome note"))

        buf_a, buf_b = io.BytesIO(), io.BytesIO()
        Image.new("RGB", (64, 36), (10, 10, 10)).save(buf_a, format="JPEG")
        Image.new("RGB", (64, 36), (220, 220, 220)).save(buf_b, format="JPEG")
        self.assertEqual(skydive._jpeg_diff_pct(buf_a.getvalue(), buf_a.getvalue()), 0.0)
        self.assertGreater(skydive._jpeg_diff_pct(buf_a.getvalue(), buf_b.getvalue()), 50.0)

        # 12. Type text followed by Enter variations
        for phrase, expected_txt, expected_presses in [
            ("type something and press enter", "something", None),
            ("type hello world and send", "hello world", None),
            ("type hi there and submit", "hi there", None),
            ("type hello and tap enter", "hello", None),
            ("type hello and hit return", "hello", None),
            ("type something press enter", "something", None),
            ("type hello and enter", "hello", None),
            ("type hello and press enter twice", "hello", 2),
        ]:
            seq = match_local_sequence(phrase)
            self.assertIsNotNone(seq, f"Failed to parse sequence for: {phrase}")
            expected_enter = {"key": "enter"} if expected_presses is None else {"key": "enter", "presses": expected_presses}
            self.assertEqual(
                [(c.name, c.args) for c in seq],
                [("type_text", {"text": expected_txt}), ("type_keys", expected_enter)],
                f"Unexpected steps for: {phrase}",
            )

        # 13. Repeated scrolling, shape drawing on position & open two apps in split screen
        sc_rep = match_local_sequence("scroll down repeatedly after 5 seconds")
        self.assertIsNotNone(sc_rep)
        self.assertEqual(len(sc_rep), 7)  # 4 scrolls + 3 waits of 5s
        self.assertEqual(sc_rep[0].name, "mouse_scroll")
        self.assertEqual(sc_rep[0].args, {"direction": "down", "amount": 5})
        self.assertEqual(sc_rep[1].name, "schedule_action")
        self.assertEqual(sc_rep[1].args, {"command": "__wait__", "delay_seconds": 5})

        sc_3 = match_local_sequence("scroll up 3 times every 2 seconds")
        self.assertIsNotNone(sc_3)
        self.assertEqual(len(sc_3), 5)  # 3 scrolls + 2 waits of 2s

        self.assertEqual(
            match_local_command("draw a big circle on 500 400").args,
            {"shape": "circle", "start_x": 500, "start_y": 400, "size": 220},
        )
        self.assertEqual(
            match_local_command("draw a square on the position 600 400").args,
            {"shape": "square", "start_x": 600, "start_y": 400},
        )

        split2 = match_local_sequence("open two apps in split screen")
        self.assertIsNotNone(split2)
        self.assertEqual([(c.name, c.args) for c in split2], [
            ("launch_application", {"app_name": "chrome"}),
            ("control_window", {"action": "snap_left", "target": "chrome"}),
            ("launch_application", {"app_name": "vscode"}),
            ("control_window", {"action": "snap_right", "target": "vscode"}),
        ])

        split_pair2 = match_local_sequence("open chrome and notepad in split screen")
        self.assertIsNotNone(split_pair2)
        self.assertEqual([(c.name, c.args) for c in split_pair2], [
            ("launch_application", {"app_name": "chrome"}),
            ("control_window", {"action": "snap_left", "target": "chrome"}),
            ("launch_application", {"app_name": "notepad"}),
            ("control_window", {"action": "snap_right", "target": "notepad"}),
        ])


if __name__ == "__main__":
    unittest.main()
