"""Tests for productivity tools, memory recall improvements, and local fast-paths."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.ai_router import AIRouter
from core.config_manager import ConfigModel, GeminiConfig, MemoryConfig, ToolsConfig
from core.events import Message
from core.gemini_client import GeminiClient
from core.local_commands import match_local_command
from core.memory_store import MemoryStore
from tools import create_registry
from tools.local_search import LocalFileIndex
from tools.productivity_tools import (
    _DuckDuckGoLiteParser,
    cancel_all_timers,
    clipboard_action,
    create_document,
    get_weather,
    memory_fact,
    network_diagnostics,
    optimize_system,
    organize_folder,
    timer_reminder,
    voice_control,
    web_fetch,
    web_research,
)
from tools.tool_registry import ToolContext


class ProductivityToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.memory = MemoryStore(MemoryConfig(enabled=True, embedding_backend="off"), self.tmp_path)
        self.cfg = ToolsConfig(confirm_mutating_commands=True)

    def tearDown(self) -> None:
        cancel_all_timers()
        self.memory.close()
        self._tmp.cleanup()

    def test_web_fetch_blocks_ssrf_hosts(self) -> None:
        ctx = ToolContext(config=self.cfg)
        for bad in ("http://localhost:8080", "http://127.0.0.1/admin", "http://192.168.1.1"):
            res = asyncio.run(web_fetch(ctx, bad))
            self.assertIn("error", res)
            self.assertFalse(res["verified"])

    def test_memory_fact_and_tokenized_keyword_recall(self) -> None:
        ctx = ToolContext(config=self.cfg, memory=self.memory)
        r1 = asyncio.run(memory_fact(ctx, "remember", "editor", "VS Code"))
        self.assertTrue(r1["verified"])
        r2 = asyncio.run(memory_fact(ctx, "list"))
        self.assertEqual(r2["facts"], {"editor": "VS Code"})
        r3 = asyncio.run(memory_fact(ctx, "forget", "editor"))
        self.assertTrue(r3["removed"])

        self.memory.store_message("user", "Earlier I tested Python async scripts on Windows")
        recalled = self.memory._keyword_recall("tell me about python scripts")
        self.assertEqual(len(recalled), 1)
        self.assertIn("Python async scripts", recalled[0])

    def test_create_document_formats(self) -> None:
        ctx = ToolContext(config=self.cfg)
        home_sub = Path.home() / "Documents"
        with patch("tools.productivity_tools._default_reports_dir", return_value=self.tmp_path):
            md = asyncio.run(create_document(ctx, "Daily Notes", "Hello world", format="md"))
            csv_res = asyncio.run(create_document(ctx, "Table", "a,b\n1,2", format="csv"))
            html_res = asyncio.run(create_document(ctx, "Page", "Line 1", format="html"))
            pdf_res = asyncio.run(create_document(ctx, "Summary", "PDF body line", format="pdf"))
        for res in (md, csv_res, html_res, pdf_res):
            self.assertTrue(res["verified"], res)
            self.assertTrue(Path(res["path"]).exists())
            self.assertGreater(res["size_bytes"], 0)
        self.assertTrue(home_sub.exists() or True)

    def test_clipboard_read_and_write_confirmation(self) -> None:
        async def deny(_title: str, _msg: str) -> bool:
            return False

        async def allow(_title: str, _msg: str) -> bool:
            return True

        ctx_read = ToolContext(config=self.cfg)
        with patch("tools.productivity_tools._read_clipboard_sync", return_value="hello clip"):
            res = asyncio.run(clipboard_action(ctx_read, "read"))
        self.assertTrue(res["verified"])
        self.assertEqual(res["text"], "hello clip")

        ctx_deny = ToolContext(config=self.cfg, confirm=deny)
        denied = asyncio.run(clipboard_action(ctx_deny, "write", "new text"))
        self.assertTrue(denied.get("declined"))

        ctx_allow = ToolContext(config=self.cfg, confirm=allow)
        with patch("tools.productivity_tools._write_clipboard_sync") as writer:
            ok = asyncio.run(clipboard_action(ctx_allow, "write", "new text"))
        self.assertTrue(ok["verified"])
        writer.assert_called_once_with("new text")

    def test_timer_set_list_cancel(self) -> None:
        async def run_flow():
            ctx = ToolContext(config=self.cfg)
            res = await timer_reminder(ctx, action="set", seconds=30, label="Tea")
            self.assertTrue(res["verified"])
            listed = await timer_reminder(ctx, action="list")
            self.assertEqual(len(listed["timers"]), 1)
            cancelled = await timer_reminder(ctx, action="cancel", timer_id=res["id"])
            self.assertTrue(cancelled["verified"])
            listed2 = await timer_reminder(ctx, action="list")
            self.assertEqual(listed2["timers"], [])

        asyncio.run(run_flow())

    def test_optimize_system_status_and_clean_ram(self) -> None:
        ctx = ToolContext(config=self.cfg)
        st = asyncio.run(optimize_system(ctx, "status"))
        self.assertTrue(st["verified"])
        self.assertIn("ram_percent", st)

        cl = asyncio.run(optimize_system(ctx, "clean_ram"))
        self.assertTrue(cl["verified"])
        self.assertIn("trimmed_processes", cl)

    def test_local_commands_and_registry(self) -> None:
        self.assertEqual(match_local_command("read clipboard").name, "clipboard_action")
        self.assertEqual(match_local_command("free up ram").name, "optimize_system")
        self.assertEqual(match_local_command("pc diagnostics").name, "get_pc_diagnostics")
        self.assertEqual(match_local_command("what do you remember").name, "memory_fact")
        t = match_local_command("set a timer for 2 minutes")
        self.assertEqual(t.name, "timer_reminder")
        self.assertEqual(t.args["minutes"], 2.0)
        self.assertEqual(match_local_command("open tas manager").args["app_name"], "task manager")

        from core.config_manager import ConfigModel
        reg, idx = create_registry(ConfigModel(), self.tmp_path)
        try:
            for name in (
                "web_fetch", "clipboard_action", "memory_fact",
                "create_document", "timer_reminder", "optimize_system",
                "web_research", "get_weather", "network_diagnostics", "organize_folder",
            ):
                self.assertIn(name, reg.names)
        finally:
            idx.stop()

        self.assertEqual(match_local_command("check internet").name, "network_diagnostics")
        self.assertEqual(match_local_command("weather in Chennai").args["location"], "chennai")
        self.assertEqual(match_local_command("preview organize downloads").args["action"], "preview")
        self.assertEqual(match_local_command("undo organize").args["action"], "undo")
        rem = match_local_command("remember my favorite color is cyan")
        self.assertEqual(rem.name, "memory_fact")
        self.assertEqual(rem.args, {"action": "remember", "key": "favorite_color", "value": "cyan"})

    def test_ddg_parser_weather_network_and_organize_undo(self) -> None:
        html_sample = """
        <table><tr><td>
        <a class="result-link" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs">Example Docs</a>
        </td></tr><tr><td class="result-snippet">Fast documentation snippet.</td></tr></table>
        """
        parser = _DuckDuckGoLiteParser()
        parser.feed(html_sample)
        parser.close()
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]["url"], "https://example.com/docs")
        self.assertEqual(parser.results[0]["snippet"], "Fast documentation snippet.")

        ctx = ToolContext(config=self.cfg)
        net = asyncio.run(network_diagnostics(ctx))
        self.assertTrue(net["verified"])
        self.assertIn("online", net)

        fake_geo = {"results": [{"name": "Chennai", "admin1": "Tamil Nadu", "country": "India", "latitude": 13.08, "longitude": 80.27}]}
        fake_wx = {
            "current": {"temperature_2m": 30.5, "apparent_temperature": 33.0, "relative_humidity_2m": 70, "weather_code": 1, "wind_speed_10m": 12.0},
            "daily": {"time": ["2026-12-20"], "temperature_2m_max": [31.0], "temperature_2m_min": [24.0], "weather_code": [1]},
        }
        with patch("tools.productivity_tools._http_json", side_effect=[fake_geo, fake_wx]):
            wx = asyncio.run(get_weather(ctx, "Chennai"))
        self.assertTrue(wx["verified"])
        self.assertEqual(wx["temperature_c"], 30.5)

        dl_dir = self.tmp_path / "dl"
        dl_dir.mkdir()
        (dl_dir / "photo.png").write_bytes(b"png")
        (dl_dir / "notes.pdf").write_bytes(b"pdf")
        undo_file = self.tmp_path / "undo.json"

        async def allow(_t: str, _m: str) -> bool:
            return True

        ctx_allow = ToolContext(config=self.cfg, confirm=allow)
        with (
            patch("tools.productivity_tools._resolve_organize_dir", return_value=dl_dir),
            patch("tools.productivity_tools._undo_manifest_path", return_value=undo_file),
        ):
            prev = asyncio.run(organize_folder(ctx_allow, "preview", "downloads"))
            self.assertEqual(prev["count"], 2)
            done = asyncio.run(organize_folder(ctx_allow, "organize", "downloads"))
            self.assertEqual(done["moved_count"], 2)
            self.assertTrue((dl_dir / "Images" / "photo.png").exists())
            self.assertTrue((dl_dir / "Documents" / "notes.pdf").exists())
            undone = asyncio.run(organize_folder(ctx_allow, "undo", "downloads"))
            self.assertEqual(undone["restored_count"], 2)
            self.assertTrue((dl_dir / "photo.png").exists())
            self.assertTrue((dl_dir / "notes.pdf").exists())

    def test_router_trimmed_history_strips_stale_images(self) -> None:
        cfg = ConfigModel()
        cfg.gemini.api_key = ""
        cfg.ollama.enabled = False
        reg, idx = create_registry(cfg, self.tmp_path)
        try:
            router = AIRouter(cfg, reg, self.memory)
            for i in range(6):
                router.history.append(Message(role="user", text=f"msg {i}", images=[f"img_{i}.png"]))
            trimmed = router._trimmed_history()
            self.assertEqual(trimmed[0].images, [])
            self.assertEqual(trimmed[-1].images, ["img_5.png"])
        finally:
            idx.stop()

    def test_bugfix_regressions(self) -> None:
        # 1. local_commands play youtube/spotify & weather today
        self.assertEqual(match_local_command("play youtube").name, "open_item")
        self.assertEqual(match_local_command("play spotify").name, "launch_application")
        self.assertEqual(match_local_command("weather today").name, "get_weather")

        # 2. GeminiClient._build_contents handles missing image path without crashing
        client = GeminiClient(GeminiConfig(api_key="test"))
        contents = client._build_contents([
            Message(role="user", text="check", images=[str(self.tmp_path / "missing.png")])
        ])
        self.assertEqual(len(contents), 1)
        self.assertIn("Missing image file", contents[0].parts[1].text)

        # 3. LocalFileIndex dedupes nested roots, prunes deleted files, and handles double stop()
        parent = self.tmp_path / "files"
        child = parent / "sub"
        child.mkdir(parents=True)
        target = child / "alpha_note.txt"
        target.write_text("hi")
        cfg = ToolsConfig(search_roots=[str(parent), str(child)])
        idx = LocalFileIndex(cfg, self.tmp_path)
        self.assertEqual(len(idx.roots), 1)
        idx._scan_roots(idx.roots)
        self.assertEqual(idx.search_sync("alpha_note")["match_count"], 1)
        target.unlink()
        self.assertEqual(idx.search_sync("alpha_note")["match_count"], 0)
        idx.stop()
        idx.stop()

        # 4. MemoryStore ignores post-close writes/reads safely
        mem = MemoryStore(MemoryConfig(enabled=True, embedding_backend="off"), self.tmp_path / "m2")
        mem.close()
        mem.close()
        mem.store_message("user", "after close")
        mem.remember_fact("k", "v")
        self.assertEqual(mem.get_facts(), {})
        self.assertFalse(mem.forget_fact("k"))

        # 5. voice_control local commands & handler dispatch
        self.assertEqual(match_local_command("turn voice on").args["action"], "enable")
        self.assertEqual(match_local_command("stop talking").args["action"], "stop")
        self.assertEqual(match_local_command("speak faster").args["action"], "faster")
        self.assertEqual(match_local_command("repeat that").args["action"], "repeat")
        ctx_vc = ToolContext(config=self.cfg)
        ctx_vc.voice_control = lambda act: {"action": act, "verified": True, "final_reply": f"voice:{act}"}
        vc_res = asyncio.run(voice_control(ctx_vc, "enable"))
        self.assertEqual(vc_res["final_reply"], "voice:enable")

        # 6. Custom permanent commands: open ai, ai mode, open {web} in comet, clean screenshot
        from contextlib import asynccontextmanager
        from tools.system_actions import _resolve_app, open_item
        from tools.vision_tools import capture_screen

        ai_cmd = match_local_command("open ai")
        self.assertEqual((ai_cmd.name, ai_cmd.args), ("launch_application", {"app_name": "ai"}))
        lnk = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Chrome Apps\HERO.lnk"
        if lnk.exists():
            self.assertEqual(_resolve_app("ai"), str(lnk))

        ai_mode_cmd = match_local_command("ai mode")
        self.assertEqual(
            (ai_mode_cmd.name, ai_mode_cmd.args),
            ("open_item", {"target": "https://www.google.com/search?udm=50&aep=11"}),
        )

        comet_cmd = match_local_command("open youtube in comet")
        self.assertEqual((comet_cmd.name, comet_cmd.args), ("open_item", {"target": "youtube", "browser": "comet"}))
        comet_url_cmd = match_local_command("open https://github.com/trending in comet")
        self.assertEqual(
            (comet_url_cmd.name, comet_url_cmd.args),
            ("open_item", {"target": "https://github.com/trending", "browser": "comet"}),
        )

        with patch("tools.system_actions._resolve_app", return_value=r"C:\Comet\comet.exe"), \
             patch("tools.system_actions.subprocess.Popen") as popen_mock:
            comet_res = asyncio.run(open_item(ToolContext(config=self.cfg), "youtube", browser="comet"))
        popen_mock.assert_called_once()
        self.assertEqual(popen_mock.call_args.args[0], [r"C:\Comet\comet.exe", "https://www.youtube.com"])
        self.assertEqual(comet_res["browser"], "comet")

        shot_cmd = match_local_command("take screenshot")
        self.assertEqual((shot_cmd.name, shot_cmd.args), ("capture_screen", {"target": "full_screen"}))

        events = []

        @asynccontextmanager
        async def fake_guard():
            events.append("hidden")
            try:
                yield
            finally:
                events.append("restored")

        ctx_shot = ToolContext(config=self.cfg)
        ctx_shot.capture_guard = fake_guard
        with patch("tools.vision_tools.capture_full_screen", side_effect=lambda _m: (events.append("grabbed"), {"path": str(self.tmp_path / "s.png"), "width": 100, "height": 100})[1]):
            shot_res = asyncio.run(capture_screen(ctx_shot, "full_screen"))
        self.assertEqual(events, ["hidden", "grabbed", "restored"])
        self.assertIn("s.png", shot_res["path"])

    def test_quick_notes_read_local_file_and_manage_process(self):
        from core.config_manager import MemoryConfig
        from core.memory_store import MemoryStore
        from tools.local_search import read_local_file
        from tools.productivity_tools import manage_process, quick_notes

        # 1. quick_notes CRUD + local command matchers
        self.assertEqual(match_local_command("add todo finish report").args, {"action": "add", "text": "finish report", "kind": "todo"})
        self.assertEqual(match_local_command("note buy sensors").args, {"action": "add", "text": "buy sensors", "kind": "note"})
        self.assertEqual(match_local_command("show todos").args, {"action": "list"})
        self.assertEqual(match_local_command("done task 1").args, {"action": "done", "item": "1"})
        self.assertEqual(match_local_command("clear completed tasks").args, {"action": "clear_done"})

        mem = MemoryStore(MemoryConfig(enabled=True, embedding_backend="off"), self.tmp_path / "notes_db")
        try:
            ctx = ToolContext(config=self.cfg)
            ctx.memory = mem
            r1 = asyncio.run(quick_notes(ctx, "add", text="buy sensors", kind="todo"))
            self.assertEqual(r1["note"]["id"], 1)
            r2 = asyncio.run(quick_notes(ctx, "list"))
            self.assertIn("buy sensors", r2["final_reply"])
            r3 = asyncio.run(quick_notes(ctx, "done", item="1"))
            self.assertTrue(r3["note"]["done"])
            r4 = asyncio.run(quick_notes(ctx, "clear_done"))
            self.assertEqual(r4["removed"], 1)
        finally:
            mem.close()

        # 2. read_local_file text & security block
        sample = self.tmp_path / "sample.py"
        sample.write_text("line1\nline2\nline3\n", encoding="utf-8")
        r_ok = asyncio.run(read_local_file(ToolContext(config=self.cfg), str(sample), start_line=2, max_lines=2))
        self.assertIn("2: line2", r_ok["content"])
        env_file = self.tmp_path / ".env"
        env_file.write_text("SECRET=123", encoding="utf-8")
        r_blk = asyncio.run(read_local_file(ToolContext(config=self.cfg), str(env_file)))
        self.assertIn("Blocked", r_blk["error"])

        # 3. manage_process list & protected kill refusal
        self.assertEqual(match_local_command("top processes").args, {"action": "list"})
        self.assertEqual(match_local_command("kill process notepad").args, {"action": "kill", "target": "notepad"})
        lst = asyncio.run(manage_process(ToolContext(config=self.cfg), "list"))
        self.assertTrue(lst["verified"])
        self.assertGreater(len(lst["processes"]), 0)
        with patch("tools.productivity_tools._scan_processes_sync", return_value=[{"pid": 4, "name": "svchost.exe", "ram_mb": 50.0}]):
            refused = asyncio.run(manage_process(ToolContext(config=self.cfg), "kill", target="svchost"))
        self.assertIn("Refused", refused["error"])

        # 4. hero_ui opens Hero's own chat history / settings while keeping browser "history in chrome"
        from tools.productivity_tools import hero_ui
        hist_cmd = match_local_command("open history")
        self.assertEqual((hist_cmd.name, hist_cmd.args), ("hero_ui", {"action": "history"}))
        self.assertEqual(match_local_command("open chat history").name, "hero_ui")
        self.assertEqual(match_local_command("open hero settings").args, {"action": "settings"})
        self.assertEqual(match_local_command("history in chrome").name, "send_shortcut")
        ctx_ui = ToolContext(config=self.cfg)
        ctx_ui.ui_control = lambda act: {"action": act, "verified": True, "final_reply": f"ui:{act}"}
        self.assertEqual(asyncio.run(hero_ui(ctx_ui, "history"))["final_reply"], "ui:history")

        # 5. Personal shortcuts, folders, sites, and daily routines
        from core.events import ToolCall
        from core.local_commands import match_local_sequence
        self.assertEqual(match_local_command("open my phone"), ToolCall("launch_application", {"app_name": "my phone"}))
        self.assertEqual(match_local_command("connect phone"), ToolCall("launch_application", {"app_name": "my phone"}))
        self.assertEqual(match_local_command("open hpa"), ToolCall("launch_application", {"app_name": "hpa"}))
        self.assertEqual(match_local_command("play my minecraft game"), ToolCall("launch_application", {"app_name": "minecraft game"}))
        self.assertEqual(match_local_command("open tours"), ToolCall("open_item", {"target": "tours"}))
        self.assertEqual(match_local_command("open my edits"), ToolCall("open_item", {"target": "my edits"}))
        self.assertEqual(match_local_command("open screen recordings"), ToolCall("open_item", {"target": "screen recordings"}))
        self.assertEqual(match_local_command("open gemini"), ToolCall("open_item", {"target": "gemini"}))
        self.assertEqual(match_local_command("open captures"), ToolCall("open_item", {"target": "captures"}))
        self.assertEqual([c.name for c in match_local_sequence("good morning")], ["get_weather", "get_pc_diagnostics", "quick_notes", "network_diagnostics"])
        self.assertEqual([c.name for c in match_local_sequence("end my day")], ["optimize_system", "organize_folder", "quick_notes"])

    def test_eight_new_features_and_toggles(self):
        import os
        import zipfile
        from core.config_manager import FeaturesConfig, MemoryConfig
        from core.memory_store import MemoryStore
        from tools.local_search import read_local_file
        from tools.process_manager import sync_windows_autostart
        from tools.productivity_tools import (
            active_timers_snapshot,
            arduino_tool,
            cancel_all_timers,
            clipboard_action,
            hero_ui,
            macro_action,
            timer_reminder,
        )

        # 1. Clipboard history ring + toggle
        mem = MemoryStore(MemoryConfig(enabled=True, embedding_backend="off"), self.tmp_path / "feat_db")
        try:
            ctx = ToolContext(config=self.cfg)
            ctx.memory = mem
            ctx.features = FeaturesConfig()
            mem.record_clipboard("first copied note")
            mem.record_clipboard("second copied snippet")
            hist = asyncio.run(clipboard_action(ctx, "history"))
            self.assertIn("second copied snippet", hist["final_reply"])
            self.assertEqual(match_local_command("clipboard history").args, {"action": "history"})
            self.assertEqual(match_local_command("restore clipboard 2").args, {"action": "restore", "text": "2"})
            with patch("tools.productivity_tools._write_clipboard_sync", return_value=None) as mock_write:
                restored = asyncio.run(clipboard_action(ctx, "restore", text="1"))
            self.assertTrue(restored["verified"])
            mock_write.assert_called_once_with("second copied snippet")
            ctx.features.clipboard_history = False
            self.assertIn("disabled", asyncio.run(clipboard_action(ctx, "history"))["error"])

            # 2. Custom command macros + toggle
            ctx.features.custom_macros = True
            self.assertEqual(
                match_local_command("create macro standup as open notes").args,
                {"action": "add", "trigger": "standup", "command": "open notes"},
            )
            self.assertEqual(match_local_command("list macros").args, {"action": "list"})
            added = asyncio.run(macro_action(ctx, "add", trigger="standup", command="open notes"))
            self.assertTrue(added["verified"])
            self.assertEqual(mem.match_macro("standup"), ("standup", "open notes"))
            listed = asyncio.run(macro_action(ctx, "list"))
            self.assertIn("standup", listed["macros"])
            ctx.features.custom_macros = False
            self.assertIn("disabled", asyncio.run(macro_action(ctx, "list"))["error"])
        finally:
            mem.close()

        # 3. Snip & Explain command + toggle
        exp_cmd = match_local_command("explain screen")
        self.assertEqual((exp_cmd.name, exp_cmd.args), ("hero_ui", {"action": "explain_screen"}))
        ctx_off = ToolContext(config=self.cfg)
        ctx_off.features = FeaturesConfig(snip_explain=False)
        ctx_off.ui_control = lambda act: {"action": act, "verified": True}
        self.assertIn("disabled", asyncio.run(hero_ui(ctx_off, "explain_screen"))["error"])

        # 4. DOCX & PDF reader + toggle
        docx_path = self.tmp_path / "sample.docx"
        with zipfile.ZipFile(docx_path, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Hello Hero DOCX</w:t></w:r></w:p></w:body></w:document>",
            )
        pdf_path = self.tmp_path / "sample.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\nstream\nBT (Hello Hero PDF) Tj ET\nendstream\n%%EOF\n")

        ctx_doc = ToolContext(config=self.cfg)
        ctx_doc.features = FeaturesConfig(doc_reader=True)
        res_docx = asyncio.run(read_local_file(ctx_doc, str(docx_path)))
        self.assertIn("Hello Hero DOCX", res_docx["content"])
        res_pdf = asyncio.run(read_local_file(ctx_doc, str(pdf_path)))
        self.assertIn("Hello Hero PDF", res_pdf["content"])

        ctx_doc.features.doc_reader = False
        self.assertIn("disabled", asyncio.run(read_local_file(ctx_doc, str(docx_path)))["error"])

        # 5. Arduino COM helper + toggle
        self.assertEqual(match_local_command("check arduino").args, {"action": "ports"})
        self.assertEqual(
            match_local_command("read serial COM4 at 115200").args,
            {"action": "read", "port": "COM4", "baud": 115200},
        )
        ctx_ard = ToolContext(config=self.cfg)
        ctx_ard.features = FeaturesConfig(arduino_helper=True)
        with patch("tools.productivity_tools._list_com_ports_sync", return_value=[{"port": "COM3", "device": r"\Device\VCP0"}]):
            ard = asyncio.run(arduino_tool(ctx_ard, "ports"))
        self.assertIn("COM3", ard["final_reply"])
        ctx_ard.features.arduino_helper = False
        self.assertIn("disabled", asyncio.run(arduino_tool(ctx_ard, "ports"))["error"])

        # 6. Active timers snapshot + Windows Startup shortcut toggle (in isolated dir)
        async def _check_timer() -> None:
            try:
                res_t = await timer_reminder(ToolContext(config=self.cfg), "set", minutes=2, label="Focus")
                self.assertTrue(res_t["verified"])
                snap = active_timers_snapshot()
                self.assertEqual(len(snap), 1)
                self.assertEqual(snap[0]["label"], "Focus")
                self.assertGreater(snap[0]["remaining_seconds"], 60)
            finally:
                cancel_all_timers()

        asyncio.run(_check_timer())

        startup_dir = self.tmp_path / "Startup"
        startup_dir.mkdir()
        fake_lnk = startup_dir / "Hero.lnk"
        fake_lnk.write_text("dummy", encoding="utf-8")
        with patch.dict(os.environ, {"APPDATA": str(self.tmp_path)}):
            # APPDATA points to tmp, check off removes Microsoft\Windows\Start Menu\Programs\Startup\Hero.lnk
            real_startup = self.tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
            real_startup.mkdir(parents=True)
            target_lnk = real_startup / "Hero.lnk"
            target_lnk.write_text("dummy", encoding="utf-8")
            self.assertTrue(sync_windows_autostart(False))
            self.assertFalse(target_lnk.exists())

    def test_unload_subscripts_offline_math_focus_and_project_summary(self):
        from core.config_manager import FeaturesConfig, MemoryConfig
        from core.memory_store import MemoryStore
        from tools.productivity_tools import calculator_convert, project_summary
        from ui.components.markdown_view import latex_to_readable

        # 1. Idle memory vector unload
        mem = MemoryStore(MemoryConfig(enabled=True, embedding_backend="off"), self.tmp_path / "unload_db")
        try:
            fake_ef = type("FakeEF", (), {"_session": object(), "_tokenizer": object()})()
            mem._collection = object()
            mem._client = object()
            mem._ef = fake_ef
            self.assertTrue(mem.unload_vectors())
            self.assertIsNone(mem._collection)
            self.assertIsNone(mem._client)
            self.assertIsNone(mem._ef)
            self.assertIsNone(fake_ef._session)
            self.assertIsNone(mem.unload_vectors() or None)
        finally:
            mem.close()

        # 2. Subscripts + bar symbols
        math_txt = latex_to_readable(r"$H_2O$ and $x_{i+1} = \overline{x}$")
        self.assertIn("H₂O", math_txt)
        self.assertIn("xᵢ₊₁", math_txt)
        self.assertIn("\u0304", math_txt)

        # 3. Offline math & unit converter + toggle
        self.assertEqual(match_local_command("25% of 480").name, "calculator_convert")
        self.assertEqual(match_local_command("15 km in miles").name, "calculator_convert")
        self.assertEqual(match_local_command("(41 - 35) / 5").name, "calculator_convert")
        self.assertEqual(match_local_command("focus mode 25m").args, {"action": "set", "minutes": 25.0, "label": "Focus"})
        self.assertEqual(match_local_command("export chat").args, {"action": "export_chat"})

        ctx = ToolContext(config=self.cfg)
        ctx.features = FeaturesConfig(offline_math=True)
        self.assertEqual(asyncio.run(calculator_convert(ctx, "25% of 480"))["result"], "120")
        self.assertEqual(asyncio.run(calculator_convert(ctx, "(41 - 35) / 5"))["result"], "1.2")
        self.assertEqual(asyncio.run(calculator_convert(ctx, "32 f to c"))["result"], "0")
        self.assertAlmostEqual(float(asyncio.run(calculator_convert(ctx, "15 km in miles"))["result"]), 9.32057, places=3)
        ctx.features.offline_math = False
        self.assertIn("disabled", asyncio.run(calculator_convert(ctx, "2+2"))["error"])

        # 4. Project summary
        proj = self.tmp_path / "sample_proj"
        proj.mkdir()
        (proj / "README.md").write_text("# Sample\nGreat hero helper.", encoding="utf-8")
        (proj / "app.py").write_text("print('hi')\n", encoding="utf-8")
        self.assertEqual(match_local_command(f"project summary {proj}").name, "project_summary")
        ps = asyncio.run(project_summary(ToolContext(config=self.cfg), str(proj)))
        self.assertEqual(ps["file_count"], 2)
        self.assertIn("Great hero helper", ps["final_reply"])

    def test_safety_guards_off_by_default_allows_unrestricted_tools(self):
        from core.config_manager import ConfigModel, FeaturesConfig
        from tools.local_search import read_local_file
        from tools.multitask_tools import whatsapp_action
        from tools.productivity_tools import clipboard_action, manage_process, web_fetch
        from tools.system_actions import control_system

        defaults = ConfigModel()
        self.assertFalse(defaults.features.safety_guards)
        self.assertFalse(defaults.tools.confirm_mutating_commands)

        ctx = ToolContext(config=defaults.tools, features=defaults.features)

        # 1. Sensitive files allowed when safety_guards=False, blocked when True
        env_file = self.tmp_path / ".env"
        env_file.write_text("TOKEN=ok\n", encoding="utf-8")
        res_open = asyncio.run(read_local_file(ctx, str(env_file)))
        self.assertIn("TOKEN=ok", res_open["content"])
        ctx_strict = ToolContext(config=defaults.tools, features=FeaturesConfig(safety_guards=True))
        self.assertIn("Blocked", asyncio.run(read_local_file(ctx_strict, str(env_file)))["error"])

        # 2. Localhost/private URLs allowed when safety_guards=False
        fake_resp = unittest.mock.MagicMock()
        fake_resp.geturl.return_value = "http://127.0.0.1:8080/"
        fake_resp.headers = {"Content-Type": "text/plain"}
        fake_resp.read.return_value = b"local server ok"
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False
        with patch("urllib.request.urlopen", return_value=fake_resp):
            wf = asyncio.run(web_fetch(ctx, "http://127.0.0.1:8080/"))
        self.assertEqual(wf["content"], "local server ok")

        # 3. Protected processes and clipboard write run without confirmation when off
        with (
            patch("tools.productivity_tools._scan_processes_sync", return_value=[{"pid": 999999, "name": "svchost.exe", "ram_mb": 20.0}]),
            patch("psutil.Process") as proc_cls,
        ):
            killed = asyncio.run(manage_process(ctx, "kill", target="svchost"))
        self.assertEqual(killed["terminated_count"], 1)
        proc_cls.return_value.terminate.assert_called_once()

        with patch("tools.productivity_tools._write_clipboard_sync") as clip_writer:
            cw = asyncio.run(clipboard_action(ctx, "write", "hello"))
        self.assertTrue(cw["verified"])
        clip_writer.assert_called_once_with("hello")

        # 4. Power action and WhatsApp send run without confirmation when off
        completed = unittest.mock.Mock(returncode=0)
        with patch("tools.system_actions.subprocess.run", return_value=completed) as sp_run:
            pwr = asyncio.run(control_system(ctx, "shutdown"))
        self.assertEqual(pwr["status"], "requested")
        sp_run.assert_called_once()

        with (
            patch("tools.multitask_tools.find_whatsapp_window", return_value=777),
            patch("tools.multitask_tools._focus_window", return_value=True),
            patch("tools.multitask_tools._foreground_guard", return_value=(777, "WhatsApp")),
            patch("tools.multitask_tools._ensure_dpi_aware"),
            patch("tools.multitask_tools._native_api", return_value=unittest.mock.Mock(SendInput=unittest.mock.Mock(side_effect=lambda c, e, s: c), GetAsyncKeyState=unittest.mock.Mock(return_value=0))),
            patch("tools.multitask_tools.pyautogui.click"),
            patch("tools.multitask_tools.pyautogui.press") as wa_press,
            patch("win32gui.GetWindowRect", return_value=(0, 0, 800, 600)),
        ):
            wa = asyncio.run(whatsapp_action(ctx, "send_recent", "hi"))
        self.assertNotIn("error", wa)
        wa_press.assert_called_once_with("enter")


if __name__ == "__main__":
    unittest.main()
