"""Process management helper for Hero: stop, cleanup, and status."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

ROOT = Path(__file__).resolve().parents[1]


def _is_project_main(arg: str, proc, main_py: str) -> bool:
    norm = arg.lower().replace("/", "\\")
    if norm == main_py:
        return True
    if os.path.isabs(arg) or Path(arg).name.lower() != "main.py":
        return False
    # Hero.bat / pythonw may invoke `main.py` from the project directory, so
    # the argument is relative. Resolve it against the process's own working
    # directory — never against ours — so only this project's instance matches.
    try:
        cwd = proc.cwd()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return False
    if not cwd:
        return False
    return str(Path(cwd) / arg).lower().replace("/", "\\") == main_py


def find_hero_processes() -> list[psutil.Process]:
    """Match only this project's Python main.py and the compiled wake listener.

    Substring matching on the joined command line is unsafe: an editor with a
    file named main.py open, or any process mentioning the project path, must
    never be terminated.
    """
    if not psutil:
        return []
    main_py = str(ROOT / "main.py").lower().replace("/", "\\")
    current_pid = os.getpid()
    hero_procs = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if proc.pid == current_pid:
                continue
            name = (proc.info.get("name") or "").lower()
            cmdline = [str(arg) for arg in (proc.info.get("cmdline") or [])]
            # Hero runs as python/pythonw <project>\main.py; require both the
            # interpreter name and a main.py argument resolving to this root.
            is_hero_main = name.startswith("python") and any(
                _is_project_main(arg, proc, main_py) for arg in cmdline
            )
            is_wake = name == "wake-listener.exe"
            if is_hero_main or is_wake:
                hero_procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return hero_procs


def stop_all(silent: bool = False) -> int:
    procs = find_hero_processes()
    count = len(procs)
    if count == 0:
        if not silent:
            print("[INFO] Hero is not currently running.")
        return 0

    for proc in procs:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    # Wait briefly for graceful exit, then force kill if any remain
    gone, alive = psutil.wait_procs(procs, timeout=1.5)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    if not silent:
        print(f"[SUCCESS] Successfully stopped {count} Hero process(es).")
    return count


def is_running() -> bool:
    return len(find_hero_processes()) > 0


def launch_hero(show: bool = True) -> int:
    """Start Hero cleanly in the background without opening a console window."""
    pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    python_cli = ROOT / ".venv" / "Scripts" / "python.exe"
    exe = pythonw if pythonw.exists() else (python_cli if python_cli.exists() else Path(sys.executable))
    cmd = [str(exe), str(ROOT / "main.py")]
    if show:
        cmd.append("--show")
    flags = 0
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        if breakaway:
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags | breakaway,
                    close_fds=True,
                )
                return proc.pid
            except OSError:
                pass
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    return proc.pid


def toggle_hero(show: bool = True) -> str:
    """Stop Hero if running; otherwise launch a clean single Hero instance."""
    if is_running():
        stop_all(silent=True)
        return "stopped"
    launch_hero(show=show)
    return "started"


def sync_windows_autostart(enabled: bool) -> bool:
    """Create or remove Hero's Startup folder shortcut so Hero launches quietly at login."""
    if sys.platform != "win32":
        return False
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return False
    startup_lnk = Path(appdata) / "Microsoft/Windows/Start Menu/Programs/Startup/Hero.lnk"
    if not enabled:
        try:
            startup_lnk.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    import win32com.client

    startup_lnk.parent.mkdir(parents=True, exist_ok=True)
    shell = win32com.client.Dispatch("WScript.Shell")
    sc = shell.CreateShortcut(str(startup_lnk))
    pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    sc.TargetPath = str(pythonw if pythonw.exists() else Path(sys.executable))
    sc.Arguments = f'"{ROOT / "main.py"}"'
    sc.WorkingDirectory = str(ROOT)
    ico = ROOT / "assets" / "hero.ico"
    if ico.exists():
        sc.IconLocation = f"{ico},0"
    sc.Description = "Hero AI Assistant (Tray Auto-Start)"
    sc.WindowStyle = 7
    sc.Save()
    return True


def trim_current_process_memory() -> bool:
    """Release unused Python/Qt/native working-set pages while Hero sits idle."""
    import gc

    gc.collect()
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL
        return bool(psapi.EmptyWorkingSet(k32.GetCurrentProcess()))
    except Exception:
        return False


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "stop":
        stop_all(silent=False)
    elif action == "cleanup":
        stop_all(silent=True)
    elif action == "launch":
        stop_all(silent=True)
        pid = launch_hero(show="--hidden" not in sys.argv[2:])
        print(f"[SUCCESS] Started Hero (PID {pid}).")
    elif action == "toggle":
        result = toggle_hero(show="--hidden" not in sys.argv[2:])
        print(f"[SUCCESS] Hero {result}.")
    elif action == "status":
        if is_running():
            print("[INFO] Hero is currently running.")
        else:
            print("[INFO] Hero is stopped.")
    else:
        print(f"Unknown action: {action}")
