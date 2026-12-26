"""Process matching must be exact: never terminate unrelated processes."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil

from tools import process_manager

MAIN = str(process_manager.ROOT / "main.py")


def _proc(pid, name, cmdline, cwd=None):
    proc = SimpleNamespace(pid=pid, info={"name": name, "cmdline": cmdline})
    proc.cwd = lambda: cwd
    return proc


class FindHeroProcessesTest(unittest.TestCase):
    def _find(self, procs):
        with patch.object(psutil, "process_iter", return_value=iter(procs)):
            return process_manager.find_hero_processes()

    def test_python_running_project_main_matches(self):
        hero = _proc(101, "python.exe", [r"C:\Python312\python.exe", MAIN])
        self.assertEqual(self._find([hero]), [hero])

    def test_pythonw_and_forward_slashes_match(self):
        hero = _proc(102, "pythonw.exe", ["pythonw", MAIN.replace("\\", "/")])
        self.assertEqual(self._find([hero]), [hero])

    def test_relative_main_py_resolved_against_process_cwd_matches(self):
        # launch_hero.bat starts `pythonw main.py` from the project directory.
        hero = _proc(111, "pythonw.exe", ["pythonw", "main.py", "--show"],
                     cwd=str(process_manager.ROOT))
        self.assertEqual(self._find([hero]), [hero])

    def test_relative_main_py_from_other_directory_is_not_matched(self):
        other = _proc(112, "pythonw.exe", ["pythonw", "main.py"],
                      cwd=r"D:\elsewhere")
        self.assertEqual(self._find([other]), [])

    def test_relative_main_py_with_unknown_cwd_is_not_matched(self):
        other = _proc(113, "pythonw.exe", ["pythonw", "main.py"], cwd=None)
        self.assertEqual(self._find([other]), [])

    def test_relative_main_py_with_denied_cwd_is_skipped(self):
        hero = _proc(114, "pythonw.exe", ["pythonw", "main.py"])

        def denied():
            raise psutil.AccessDenied(114)

        hero.cwd = denied
        self.assertEqual(self._find([hero]), [])

    def test_editor_mentioning_main_py_is_not_matched(self):
        editor = _proc(103, "Code.exe", ["Code.exe", MAIN, "--goto"])
        self.assertEqual(self._find([editor]), [])

    def test_other_projects_main_py_is_not_matched(self):
        other = _proc(104, "python.exe", ["python", r"D:\elsewhere\main.py"])
        self.assertEqual(self._find([other]), [])

    def test_substring_main_py_argument_is_not_matched(self):
        other = _proc(105, "python.exe", ["python", MAIN + ".bak"])
        self.assertEqual(self._find([other]), [])

    def test_non_python_executable_is_not_matched(self):
        other = _proc(106, "notepad.exe", ["notepad.exe", MAIN])
        self.assertEqual(self._find([other]), [])

    def test_wake_listener_exe_matches(self):
        wake = _proc(107, "wake-listener.exe", [r"C:\Users\x\.hero\bin\wake-listener.exe"])
        self.assertEqual(self._find([wake]), [wake])

    def test_wake_substring_in_other_process_is_not_matched(self):
        editor = _proc(108, "Code.exe", ["Code.exe", r"audio\wake_listener.cs"])
        python = _proc(109, "python.exe", ["python", "-c", "print('wake-listener')"])
        self.assertEqual(self._find([editor, python]), [])

    def test_current_pid_is_excluded(self):
        me = _proc(os.getpid(), "python.exe", ["python", MAIN])
        self.assertEqual(self._find([me]), [])

    def test_access_denied_processes_are_skipped(self):
        class Denied:
            pid = 999

            @property
            def info(self):
                raise psutil.AccessDenied(999)

        hero = _proc(110, "python.exe", ["python", MAIN])
        self.assertEqual(self._find([Denied(), hero]), [hero])


class StopAllTest(unittest.TestCase):
    def test_only_matched_processes_are_terminated(self):
        hero = _proc(201, "python.exe", ["python", MAIN])
        hero.terminate = lambda: terminated.append(hero.pid)
        editor = _proc(202, "Code.exe", ["Code.exe", MAIN])
        editor.terminate = lambda: terminated.append(editor.pid)
        terminated = []
        with patch.object(psutil, "process_iter", return_value=iter([hero, editor])), \
             patch.object(psutil, "wait_procs", return_value=([hero], [])):
            count = process_manager.stop_all(silent=True)
        self.assertEqual(count, 1)
        self.assertEqual(terminated, [201])


class ToggleHeroTest(unittest.TestCase):
    def test_toggle_stops_when_running(self):
        with patch.object(process_manager, "is_running", return_value=True), \
             patch.object(process_manager, "stop_all", return_value=1) as stop_mock, \
             patch.object(process_manager, "launch_hero") as launch_mock:
            outcome = process_manager.toggle_hero()
        self.assertEqual(outcome, "stopped")
        stop_mock.assert_called_once_with(silent=True)
        launch_mock.assert_not_called()

    def test_toggle_launches_when_stopped(self):
        with patch.object(process_manager, "is_running", return_value=False), \
             patch.object(process_manager, "stop_all") as stop_mock, \
             patch.object(process_manager, "launch_hero", return_value=999) as launch_mock:
            outcome = process_manager.toggle_hero(show=True)
        self.assertEqual(outcome, "started")
        stop_mock.assert_not_called()
        launch_mock.assert_called_once_with(show=True)

    def test_launch_hero_spawns_detached_process(self):
        from unittest.mock import MagicMock

        fake_proc = MagicMock(pid=4321)
        with patch("tools.process_manager.subprocess.Popen", return_value=fake_proc) as popen_mock:
            pid = process_manager.launch_hero(show=True)
        self.assertEqual(pid, 4321)
        kwargs = popen_mock.call_args.kwargs
        self.assertTrue(kwargs.get("close_fds"))
        self.assertEqual(kwargs.get("stdin"), process_manager.subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()