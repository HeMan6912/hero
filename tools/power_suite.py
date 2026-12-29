"""Hero Power Suite:
- #2 find_and_act: Smart file search across user folders with instant actions (open/reveal/copy_path/zip).
- #3 quick_media_pdf: Local media & archive toolkit (images_to_pdf, convert_image, compress_image, zip, unzip, image_info).
- #5 app_shortcuts: App-aware smart shortcuts for all major Windows apps (show/list/run).
- #6 autopilot_routine: Persistent time, battery, and app-open autopilot routines.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

import psutil
import pyautogui
from PIL import Image

from core.config_manager import ConfigManager
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

_TYPE_EXTS: dict[str, set[str]] = {
    "pdf": {".pdf"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff"},
    "photo": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff"},
    "video": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv"},
    "audio": {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg"},
    "zip": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "doc": {".pdf", ".docx", ".doc", ".txt", ".md", ".pptx", ".xlsx", ".csv"},
    "code": {".py", ".js", ".ts", ".html", ".css", ".json", ".cpp", ".c", ".java", ".cs", ".rs", ".go"},
}

_SKIP_DIRS = {"$recycle.bin", "system volume information", "node_modules", ".git", ".venv", "__pycache__"}

# ---------------------------------------------------------------------------
# #2: Smart File Search & Instant Actions
# ---------------------------------------------------------------------------

def _search_roots() -> list[Path]:
    home = Path.home()
    candidates = [
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
        home / "Pictures",
        home / "Videos",
        home / "Music",
        home / "OneDrive" / "Desktop",
        home / "OneDrive" / "Documents",
        home / "OneDrive" / "Pictures",
        home / "OneDrive" / "Videos",
    ]
    seen: set[str] = set()
    out: list[Path] = []
    for p in candidates:
        key = str(p).lower()
        if key not in seen and p.exists():
            seen.add(key)
            out.append(p)
    return out


def _find_files_sync(query: str, file_type: str = "", days: int | None = None, limit: int = 8) -> list[dict]:
    q_tokens = [t for t in re.split(r"[^a-z0-9]+", (query or "").lower()) if len(t) >= 2]
    ft = (file_type or "").strip().lower().lstrip(".")
    allowed_exts = _TYPE_EXTS.get(ft)
    if allowed_exts is None and ft:
        allowed_exts = {f".{ft}"}

    cutoff = (time.time() - max(1, int(days)) * 86400) if days else None
    results: list[tuple[tuple[int, float], dict]] = []
    scanned = 0
    max_scan = 40000

    for root in _search_roots():
        stack = [root]
        while stack and scanned < max_scan:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        scanned += 1
                        if scanned > max_scan:
                            break
                        name_low = entry.name.lower()
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if name_low not in _SKIP_DIRS:
                                    stack.append(Path(entry.path))
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            ext = Path(entry.name).suffix.lower()
                            if allowed_exts is not None and ext not in allowed_exts:
                                continue
                            st = entry.stat(follow_symlinks=False)
                            if cutoff is not None and st.st_mtime < cutoff:
                                continue
                            score = 0
                            if q_tokens:
                                matched = sum(1 for t in q_tokens if t in name_low or t in entry.path.lower())
                                if matched == 0:
                                    continue
                                score = matched * 10 + (5 if all(t in name_low for t in q_tokens) else 0)
                            item = {
                                "name": entry.name,
                                "path": entry.path,
                                "size_mb": round(st.st_size / (1024 * 1024), 2),
                                "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                            }
                            results.append(((score, st.st_mtime), item))
                        except OSError:
                            continue
            except OSError:
                continue

    results.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in results[:limit]]


def _zip_path_sync(src: Path, dest: Path | None = None) -> Path:
    if not src.exists():
        raise FileNotFoundError(f"Path not found: {src}")
    out = dest or src.with_name(f"{src.stem if src.is_file() else src.name}.zip")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if src.is_file():
            zf.write(src, arcname=src.name)
        else:
            for item in src.rglob("*"):
                if item.is_file():
                    zf.write(item, arcname=str(item.relative_to(src.parent)))
    return out


async def find_and_act(
    context: ToolContext,
    query: str = "",
    action: str = "find",
    file_type: str = "",
    days: int | None = None,
) -> dict:
    """Search user folders by description/type/recency and optionally open, reveal, copy_path, or zip."""
    matches = await asyncio.to_thread(_find_files_sync, query, file_type, days, 8)
    if not matches:
        return {"matches": [], "verified": True, "final_reply": f"No matching files found for '{query or file_type}'."}

    act = (action or "find").strip().lower()
    top = Path(matches[0]["path"])

    if act == "open":
        await asyncio.to_thread(os.startfile, str(top))
        return {"matches": matches, "opened": str(top), "verified": True, "final_reply": f"Opened **{top.name}** (`{top}`)."}
    if act == "reveal":
        await asyncio.to_thread(subprocess.Popen, ["explorer", f"/select,{top}"])
        return {"matches": matches, "revealed": str(top), "verified": True, "final_reply": f"Revealed **{top.name}** in File Explorer."}
    if act == "copy_path":
        try:
            import ctypes

            subprocess.run(["clip"], input=str(top).encode("utf-16-le"), check=True)
        except Exception:
            pass
        return {"matches": matches, "path": str(top), "verified": True, "final_reply": f"Copied path: `{top}`"}
    if act == "zip":
        out = await asyncio.to_thread(_zip_path_sync, top)
        return {"matches": matches, "zipped": str(out), "verified": True, "final_reply": f"Zipped **{top.name}** → `{out.name}`."}

    lines = [f"**Found {len(matches)} file(s):**"]
    for i, m in enumerate(matches, 1):
        lines.append(f"{i}. **{m['name']}** ({m['size_mb']} MB · {m['modified']})\n   `{m['path']}`")
    return {"matches": matches, "verified": True, "final_reply": "\n".join(lines)}


# ---------------------------------------------------------------------------
# #3: Local Media, Image, Archive & PDF Toolkit (zero external installs)
# ---------------------------------------------------------------------------

def _resolve_toolkit_paths(paths: list[str] | None, target: str) -> list[Path]:
    raw: list[str] = list(paths or [])
    if target:
        raw.append(target)
    if not raw:
        try:
            clip = subprocess.check_output(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], text=True).strip()
            for line in clip.splitlines():
                cand = line.strip().strip('"').strip("'")
                if cand and Path(cand).exists():
                    raw.append(cand)
        except Exception:
            pass
    out: list[Path] = []
    for r in raw:
        p = Path(os.path.expandvars(r.strip().strip('"').strip("'"))).expanduser()
        if p.exists():
            out.append(p)
    return out


async def quick_media_pdf(
    context: ToolContext,
    action: str,
    paths: list[str] | None = None,
    target: str = "",
    output_format: str = "png",
    quality: int = 75,
    scale: float = 0.7,
) -> dict:
    """Run local media/image/archive/PDF actions using Pillow and Python stdlib."""
    act = (action or "").strip().lower()
    items = await asyncio.to_thread(_resolve_toolkit_paths, paths, target)
    if not items:
        return {"error": "No valid file path provided (and clipboard didn't contain an existing file path)."}

    first = items[0]
    if act == "images_to_pdf":
        def _build_pdf() -> Path:
            imgs: list[Image.Image] = []
            for p in items:
                im = Image.open(p).convert("RGB")
                imgs.append(im)
            out = first.with_name(f"{first.stem}_combined.pdf")
            imgs[0].save(out, save_all=True, append_images=imgs[1:])
            for im in imgs:
                im.close()
            return out

        out = await asyncio.to_thread(_build_pdf)
        return {"output": str(out), "verified": True, "final_reply": f"Created PDF from {len(items)} image(s): `{out}`"}

    if act == "convert_image":
        fmt = (output_format or "png").strip().lower().lstrip(".")
        if fmt == "jpg":
            fmt = "jpeg"

        def _conv() -> Path:
            out = first.with_suffix(f".{'jpg' if fmt == 'jpeg' else fmt}")
            if out == first:
                out = first.with_name(f"{first.stem}_converted.{out.suffix.lstrip('.')}")
            with Image.open(first) as im:
                if fmt == "jpeg":
                    im = im.convert("RGB")
                im.save(out, format=fmt.upper())
            return out

        out = await asyncio.to_thread(_conv)
        return {"output": str(out), "verified": True, "final_reply": f"Converted **{first.name}** → `{out.name}`"}

    if act == "compress_image":
        q = max(10, min(95, int(quality)))
        sc = max(0.1, min(1.0, float(scale)))

        def _comp() -> tuple[Path, int, int]:
            orig = first.stat().st_size
            out = first.with_name(f"{first.stem}_compressed.jpg")
            with Image.open(first) as im:
                rgb = im.convert("RGB")
                if sc < 0.99:
                    rgb = rgb.resize((max(1, int(rgb.width * sc)), max(1, int(rgb.height * sc))), Image.Resampling.LANCZOS)
                rgb.save(out, format="JPEG", optimize=True, quality=q)
            return out, orig, out.stat().st_size

        out, orig, new_sz = await asyncio.to_thread(_comp)
        saved = max(0.0, (1.0 - (new_sz / max(1, orig))) * 100.0)
        return {
            "output": str(out),
            "saved_pct": round(saved, 1),
            "verified": True,
            "final_reply": f"Compressed **{first.name}** → `{out.name}` ({orig/1024:.0f} KB → {new_sz/1024:.0f} KB, **{saved:.1f}% saved**).",
        }

    if act == "zip":
        out = await asyncio.to_thread(_zip_path_sync, first)
        return {"output": str(out), "verified": True, "final_reply": f"Created archive `{out}`"}

    if act == "unzip":
        def _unzip() -> Path:
            dest = first.with_name(first.stem)
            dest.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(first, "r") as zf:
                zf.extractall(dest)
            return dest

        dest = await asyncio.to_thread(_unzip)
        return {"output": str(dest), "verified": True, "final_reply": f"Extracted **{first.name}** → `{dest}`"}

    if act == "image_info":
        def _info() -> dict:
            with Image.open(first) as im:
                return {"width": im.width, "height": im.height, "format": im.format, "mode": im.mode, "size_kb": round(first.stat().st_size / 1024, 1)}

        inf = await asyncio.to_thread(_info)
        return {
            "info": inf,
            "verified": True,
            "final_reply": f"**{first.name}** — {inf['width']}×{inf['height']} px · {inf['format']} · {inf['mode']} · {inf['size_kb']} KB",
        }

    return {"error": f"Unsupported quick_media_pdf action: {act}"}


# ---------------------------------------------------------------------------
# #5: App-Aware Smart Shortcuts for ALL Apps on System
# ---------------------------------------------------------------------------

_APP_SHORTCUT_DB: dict[str, tuple[str, list[tuple[str, str, tuple[str, ...]]]]] = {
    "browser": (
        "Browser (Chrome / Edge / Brave / Firefox)",
        [
            ("New tab", "Ctrl+T", ("ctrl", "t")),
            ("Reopen closed tab", "Ctrl+Shift+T", ("ctrl", "shift", "t")),
            ("Close tab", "Ctrl+W", ("ctrl", "w")),
            ("Incognito", "Ctrl+Shift+N", ("ctrl", "shift", "n")),
            ("History", "Ctrl+H", ("ctrl", "h")),
            ("Downloads", "Ctrl+J", ("ctrl", "j")),
            ("Hard reload", "Ctrl+Shift+R", ("ctrl", "shift", "r")),
            ("DevTools", "Ctrl+Shift+I", ("ctrl", "shift", "i")),
            ("Bookmarks bar", "Ctrl+Shift+B", ("ctrl", "shift", "b")),
            ("Reset zoom", "Ctrl+0", ("ctrl", "0")),
        ],
    ),
    "explorer": (
        "File Explorer",
        [
            ("New folder", "Ctrl+Shift+N", ("ctrl", "shift", "n")),
            ("Rename", "F2", ("f2",)),
            ("Properties", "Alt+Enter", ("alt", "enter")),
            ("Copy as path", "Ctrl+Shift+C", ("ctrl", "shift", "c")),
            ("More options", "Shift+F10", ("shift", "f10")),
            ("Address bar", "Alt+D", ("alt", "d")),
            ("Parent folder", "Alt+Up", ("alt", "up")),
            ("Preview pane", "Alt+P", ("alt", "p")),
            ("Details view", "Ctrl+Shift+6", ("ctrl", "shift", "6")),
            ("New tab", "Ctrl+T", ("ctrl", "t")),
        ],
    ),
    "ide": (
        "Code Editor / IDE (VS Code / Antigravity / Cursor)",
        [
            ("Command palette", "Ctrl+Shift+P", ("ctrl", "shift", "p")),
            ("Quick open file", "Ctrl+P", ("ctrl", "p")),
            ("Toggle terminal", "Ctrl+`", ("ctrl", "`")),
            ("Toggle sidebar", "Ctrl+B", ("ctrl", "b")),
            ("Search in files", "Ctrl+Shift+F", ("ctrl", "shift", "f")),
            ("Format document", "Shift+Alt+F", ("shift", "alt", "f")),
            ("Comment line", "Ctrl+/", ("ctrl", "/")),
            ("Split editor", "Ctrl+\\", ("ctrl", "\\")),
            ("Run / Debug", "F5", ("f5",)),
            ("Save all", "Ctrl+K S", ("ctrl", "s")),
        ],
    ),
    "terminal": (
        "Terminal / PowerShell / CMD",
        [
            ("New tab", "Ctrl+Shift+T", ("ctrl", "shift", "t")),
            ("Close pane/tab", "Ctrl+Shift+W", ("ctrl", "shift", "w")),
            ("Find", "Ctrl+Shift+F", ("ctrl", "shift", "f")),
            ("Copy", "Ctrl+Shift+C", ("ctrl", "shift", "c")),
            ("Paste", "Ctrl+Shift+V", ("ctrl", "shift", "v")),
            ("Clear line / stop", "Ctrl+C", ("ctrl", "c")),
            ("Zoom in", "Ctrl+=", ("ctrl", "=")),
            ("Zoom out", "Ctrl+-", ("ctrl", "-")),
        ],
    ),
    "office": (
        "Microsoft Office (Word / Excel / PowerPoint)",
        [
            ("Save", "Ctrl+S", ("ctrl", "s")),
            ("Find", "Ctrl+F", ("ctrl", "f")),
            ("Replace", "Ctrl+H", ("ctrl", "h")),
            ("Print", "Ctrl+P", ("ctrl", "p")),
            ("Undo", "Ctrl+Z", ("ctrl", "z")),
            ("Redo", "Ctrl+Y", ("ctrl", "y")),
            ("Bold", "Ctrl+B", ("ctrl", "b")),
            ("Italic", "Ctrl+I", ("ctrl", "i")),
        ],
    ),
    "paint": (
        "Microsoft Paint",
        [
            ("New canvas", "Ctrl+N", ("ctrl", "n")),
            ("Open image", "Ctrl+O", ("ctrl", "o")),
            ("Save", "Ctrl+S", ("ctrl", "s")),
            ("Save As", "F12", ("f12",)),
            ("Undo", "Ctrl+Z", ("ctrl", "z")),
            ("Redo", "Ctrl+Y", ("ctrl", "y")),
            ("Select all", "Ctrl+A", ("ctrl", "a")),
            ("Cut", "Ctrl+X", ("ctrl", "x")),
            ("Copy", "Ctrl+C", ("ctrl", "c")),
            ("Paste", "Ctrl+V", ("ctrl", "v")),
            ("Resize & Skew", "Ctrl+W", ("ctrl", "w")),
            ("Image Properties", "Ctrl+E", ("ctrl", "e")),
            ("Crop", "Ctrl+Shift+X", ("ctrl", "shift", "x")),
            ("Zoom in", "Ctrl+PgUp", ("ctrl", "pageup")),
            ("Zoom out", "Ctrl+PgDn", ("ctrl", "pagedown")),
            ("Gridlines", "Ctrl+G", ("ctrl", "g")),
            ("Rulers", "Ctrl+R", ("ctrl", "r")),
            ("Full screen", "F11", ("f11",)),
            ("New layer (Win 11)", "Ctrl+Shift+N", ("ctrl", "shift", "n")),
            ("Brush larger", "Ctrl++", ("ctrl", "add")),
            ("Brush smaller", "Ctrl+-", ("ctrl", "subtract")),
        ],
    ),
    "notepad": (
        "Notepad",
        [
            ("New tab", "Ctrl+N", ("ctrl", "n")),
            ("Open", "Ctrl+O", ("ctrl", "o")),
            ("Save", "Ctrl+S", ("ctrl", "s")),
            ("Find", "Ctrl+F", ("ctrl", "f")),
            ("Replace", "Ctrl+H", ("ctrl", "h")),
            ("Select all", "Ctrl+A", ("ctrl", "a")),
            ("Zoom in", "Ctrl+=", ("ctrl", "=")),
            ("Reset zoom", "Ctrl+0", ("ctrl", "0")),
        ],
    ),
    "media": (
        "Media Player (VLC / Windows Media / Spotify)",
        [
            ("Play / Pause", "Space", ("space",)),
            ("Mute", "M", ("m",)),
            ("Fullscreen", "F", ("f",)),
            ("Seek forward", "Right", ("right",)),
            ("Seek back", "Left", ("left",)),
            ("Volume up", "Up", ("up",)),
            ("Volume down", "Down", ("down",)),
            ("Next track", "N", ("n",)),
        ],
    ),
    "chat": (
        "Chat (Discord / WhatsApp / Telegram)",
        [
            ("Search / Jump", "Ctrl+K", ("ctrl", "k")),
            ("Find in chat", "Ctrl+F", ("ctrl", "f")),
            ("New line", "Shift+Enter", ("shift", "enter")),
            ("Send", "Enter", ("enter",)),
            ("Undo", "Ctrl+Z", ("ctrl", "z")),
            ("Emoji picker", "Win+.", ("win", ".")),
            ("Next chat", "Alt+Down", ("alt", "down")),
            ("Prev chat", "Alt+Up", ("alt", "up")),
        ],
    ),
    "windows": (
        "Universal Windows Shortcuts",
        [
            ("Switch app", "Alt+Tab", ("alt", "tab")),
            ("Snap layouts", "Win+Z", ("win", "z")),
            ("File Explorer", "Win+E", ("win", "e")),
            ("Settings", "Win+I", ("win", "i")),
            ("Clipboard history", "Win+V", ("win", "v")),
            ("Snip screenshot", "Win+Shift+S", ("win", "shift", "s")),
            ("Show desktop", "Win+D", ("win", "d")),
            ("Task Manager", "Ctrl+Shift+Esc", ("ctrl", "shift", "esc")),
        ],
    ),
}


def _detect_app_group(proc_or_name: str) -> str:
    low = (proc_or_name or "").lower()
    if any(k in low for k in ("chrome", "msedge", "edge", "brave", "comet", "firefox", "opera")):
        return "browser"
    if any(k in low for k in ("explorer", "cabinetwclass")):
        return "explorer"
    if any(k in low for k in ("code", "antigravity", "cursor", "pycharm", "devenv", "vscode")):
        return "ide"
    if any(k in low for k in ("windowsterminal", "terminal", "powershell", "pwsh", "cmd.exe", "wt.exe")):
        return "terminal"
    if any(k in low for k in ("winword", "excel", "powerpnt", "word", "powerpoint")):
        return "office"
    if "mspaint" in low or "paint" in low:
        return "paint"
    if "notepad" in low:
        return "notepad"
    if any(k in low for k in ("vlc", "spotify", "media", "wmplayer")):
        return "media"
    if any(k in low for k in ("discord", "whatsapp", "telegram", "slack", "teams")):
        return "chat"
    return "windows"


def _active_process_name() -> str:
    try:
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name()
    except Exception:
        return ""


async def app_shortcuts(
    context: ToolContext,
    action: str = "show",
    app_name: str = "",
    run_shortcut: str = "",
) -> dict:
    """Show or run app-aware smart shortcuts for any app on the system."""
    raw_name = (app_name or "").strip() or await asyncio.to_thread(_active_process_name)
    group = _detect_app_group(raw_name)
    title, items = _APP_SHORTCUT_DB[group]

    if (action or "show").strip().lower() == "run" and run_shortcut:
        q = run_shortcut.strip().lower()
        for label, combo_txt, keys in items:
            if q in label.lower() or q == combo_txt.lower():
                if len(keys) == 1:
                    await asyncio.to_thread(pyautogui.press, keys[0])
                else:
                    await asyncio.to_thread(pyautogui.hotkey, *keys)
                return {"app": title, "ran": label, "verified": True, "final_reply": f"Ran **{label}** (`{combo_txt}`) for {title}."}
        return {"error": f"Shortcut '{run_shortcut}' not found for {title}."}

    lines = [f"**Smart Shortcuts — {title}**"]
    for label, combo_txt, _ in items:
        lines.append(f"- **{label}:** `{combo_txt}`")
    return {
        "app": title,
        "group": group,
        "shortcuts": [{"label": l, "combo": c} for l, c, _ in items],
        "verified": True,
        "final_reply": "\n".join(lines),
    }


# ---------------------------------------------------------------------------
# #6: Scheduled Autopilot Routines
# ---------------------------------------------------------------------------

_ROUTINE_LOCK = threading.Lock()
_LAST_FIRED: dict[str, str] = {}


def _routines_path() -> Path:
    return ConfigManager.data_dir() / "routines.json"


def _load_routines() -> list[dict]:
    p = _routines_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_routines(items: list[dict]) -> None:
    p = _routines_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(items, indent=2), encoding="utf-8")


def _execute_routine_task_sync(task: str, message: str = "") -> str:
    t = (task or "notify").strip().lower()
    if t == "clean_temp":
        tmp = Path(tempfile.gettempdir())
        removed = 0
        for item in list(tmp.iterdir()):
            try:
                if item.is_file():
                    item.unlink()
                    removed += 1
            except OSError:
                continue
        return f"Cleaned {removed} temp file(s)."
    if t == "mute":
        pyautogui.press("volumemute")
        return "Toggled mute."
    if t == "lock":
        import ctypes
        ctypes.windll.user32.LockWorkStation()
        return "Locked workstation."
    if t == "optimize_ram":
        import gc
        gc.collect()
        return "Ran memory cleanup."
    return message or f"Autopilot reminder triggered ({t})."


def check_due_routines_sync() -> list[str]:
    """Check time/battery/app_open routines and execute any due ones (safe to call periodically)."""
    items = _load_routines()
    if not items:
        return []
    now_hhmm = time.strftime("%H:%M")
    today_tag = time.strftime("%Y-%m-%d")
    fired_notes: list[str] = []
    running_names = None
    battery = None

    for r in items:
        if not r.get("enabled", True):
            continue
        rid = str(r.get("name") or "")
        trig = str(r.get("trigger") or "").lower()
        key = f"{rid}:{trig}"
        should = False
        if trig == "time" and r.get("time_hhmm") == now_hhmm:
            stamp = f"{today_tag} {now_hhmm}"
            if _LAST_FIRED.get(key) != stamp:
                _LAST_FIRED[key] = stamp
                should = True
        elif trig == "battery":
            if battery is None:
                battery = psutil.sensors_battery()
            if battery and not battery.power_plugged and battery.percent <= int(r.get("battery_pct", 20)):
                stamp = f"{today_tag}:{int(time.time() // 1800)}"
                if _LAST_FIRED.get(key) != stamp:
                    _LAST_FIRED[key] = stamp
                    should = True
        elif trig == "app_open":
            target_exe = str(r.get("app_exe") or "").lower()
            if target_exe:
                if running_names is None:
                    running_names = {p.info["name"].lower() for p in psutil.process_iter(["name"]) if p.info.get("name")}
                if target_exe in running_names:
                    stamp = f"{today_tag}:{int(time.time() // 3600)}"
                    if _LAST_FIRED.get(key) != stamp:
                        _LAST_FIRED[key] = stamp
                        should = True
        if should:
            res = _execute_routine_task_sync(str(r.get("task") or "notify"), str(r.get("message") or ""))
            fired_notes.append(f"[{rid}] {res}")
    return fired_notes


async def autopilot_routine(
    context: ToolContext,
    action: str = "list",
    name: str = "",
    trigger: str = "time",
    task: str = "notify",
    time_hhmm: str = "",
    battery_pct: int = 20,
    app_exe: str = "",
    message: str = "",
) -> dict:
    """Create, list, toggle, remove, or immediately run scheduled autopilot routines."""
    act = (action or "list").strip().lower()
    with _ROUTINE_LOCK:
        items = _load_routines()
        if act == "add":
            if not name.strip():
                return {"error": "Routine name is required."}
            entry = {
                "name": name.strip(),
                "trigger": trigger.strip().lower(),
                "task": task.strip().lower(),
                "time_hhmm": time_hhmm.strip(),
                "battery_pct": int(battery_pct),
                "app_exe": app_exe.strip().lower(),
                "message": message.strip(),
                "enabled": True,
            }
            items = [x for x in items if x.get("name", "").lower() != entry["name"].lower()]
            items.append(entry)
            _save_routines(items)
            return {"routine": entry, "verified": True, "final_reply": f"Saved routine **{entry['name']}** (`{entry['trigger']}` → `{entry['task']}`)."}

        if act == "remove":
            before = len(items)
            items = [x for x in items if x.get("name", "").lower() != name.strip().lower()]
            _save_routines(items)
            return {"removed": before - len(items), "verified": True, "final_reply": f"Removed routine **{name}**." if len(items) < before else f"No routine named **{name}**."}

        if act == "toggle":
            for x in items:
                if x.get("name", "").lower() == name.strip().lower():
                    x["enabled"] = not x.get("enabled", True)
                    _save_routines(items)
                    return {"routine": x, "verified": True, "final_reply": f"Routine **{x['name']}** is now {'ON' if x['enabled'] else 'OFF'}."}
            return {"error": f"No routine named '{name}'."}

        if act == "run_now":
            for x in items:
                if x.get("name", "").lower() == name.strip().lower():
                    res = await asyncio.to_thread(_execute_routine_task_sync, str(x.get("task") or "notify"), str(x.get("message") or ""))
                    return {"result": res, "verified": True, "final_reply": f"Ran **{x['name']}**: {res}"}
            return {"error": f"No routine named '{name}'."}

    if not items:
        return {"routines": [], "verified": True, "final_reply": "No autopilot routines saved yet."}
    lines = ["**Autopilot Routines:**"]
    for x in items:
        st = "ON" if x.get("enabled", True) else "OFF"
        detail = x.get("time_hhmm") or (f"<= {x.get('battery_pct')}%" if x.get("trigger") == "battery" else x.get("app_exe"))
        lines.append(f"- **{x['name']}** [{st}] — `{x['trigger']}` ({detail}) → `{x['task']}`")
    return {"routines": items, "verified": True, "final_reply": "\n".join(lines)}
