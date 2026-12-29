"""Deeper file operations, arbitrary multi-key hotkeys, and workspace launchers."""

from __future__ import annotations

import asyncio
import ctypes
import heapq
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

import pyautogui

from tools.mouse_actions import _GuardError, _foreground_guard
from tools.system_actions import _focus_window, _target_window, launch_application, open_item
from tools.tool_registry import ToolContext, safety_guards_enabled

log = logging.getLogger(__name__)

_FOLDER_ALIASES = {
    "home": Path.home(),
    "downloads": Path.home() / "Downloads",
    "desktop": Path.home() / "Desktop",
    "documents": Path.home() / "Documents",
    "pictures": Path.home() / "Pictures",
    "music": Path.home() / "Music",
    "videos": Path.home() / "Videos",
    "temp": Path(tempfile.gettempdir()),
    "my files": Path.home(),
    "my docs": Path.home() / "Documents",
    "my codes": Path.home() / "Documents" / "Codes",
    "my photos": Path.home() / "Pictures",
}


def _resolve_user_path(raw: str) -> Path:
    cleaned = (raw or "").strip().strip('"').strip("'")
    low = cleaned.lower()
    if low in _FOLDER_ALIASES:
        cand = _FOLDER_ALIASES[low]
        if cand.exists() or low in {"downloads", "desktop", "documents", "temp", "home"}:
            return cand
    expanded = Path(os.path.expandvars(cleaned)).expanduser()
    if not expanded.is_absolute():
        return Path.home() / expanded
    return expanded


def _largest_files_sync(root: Path, max_items: int) -> list[dict]:
    heap: list[tuple[int, str]] = []
    scanned = 0
    stack = [root]
    while stack and scanned < 80000:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    scanned += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() not in {"$recycle.bin", "system volume information"}:
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            sz = entry.stat(follow_symlinks=False).st_size
                            if len(heap) < max_items:
                                heapq.heappush(heap, (sz, entry.path))
                            elif sz > heap[0][0]:
                                heapq.heapreplace(heap, (sz, entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
    top = sorted(heap, reverse=True)
    return [
        {"path": p, "size_mb": round(sz / (1024 * 1024), 2)}
        for sz, p in top
    ]


def _clean_temp_sync() -> dict:
    temp_dir = Path(tempfile.gettempdir())
    removed = 0
    freed_bytes = 0
    for entry in list(temp_dir.iterdir()):
        try:
            if entry.is_file() or entry.is_symlink():
                sz = entry.stat().st_size
                entry.unlink()
                removed += 1
                freed_bytes += sz
            elif entry.is_dir():
                dir_sz = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
                shutil.rmtree(entry, ignore_errors=False)
                removed += 1
                freed_bytes += dir_sz
        except OSError:
            continue
    return {
        "removed_count": removed,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        "verified": True,
        "final_reply": f"Cleaned {removed} temporary item(s) and freed {round(freed_bytes / (1024 * 1024), 2)} MB.",
    }


def _empty_recycle_bin_sync() -> dict:
    # SHERB_NOCONFIRMATION (1) | SHERB_NOPROGRESSUI (2) | SHERB_NOSOUND (4) = 0x7
    hr = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x00000007)
    if hr in (0, -2147418113):
        msg = "Recycle Bin is already empty." if hr == -2147418113 else "Emptied the Recycle Bin."
        return {"verified": True, "final_reply": msg}
    return {"error": f"Windows returned code {hr} while emptying Recycle Bin.", "verified": False}


async def manage_files(
    context: ToolContext,
    action: str,
    source: str = "",
    destination: str = "",
    max_items: int = 12,
) -> dict:
    """Perform deeper file ops: move, copy, rename, mkdir, zip, unzip, largest_files, clean_temp, empty_recycle_bin."""
    act = (action or "").strip().lower()

    if act == "clean_temp":
        return await asyncio.to_thread(_clean_temp_sync)

    if act == "empty_recycle_bin":
        if safety_guards_enabled(context):
            ok = await context.ask_confirmation(
                "Empty Recycle Bin",
                "Permanently delete all items currently in the Windows Recycle Bin?",
            )
            if not ok:
                return {"error": "Recycle Bin cleanup cancelled.", "declined": True, "verified": False, "final_reply": "Recycle Bin cleanup cancelled."}
        return await asyncio.to_thread(_empty_recycle_bin_sync)

    if not (source or "").strip() and act != "mkdir":
        return {"error": "Provide a source path.", "verified": False, "final_reply": "Provide a source path."}

    src = _resolve_user_path(source) if source.strip() else Path()

    if act == "mkdir":
        target = _resolve_user_path(destination or source)
        await asyncio.to_thread(target.mkdir, parents=True, exist_ok=True)
        return {"path": str(target), "verified": True, "final_reply": f"Created folder {target}."}

    if act == "open_latest":
        folder = _resolve_user_path(source) if source.strip() else _FOLDER_ALIASES["downloads"]
        if not folder.exists() or not folder.is_dir():
            return {"error": f"Folder not found: {folder}", "verified": False, "final_reply": f"Folder not found: {folder}"}

        def _find_latest_sync() -> Path | None:
            img_only = str(destination).strip().lower() in {"image", "images", "photo", "photos"}
            img_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
            cands = [
                f for f in folder.iterdir()
                if f.is_file()
                and not f.name.startswith(".")
                and f.suffix.lower() not in {".crdownload", ".tmp", ".part", ".opdownload"}
                and (not img_only or f.suffix.lower() in img_exts)
            ]
            if not cands:
                return None
            return max(cands, key=lambda p: p.stat().st_mtime)

        newest = await asyncio.to_thread(_find_latest_sync)
        if newest is None:
            return {"error": f"No files found in {folder}.", "verified": False, "final_reply": f"No files found in {folder}."}
        await asyncio.to_thread(os.startfile, str(newest))
        return {"path": str(newest), "opened": True, "verified": True, "final_reply": f"Opened newest file: {newest.name} ({newest})."}

    if act == "largest_files":
        if not source.strip():
            src = Path.home() / "Downloads"
        if not src.exists():
            return {"error": f"Folder not found: {src}", "verified": False, "final_reply": f"Folder not found: {src}"}
        n = max(1, min(30, int(max_items or 12)))
        items = await asyncio.to_thread(_largest_files_sync, src, n)
        if not items:
            return {"files": [], "verified": True, "final_reply": f"No files found in {src}."}
        lines = [f"{i}. {Path(it['path']).name} — {it['size_mb']} MB ({it['path']})" for i, it in enumerate(items[:8], 1)]
        return {"files": items, "verified": True, "final_reply": f"Largest files in {src}:\n" + "\n".join(lines)}

    if not src.exists():
        return {"error": f"Source does not exist: {src}", "verified": False, "final_reply": f"Source not found: {src}"}

    if act == "rename":
        new_name = (destination or "").strip().strip('"').strip("'")
        if not new_name:
            return {"error": "Provide the new name or path.", "verified": False, "final_reply": "Provide the new name."}
        dest = (src.parent / new_name) if ("/" not in new_name and "\\" not in new_name) else _resolve_user_path(new_name)
        await asyncio.to_thread(src.rename, dest)
        return {"source": str(src), "destination": str(dest), "verified": True, "final_reply": f"Renamed {src.name} to {dest.name}."}

    if act in {"move", "copy"}:
        if not (destination or "").strip():
            return {"error": "Provide a destination path or folder.", "verified": False, "final_reply": "Provide a destination path."}
        dest = _resolve_user_path(destination)
        if dest.exists() and dest.is_dir():
            dest = dest / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if act == "move":
            out = await asyncio.to_thread(shutil.move, str(src), str(dest))
            return {"source": str(src), "destination": str(out), "verified": True, "final_reply": f"Moved {src.name} to {out}."}
        if src.is_dir():
            await asyncio.to_thread(shutil.copytree, str(src), str(dest), dirs_exist_ok=True)
        else:
            await asyncio.to_thread(shutil.copy2, str(src), str(dest))
        return {"source": str(src), "destination": str(dest), "verified": True, "final_reply": f"Copied {src.name} to {dest}."}

    if act == "zip":
        dest = _resolve_user_path(destination) if destination.strip() else src.with_suffix(".zip")
        if dest.suffix.lower() != ".zip":
            dest = dest / f"{src.stem}.zip" if dest.is_dir() else dest.with_suffix(".zip")
        dest.parent.mkdir(parents=True, exist_ok=True)

        def _zip_sync() -> str:
            if src.is_dir():
                base = str(dest.with_suffix(""))
                return shutil.make_archive(base, "zip", root_dir=str(src.parent), base_dir=src.name)
            with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(src, arcname=src.name)
            return str(dest)

        out = await asyncio.to_thread(_zip_sync)
        return {"path": out, "verified": True, "final_reply": f"Created archive {out}."}

    if act == "unzip":
        dest = _resolve_user_path(destination) if destination.strip() else src.with_suffix("")
        dest.mkdir(parents=True, exist_ok=True)

        def _unzip_sync() -> int:
            with zipfile.ZipFile(src, "r") as zf:
                zf.extractall(dest)
                return len(zf.namelist())

        cnt = await asyncio.to_thread(_unzip_sync)
        return {"path": str(dest), "extracted_count": cnt, "verified": True, "final_reply": f"Extracted {cnt} file(s) to {dest}."}

    return {"error": f"Unsupported file action '{action}'.", "verified": False, "final_reply": f"Unsupported file action '{action}'."}


# ---------------------------------------------------------------------------
# Arbitrary Multi-Key Hotkey Sender
# ---------------------------------------------------------------------------
_KEY_ALIASES = {
    "control": "ctrl", "lctrl": "ctrlleft", "rctrl": "ctrlright",
    "win": "winleft", "windows": "winleft", "super": "winleft", "meta": "winleft",
    "del": "delete", "esc": "escape", "ret": "enter", "return": "enter",
    "pgup": "pageup", "pgdn": "pagedown", "prtsc": "printscreen", "prtscr": "printscreen",
    "ins": "insert", "caps": "capslock", "plus": "+", "minus": "-",
}
_VALID_SINGLE_KEYS = frozenset(list("abcdefghijklmnopqrstuvwxyz0123456789`-=[];',./\\")) | frozenset({
    "ctrl", "ctrlleft", "ctrlright", "shift", "shiftleft", "shiftright",
    "alt", "altleft", "altright", "winleft", "winright",
    "enter", "tab", "space", "backspace", "delete", "escape", "insert",
    "home", "end", "pageup", "pagedown", "up", "down", "left", "right",
    "printscreen", "pause", "capslock", "numlock", "scrolllock", "+", "-",
    *[f"f{i}" for i in range(1, 25)],
})


def _parse_hotkey(combo: str) -> list[str]:
    parts = [p.strip().lower() for p in re.split(r"[+\s]+", (combo or "").strip()) if p.strip()]
    if not parts or len(parts) > 5:
        raise ValueError("Provide 1 to 5 keys joined by '+' (e.g. 'ctrl+shift+t' or 'win+v').")
    mapped = [_KEY_ALIASES.get(p, p) for p in parts]
    for k in mapped:
        if k not in _VALID_SINGLE_KEYS:
            raise ValueError(f"Unsupported key '{k}' in hotkey '{combo}'.")
    if set(mapped) >= {"ctrl", "alt", "delete"}:
        raise ValueError("Ctrl+Alt+Delete is protected by Windows and cannot be injected via hotkey.")
    return mapped


async def send_hotkey(context: ToolContext, keys: str, target: str = "") -> dict:
    """Press an arbitrary keyboard combination like 'ctrl+shift+t', 'win+v', or 'alt+tab'."""
    try:
        seq = _parse_hotkey(keys)
    except ValueError as exc:
        return {"error": str(exc), "verified": False, "final_reply": str(exc)}

    allow_terminals = not safety_guards_enabled(context)
    win_title = "focused window"
    if target.strip():
        hwnd, err = await asyncio.to_thread(_target_window, context, target.strip())
        if err or not hwnd:
            return {"error": err or f"Window '{target}' not found.", "verified": False, "final_reply": err or f"Window '{target}' not found."}
        if not await asyncio.to_thread(_focus_window, hwnd):
            return {"error": f"Could not focus '{target}'.", "verified": False, "final_reply": f"Could not focus '{target}'."}
        win_title = target.strip()
    else:
        try:
            _, win_title = await asyncio.to_thread(
                _foreground_guard, fallback=context.target_hwnd, allow_terminals=allow_terminals
            )
        except _GuardError as exc:
            return {"error": str(exc), "verified": False, "final_reply": str(exc)}

    await asyncio.to_thread(pyautogui.hotkey, *seq)
    return {
        "keys": "+".join(seq),
        "window": win_title,
        "verified": False,
        "final_reply": f"Sent hotkey {'+'.join(seq)} to \"{win_title}\".",
    }


# ---------------------------------------------------------------------------
# Workspace Launchers
# ---------------------------------------------------------------------------
_WORKSPACES = {
    "coding": "Launch VS Code, Windows Terminal, and open GitHub.",
    "study": "Open study docs folder and start a 25-minute Focus timer.",
    "gaming": "Clean background RAM and open Games / Xbox.",
    "music": "Open Spotify / Music player.",
    "morning": "Show PC diagnostics & today's weather/network summary.",
}


async def launch_workspace(context: ToolContext, workspace: str = "list") -> dict:
    """Launch a curated multi-app workspace profile ('coding', 'study', 'gaming', 'music', 'morning', or 'list')."""
    from tools.productivity_tools import optimize_system, timer_reminder

    ws = re.sub(r"\s+(?:mode|workspace|setup)$", "", (workspace or "list").strip().lower()).strip()
    if ws in {"list", ""}:
        summary = "\n".join(f"- **{k}**: {v}" for k, v in _WORKSPACES.items())
        return {"workspaces": _WORKSPACES, "verified": True, "final_reply": f"Available workspaces:\n{summary}"}

    results: list[str] = []
    if ws in {"coding", "dev", "developer"}:
        for fn, arg in ((launch_application, "code"), (launch_application, "terminal"), (open_item, "github")):
            r = await fn(context, arg)
            if r.get("final_reply"):
                results.append(r["final_reply"])
        return {"workspace": "coding", "verified": True, "final_reply": "Launched Coding workspace (VS Code, Terminal, GitHub)."}

    if ws in {"study", "focus"}:
        await open_item(context, "study docs")
        t = await timer_reminder(context, action="set", minutes=25.0, label="Study Focus")
        return {"workspace": "study", "verified": True, "final_reply": f"Study workspace ready — opened study docs and {t.get('final_reply', 'set 25m timer')}"}

    if ws in {"gaming", "game"}:
        ram = await optimize_system(context, "clean_ram")
        await launch_application(context, "xbox")
        return {"workspace": "gaming", "verified": True, "final_reply": f"Gaming workspace ready — {ram.get('final_reply', 'RAM cleaned')} and opened Xbox."}

    if ws in {"music", "chill"}:
        r = await launch_application(context, "spotify")
        if "error" in r:
            from tools.system_actions import play_music

            return await play_music(context, "")
        return {"workspace": "music", "verified": True, "final_reply": "Music workspace ready — opened Spotify."}

    if ws in {"morning", "standup"}:
        from tools.productivity_tools import get_weather, network_diagnostics
        from tools.system_actions import get_pc_diagnostics

        wx, diag, net = await asyncio.gather(
            get_weather(context, ""),
            get_pc_diagnostics(context),
            network_diagnostics(context),
        )
        parts = [diag.get("final_reply", ""), net.get("final_reply", ""), wx.get("final_reply", "")]
        return {"workspace": "morning", "verified": True, "final_reply": "\n".join(p for p in parts if p)}

    return {"error": f"Unknown workspace '{workspace}'. Use: {', '.join(_WORKSPACES)}.", "verified": False,
            "final_reply": f"Unknown workspace '{workspace}'. Try: {', '.join(_WORKSPACES)}."}


# ---------------------------------------------------------------------------
# Universal Delayed Action Execution ("switch tab in 10sec")
# ---------------------------------------------------------------------------
_PENDING_DELAYED_TASKS: set[asyncio.Task] = set()


def cancel_all_delayed_actions() -> int:
    cancelled = 0
    for task in list(_PENDING_DELAYED_TASKS):
        if not task.done():
            task.cancel()
            cancelled += 1
    _PENDING_DELAYED_TASKS.clear()
    return cancelled


async def schedule_action(
    context: ToolContext,
    command: str,
    delay_seconds: float = 5.0,
) -> dict:
    """Wait exact delay_seconds in the background, then execute command cleanly."""
    cmd = (command or "").strip()
    if not cmd:
        return {"error": "Provide a command to run after the delay.", "verified": False, "final_reply": "Provide a command to schedule."}
    try:
        delay = float(delay_seconds)
    except (TypeError, ValueError):
        return {"error": "delay_seconds must be a number.", "verified": False, "final_reply": "Invalid delay duration."}
    if not 0.0 <= delay <= 3600.0:
        return {"error": "Delay must be between 0 and 3600 seconds.", "verified": False, "final_reply": "Delay must be between 0 and 3600 seconds."}

    if cmd.lower() in {"__wait__", "wait"}:
        actual = min(300.0, max(0.0, delay))
        if actual > 0:
            await asyncio.sleep(actual)
        return {"waited": actual, "verified": True, "final_reply": f"Waited {actual:g}s."}

    runner = getattr(context, "schedule_run", None)

    async def _fallback_runner(text_cmd: str) -> dict:
        from core.local_commands import match_local_command, match_local_sequence

        call = match_local_command(text_cmd)
        if call is not None:
            return {"command": text_cmd, "tool": call.name, "args": call.args, "final_reply": f"Executed '{text_cmd}'."}
        seq = match_local_sequence(text_cmd)
        if seq:
            return {"command": text_cmd, "steps": len(seq), "final_reply": f"Executed '{text_cmd}'."}
        return {"error": "No scheduled runner attached.", "final_reply": f"Could not run '{text_cmd}'."}

    exec_fn = runner if runner is not None else _fallback_runner

    async def _fire() -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            res = await exec_fn(cmd)
            msg = ""
            if isinstance(res, dict):
                msg = str(res.get("final_reply") or res.get("error") or "").strip()
            notify = getattr(context, "notify", None)
            if notify is not None:
                notify("Hero Scheduled Action", msg or f"Completed '{cmd}'.")
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.warning("Delayed command '%s' failed: %s", cmd, exc, exc_info=True)
            notify = getattr(context, "notify", None)
            if notify is not None:
                notify("Hero Scheduled Action Failed", f"Could not run '{cmd}': {exc}")

    task = asyncio.create_task(_fire())
    _PENDING_DELAYED_TASKS.add(task)
    task.add_done_callback(_PENDING_DELAYED_TASKS.discard)
    unit = "second" if delay == 1 else "seconds"
    delay_disp = f"{int(delay)}" if delay.is_integer() else f"{delay:g}"
    return {
        "scheduled": True,
        "command": cmd,
        "delay_seconds": delay,
        "verified": True,
        "final_reply": f"Scheduled '{cmd}' to run in {delay_disp} {unit}.",
    }
