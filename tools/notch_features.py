"""Bob-the-Notchling inspired Windows features: live AI coding session monitor & switcher."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os

import psutil
import win32con
import win32gui
import win32process

from tools.system_actions import _focus_window
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)
_DWMWA_CLOAKED = 14
_dwmapi = getattr(ctypes, "windll", None) and getattr(ctypes.windll, "dwmapi", None)

_IGNORED_BG_EXES = {
    "textinputhost.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "searchapp.exe",
    "startmenuexperiencehost.exe",
    "lockapp.exe",
    "applicationframehost.exe",
    "widgets.exe",
    "widgetservice.exe",
    "runtimebroker.exe",
    "backgroundtaskhost.exe",
    "sihost.exe",
    "dwm.exe",
    "csrss.exe",
    "dllhost.exe",
    "ctfmon.exe",
    "smartscreen.exe",
    "securityhealthsystray.exe",
    "nvidia share.exe",
    "nvidia overlay.exe",
    "nvcontainer.exe",
    "rtkauduservice64.exe",
    "igcctray.exe",
    "microsoft.cmdpal.ui.exe",
    "phoneexperiencehost.exe",
    "yourphone.exe",
    "onedrive.exe",
    "msedgewebview2.exe",
    "webviewhost.exe",
    "gamebar.exe",
    "gamebarftserver.exe",
    "taskhostw.exe",
    "conhost.exe",
    "audiodg.exe",
    "cortana.exe",
    "settings.exe",
    "systemsettings.exe",
    "crossdeviceservice.exe",
}


def _is_window_cloaked(hwnd: int) -> bool:
    if not _dwmapi:
        return False
    try:
        cloaked = ctypes.c_int(0)
        rc = _dwmapi.DwmGetWindowAttribute(
            int(hwnd), _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return rc == 0 and bool(cloaked.value)
    except Exception:
        return False


def _is_background_window(hwnd: int) -> bool:
    """True for tool/overlay/owned/no-activate windows that don't behave like taskbar apps."""
    try:
        ex_style = int(win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE))
        is_app_win = bool(ex_style & win32con.WS_EX_APPWINDOW)
        if not is_app_win and (ex_style & (win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE)):
            return True
        if not is_app_win and win32gui.GetWindow(hwnd, win32con.GW_OWNER):
            return True
    except Exception:
        return False
    return False


def _is_ignored_bg_exe(exe_name: str, is_active: bool = False) -> bool:
    low = (exe_name or "").strip().lower()
    if not low:
        return True
    if low in _IGNORED_BG_EXES:
        # Allow System Settings only when the user is actively looking at it.
        if is_active and low in {"systemsettings.exe", "settings.exe"}:
            return False
        return True
    if low.startswith("powertoys") and not is_active:
        return True
    return False

_IDE_EXECUTABLES = {
    "antigravity ide.exe": ("Antigravity IDE", "ide"),
    "code.exe": ("VS Code", "ide"),
    "cursor.exe": ("Cursor", "ai-ide"),
    "windsurf.exe": ("Windsurf", "ai-ide"),
    "claude.exe": ("Claude", "ai-agent"),
    "codex.exe": ("Codex", "ai-agent"),
    "opencode.exe": ("OpenCode", "ai-agent"),
    "pycharm64.exe": ("PyCharm", "ide"),
    "idea64.exe": ("IntelliJ IDEA", "ide"),
    "devenv.exe": ("Visual Studio", "ide"),
}

_AI_TITLE_KEYWORDS = (
    "claude code", "claude", "codex", "opencode", "copilot",
    "cursor", "antigravity", "gemini", "aider", "windsurf",
)

_APP_NAME_MAP = {
    "antigravity ide.exe": ("Antigravity IDE", "ide"),
    "code.exe": ("VS Code", "ide"),
    "cursor.exe": ("Cursor", "ide"),
    "windsurf.exe": ("Windsurf", "ide"),
    "pycharm64.exe": ("PyCharm", "ide"),
    "idea64.exe": ("IntelliJ IDEA", "ide"),
    "devenv.exe": ("Visual Studio", "ide"),
    "chrome.exe": ("Chrome", "browser"),
    "msedge.exe": ("Edge", "browser"),
    "comet.exe": ("Comet", "browser"),
    "firefox.exe": ("Firefox", "browser"),
    "brave.exe": ("Brave", "browser"),
    "opera.exe": ("Opera", "browser"),
    "windowsterminal.exe": ("Terminal", "terminal"),
    "wt.exe": ("Terminal", "terminal"),
    "powershell.exe": ("PowerShell", "terminal"),
    "pwsh.exe": ("PowerShell", "terminal"),
    "cmd.exe": ("Command Prompt", "terminal"),
    "spotify.exe": ("Spotify", "media"),
    "vlc.exe": ("VLC", "media"),
    "explorer.exe": ("File Explorer", "explorer"),
    "notepad.exe": ("Notepad", "editor"),
    "notepad++.exe": ("Notepad++", "editor"),
    "winword.exe": ("Word", "editor"),
    "excel.exe": ("Excel", "editor"),
    "powerpnt.exe": ("PowerPoint", "editor"),
    "discord.exe": ("Discord", "chat"),
    "slack.exe": ("Slack", "chat"),
    "teams.exe": ("Teams", "chat"),
    "ms-teams.exe": ("Teams", "chat"),
    "whatsapp.exe": ("WhatsApp", "chat"),
    "telegram.exe": ("Telegram", "chat"),
    "whatsapp.root.exe": ("WhatsApp", "chat"),
}

_IGNORED_SHELL_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow",
}

_CATEGORY_PREPARATION = {
    "browser": "browser tabs, web navigation, search, reading page/screen, and clicking web controls",
    "ide": "code editing, IDE shortcuts, terminal/test commands, and screen inspection",
    "terminal": "shell/CLI commands, typing commands cleanly, and reading terminal output",
    "media": "play/pause/next/previous media keys, volume, and Bluetooth/audio output switching",
    "explorer": "file management (move/copy/rename/zip), opening folders, and search",
    "editor": "literal typing, formatting/save shortcuts, and reading or summarizing documents",
    "chat": "typing replies, switching threads/channels, and voice dictation",
    "app": "window focus, keyboard shortcuts, UI clicking, and reading screen text",
}


def _pretty_app_label(exe_name: str, title: str) -> tuple[str, str]:
    low = (exe_name or "").strip().lower()
    if low in _APP_NAME_MAP:
        return _APP_NAME_MAP[low]
    if low.startswith("powertoys"):
        return "PowerToys", "app"
    if low.startswith("antigravity"):
        return "Antigravity", "ide"
    stem = low[:-4] if low.endswith(".exe") else low
    if stem in {"applicationframehost", "systemsettings"} or "settings" in (title or "").lower():
        if "settings" in (title or "").lower():
            return "Settings", "app"
    if "." in stem:
        stem = stem.split(".", 1)[0]
    clean = stem.replace("-", " ").replace("_", " ").strip()
    label = clean.title() if clean else (title[:18] or "App")
    if len(label) > 16:
        label = label[:15].rstrip() + "…"
    return label, "app"


def scan_running_apps_sync(limit: int = 12, target_hwnd: int | None = None) -> list[dict]:
    """Return currently visible running desktop applications with the active app marked."""
    own_pid = os.getpid()
    try:
        fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
    except Exception:
        fg_hwnd = 0
    pid_cache: dict[int, tuple[str, float]] = {}
    found: list[dict] = []
    seen_hwnd: set[int] = set()
    active_hwnd = fg_hwnd

    # If Hero itself currently owns foreground, prefer its remembered target window.
    if fg_hwnd:
        try:
            _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
            if fg_pid == own_pid and target_hwnd:
                active_hwnd = int(target_hwnd)
        except Exception:
            pass

    def _enum_cb(hwnd: int, _extra) -> bool:
        if len(found) >= limit * 3:
            return False
        if hwnd in seen_hwnd or not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            if win32gui.IsIconic(hwnd):
                return True
        except Exception:
            pass
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return True
        try:
            cls = win32gui.GetClassName(hwnd)
            if cls in _IGNORED_SHELL_CLASSES:
                return True
            if _is_window_cloaked(hwnd) or _is_background_window(hwnd):
                return True
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if (right - left) < 80 or (bottom - top) < 50:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            return True
        if not pid or pid == own_pid:
            return True
        info = pid_cache.get(pid)
        if info is None:
            try:
                p = psutil.Process(pid)
                pname = p.name().lower()
                ram_mb = round(p.memory_info().rss / (1024 * 1024), 1)
                info = (pname, ram_mb)
            except Exception:
                info = ("", 0.0)
            pid_cache[pid] = info
        pname, ram_mb = info
        is_active = int(hwnd) == int(active_hwnd)
        if _is_ignored_bg_exe(pname, is_active=is_active):
            return True
        label, category = _pretty_app_label(pname, title)
        seen_hwnd.add(hwnd)
        found.append({
            "name": label,
            "exe": pname,
            "category": category,
            "pid": pid,
            "hwnd": int(hwnd),
            "title": title[:85],
            "memory_mb": ram_mb,
            "is_active": is_active,
        })
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        log.debug("EnumWindows failed scanning running apps", exc_info=True)

    found.sort(key=lambda item: (0 if item["is_active"] else 1))
    return found[:limit]


def describe_app_command_context(apps: list[dict]) -> str:
    """Format live running apps and tailored command readiness for the AI router."""
    if not apps:
        return ""
    active = next((a for a in apps if a.get("is_active")), apps[0])
    prep = _CATEGORY_PREPARATION.get(active.get("category", "app"), _CATEGORY_PREPARATION["app"])
    others = []
    seen_names = {active.get("name")}
    for app in apps:
        nm = str(app.get("name") or "").strip()
        if nm and nm not in seen_names:
            seen_names.add(nm)
            others.append(nm)
    lines = [
        f"Live active app right now: {active.get('name')} "
        f"(\"{active.get('title')}\", exe={active.get('exe')}, "
        f"hwnd={active.get('hwnd')}, type={active.get('category')}).",
        f"Prepared command capabilities for {active.get('name')}: {prep}.",
    ]
    if others:
        lines.append(f"Other running desktop apps ({len(others)}): {', '.join(others[:8])}.")
    return "\n".join(lines)


def scan_coding_sessions_sync(limit: int = 8) -> list[dict]:
    """Scan open IDEs and AI coding terminals on Windows quickly."""
    own_pid = os.getpid()
    pid_cache: dict[int, tuple[str, float]] = {}
    found: list[dict] = []
    seen_hwnd: set[int] = set()

    def _enum_cb(hwnd: int, _extra) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title or hwnd in seen_hwnd:
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            return True
        if not pid or pid == own_pid:
            return True
        info = pid_cache.get(pid)
        if info is None:
            try:
                p = psutil.Process(pid)
                pname = p.name().lower()
                ram_mb = round(p.memory_info().rss / (1024 * 1024), 1)
                info = (pname, ram_mb)
            except Exception:
                info = ("", 0.0)
            pid_cache[pid] = info
        pname, ram_mb = info
        if not pname:
            return True

        t_low = title.lower()
        if pname in _IDE_EXECUTABLES:
            label, kind = _IDE_EXECUTABLES[pname]
        elif pname in {"windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe", "cmd.exe"} and any(
            k in t_low for k in _AI_TITLE_KEYWORDS
        ):
            matched_kw = next((k.title() for k in _AI_TITLE_KEYWORDS if k in t_low), "CLI Agent")
            label, kind = f"{matched_kw} CLI", "ai-agent"
        elif any(k in t_low for k in ("claude code", "codex", "opencode", "copilot cli", "cursor")):
            label, kind = title[:24], "ai-agent"
        else:
            return True

        seen_hwnd.add(hwnd)
        found.append({
            "name": label,
            "kind": kind,
            "pid": pid,
            "hwnd": hwnd,
            "title": title[:90],
            "memory_mb": ram_mb,
        })
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        log.debug("EnumWindows failed scanning coding sessions", exc_info=True)
    found.sort(key=lambda s: (0 if s["kind"] == "ai-agent" else 1, -s["memory_mb"]))
    return found[:limit]


def focus_coding_hwnd_sync(hwnd: int) -> dict:
    if not hwnd or not win32gui.IsWindow(hwnd):
        return {"error": "That coding window is no longer open."}
    title = (win32gui.GetWindowText(hwnd) or "").strip()
    if not _focus_window(hwnd):
        return {"error": f"Couldn't bring '{title or 'window'}' to the front."}
    return {"focused": title, "hwnd": hwnd, "verified": True, "final_reply": f"Focused {title or 'coding window'}."}


async def coding_sessions(
    context: ToolContext,
    action: str = "list",
    target: str = "",
) -> dict:
    """List open AI coding tools & IDEs ('list') or switch to one ('focus')."""
    act = (action or "list").strip().lower()
    sessions = await asyncio.to_thread(scan_coding_sessions_sync, 10)
    if act == "list":
        if not sessions:
            return {
                "sessions": [],
                "verified": True,
                "final_reply": "No active AI coding tools or IDEs open right now.",
            }
        lines = [f"- {s['name']}: {s['title']} ({s['memory_mb']} MB)" for s in sessions]
        return {
            "count": len(sessions),
            "sessions": sessions,
            "verified": True,
            "final_reply": f"Active coding sessions ({len(sessions)}):\n" + "\n".join(lines),
        }

    if act == "focus":
        needle = (target or "").strip().lower()
        if not needle:
            if not sessions:
                return {"error": "No active coding sessions found."}
            return await asyncio.to_thread(focus_coding_hwnd_sync, sessions[0]["hwnd"])
        hit = next(
            (s for s in sessions if needle in s["name"].lower() or needle in s["title"].lower()),
            None,
        )
        if hit is None:
            return {"error": f"No open coding session matched '{target}'."}
        return await asyncio.to_thread(focus_coding_hwnd_sync, hit["hwnd"])

    return {"error": f"Unknown coding_sessions action '{action}'."}
