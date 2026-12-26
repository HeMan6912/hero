"""Detail-reporting regressions: honest verification claims and readable replies.

Offline only: os.startfile, subprocess and window enumeration are mocked, and
music searches run against a temporary folder, never the real B:\\MUSICS.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.config_manager import ConfigModel
from tools import system_actions as actions
from tools import vision_tools
from tools.local_search import LocalFileIndex, make_search_handler
from tools.tool_registry import ToolContext


class PlayMusicTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.music = self.tmp / "Music"
        self.music.mkdir()
        self.context = ToolContext(ConfigModel().tools)
        self.start = Mock()
        real_is_dir = Path.is_dir
        tmp_prefix = str(self.tmp)

        def scoped_is_dir(path):
            # Keep the real B:\MUSICS and OneDrive out of the test entirely.
            return str(path).startswith(tmp_prefix) and real_is_dir(path)

        for item in (
            patch.object(actions.Path, "home", return_value=self.tmp),
            patch.object(actions.Path, "is_dir", autospec=True, side_effect=scoped_is_dir),
            patch.object(actions.os, "startfile", self.start),
        ):
            item.start()
            self.addCleanup(item.stop)

    def add_song(self, name: str, mtime: float | None = None) -> Path:
        path = self.music / name
        path.write_bytes(b"audio")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def play(self, song: str = "") -> dict:
        return asyncio.run(actions.play_music(self.context, song))

    def test_open_is_not_verified_playback(self):
        self.add_song("track.mp3")
        result = self.play("track")
        self.assertNotIn("error", result)
        self.assertFalse(result["verified"])
        self.assertEqual(result["status"], "open_requested")
        self.assertIn("not verified", result["final_reply"])
        self.assertNotIn("Now playing", result["final_reply"])
        self.start.assert_called_once()

    def test_exact_title_wins_over_substring(self):
        self.add_song("believe remix.mp3", mtime=2000)
        exact = self.add_song("believe.mp3", mtime=1000)
        result = self.play("believe")
        self.assertEqual(result["path"], str(exact))

    def test_newest_substring_match_wins(self):
        self.add_song("believe old.mp3", mtime=1000)
        newer = self.add_song("believe new.mp3", mtime=2000)
        result = self.play("believe")
        self.assertEqual(result["path"], str(newer))

    def test_token_tie_broken_by_recency(self):
        self.add_song("cat dog.mp3", mtime=1000)
        newer = self.add_song("dog cat.mp3", mtime=2000)
        # Neither stem contains the full query, so token scoring decides.
        result = self.play("cat bird")
        self.assertEqual(result["path"], str(newer))

    def test_no_match_never_opens_anything(self):
        self.add_song("track.mp3")
        result = self.play("nothing like this")
        self.assertIn("error", result)
        self.assertIn("final_reply", result)
        self.start.assert_not_called()

    def test_empty_collection_is_an_honest_error(self):
        result = self.play("anything")
        self.assertIn("error", result)
        self.start.assert_not_called()

    def test_startfile_failure_is_reported(self):
        self.add_song("track.mp3")
        self.start.side_effect = OSError("no association")
        result = self.play("track")
        self.assertIn("error", result)
        self.assertFalse(result["verified"])


class DiagnosticsReplyTests(unittest.TestCase):
    def run_diag(self, data: dict) -> dict:
        with patch.object(actions, "_collect_diagnostics", return_value=data):
            return asyncio.run(actions.get_pc_diagnostics(ToolContext(ConfigModel().tools)))

    def test_summary_covers_cpu_ram_disk_battery(self):
        data = {"cpu_percent": 12.4, "ram_used_gb": 5.2, "ram_total_gb": 8.0,
                "ram_percent": 65, "disk_free_gb": 120.0, "disk_percent": 74,
                "battery_percent": 82.0, "battery_plugged_in": True}
        result = self.run_diag(data)
        self.assertTrue(result["verified"])
        reply = result["final_reply"]
        for fragment in ("CPU 12%", "5.2/8.0 GB", "120 GB free", "battery 82% (charging)"):
            self.assertIn(fragment, reply)
        self.assertEqual(result["cpu_percent"], 12.4)  # raw data preserved

    def test_no_battery_on_desktop(self):
        data = {"cpu_percent": 3.0, "ram_used_gb": 2.0, "ram_total_gb": 16.0,
                "ram_percent": 12, "disk_free_gb": 400.0, "disk_percent": 20,
                "battery_percent": None, "battery_plugged_in": None}
        self.assertNotIn("battery", self.run_diag(data)["final_reply"])


class ListWindowsReplyTests(unittest.TestCase):
    def list_windows(self, windows: list[dict]) -> dict:
        with patch.object(actions, "_list_windows", return_value=windows):
            return asyncio.run(actions.control_window(ToolContext(ConfigModel().tools), "list_windows"))

    def test_reply_counts_and_names_windows(self):
        windows = [{"hwnd": i, "title": f"Window {i}", "process": "app.exe"} for i in range(7)]
        result = self.list_windows(windows)
        self.assertEqual(result["count"], 7)
        self.assertIn("7 app window(s) open", result["final_reply"])
        self.assertIn("Window 0", result["final_reply"])
        self.assertIn("and 2 more", result["final_reply"])

    def test_empty_desktop_reply(self):
        result = self.list_windows([])
        self.assertEqual(result["count"], 0)
        self.assertIn("No eligible app windows", result["final_reply"])


class SafeCommandReplyTests(unittest.TestCase):
    def setUp(self):
        self.context = ToolContext(ConfigModel().tools)

    def run_command(self, command: str) -> dict:
        return asyncio.run(actions.execute_safe_command(self.context, command))

    def test_empty_command_has_final_reply(self):
        result = self.run_command("   ")
        self.assertIn("error", result)
        self.assertIn("final_reply", result)
        self.assertFalse(result["verified"])

    def test_declined_command_has_final_reply_and_never_runs(self):
        self.context.config.confirm_mutating_commands = True
        self.context.confirm = AsyncMock(return_value=False)
        with patch.object(actions.subprocess, "run") as run:
            result = self.run_command("del important.txt")
        self.assertIn("error", result)
        self.assertTrue(result["declined"])
        self.assertIn("final_reply", result)
        run.assert_not_called()

    def test_success_summarizes_exit_code_and_output(self):
        completed = Mock(returncode=0, stdout=b"hello world\nsecond line\n", stderr=b"")
        with patch.object(actions.subprocess, "run", return_value=completed):
            result = self.run_command("echo hello world")
        self.assertTrue(result["verified"])
        self.assertIn("exit code 0", result["final_reply"])
        self.assertIn("hello world", result["final_reply"])
        self.assertNotIn("second line", result["final_reply"])

    def test_nonzero_exit_is_an_error_with_output_kept(self):
        completed = Mock(returncode=2, stdout=b"", stderr=b"bad thing happened\n")
        with patch.object(actions.subprocess, "run", return_value=completed):
            result = self.run_command("missing-tool")
        self.assertIn("error", result)
        self.assertIn("code 2", result["error"])
        self.assertFalse(result["verified"])
        self.assertIn("bad thing happened", result["final_reply"])
        self.assertEqual(result["stderr"], "bad thing happened\n")

    def test_timeout_has_final_reply(self):
        import subprocess as real_subprocess
        with patch.object(actions.subprocess, "run",
                          side_effect=real_subprocess.TimeoutExpired("cmd", 30)):
            result = self.run_command("slow-command")
        self.assertIn("error", result)
        self.assertIn("timed out", result["error"])
        self.assertIn("final_reply", result)


class SearchReplyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "files"
        self.root.mkdir()
        (self.root / "report final.docx").write_text("x", encoding="utf-8")
        (self.root / "report draft.docx").write_text("x", encoding="utf-8")
        (self.root / "notes.txt").write_text("x", encoding="utf-8")
        cfg = ConfigModel().tools
        cfg.search_roots = [str(self.root)]
        data_dir = self.tmp / "data"
        data_dir.mkdir()
        self.index = LocalFileIndex(cfg, data_dir)
        self.addCleanup(self.index.stop)
        self.index._scan_roots(self.index.roots)
        self.handler = make_search_handler(self.index)
        self.context = ToolContext(cfg)

    def search(self, query: str) -> dict:
        return asyncio.run(self.handler(self.context, query))

    def test_matches_get_readable_summary(self):
        result = self.search("report")
        self.assertEqual(result["match_count"], 2)
        self.assertIn("Found 2 file(s)", result["final_reply"])
        self.assertIn("report", result["final_reply"])

    def test_no_match_is_honest(self):
        result = self.search("zebra")
        self.assertEqual(result["match_count"], 0)
        self.assertIn("No indexed files match", result["final_reply"])

    def test_empty_query_asks_for_terms(self):
        result = self.search("   ")
        self.assertIn("final_reply", result)
        self.assertIn("search for", result["final_reply"])

    def test_building_index_is_disclosed(self):
        self.index._scanning = True
        try:
            result = self.search("report")
            self.assertIn("still building", result["final_reply"])
        finally:
            self.index._scanning = False


class WebSearchReplyTests(unittest.TestCase):
    def test_reply_names_engine_and_query_not_raw_url(self):
        with patch.object(actions.os, "startfile") as start:
            result = asyncio.run(actions.web_search(ToolContext(ConfigModel().tools), "a & b", "youtube"))
        start.assert_called_once()
        self.assertIn("YouTube", result["final_reply"])
        self.assertIn('"a & b"', result["final_reply"])
        self.assertNotIn("https://", result["final_reply"])
        self.assertFalse(result["verified"])

    def test_empty_query_fails_before_opening(self):
        with patch.object(actions.os, "startfile") as start:
            result = asyncio.run(actions.web_search(ToolContext(ConfigModel().tools), "  "))
        self.assertIn("error", result)
        start.assert_not_called()


class CaptureReplyTests(unittest.TestCase):
    def test_capture_reply_describes_the_shot(self):
        info = {"path": "capture-test.png", "width": 1920, "height": 1080}
        with patch.object(vision_tools, "capture_full_screen", return_value=info):
            result = asyncio.run(vision_tools.capture_screen(ToolContext(ConfigModel().tools)))
        self.assertEqual(result["final_reply"], "Captured full screen (1920×1080).")
        self.assertEqual(result["_image_path"], "capture-test.png")


if __name__ == "__main__":
    unittest.main(verbosity=2)