"""Advanced Voice Mouse / Hands-Free PC Mode for Hero.

Features:
- Recursive 3x3 numbered grid (1-9) overlay for pinpoint clicks anywhere on screen.
- Instant voice commands: "5", "click 3", "double click 7", "right click 2",
  "drag 1 to 9", "zoom out", "reset grid", "hide grid", "show grid".
- Smooth directional steering: "left/right/up/down [tiny/small/medium/big/far]".
- Corners & center jumps: "center", "top left", "top right", "bottom left", "bottom right".
- Continuous auto-scroll ("auto scroll [up/down]", "stop scrolling") and safe hold/release.
- Common editing & navigation shortcuts (copy, paste, cut, undo, redo, select all,
  enter, escape, backspace, tab, back, forward, next/prev/close/new tab, minimize, maximize).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import threading
import time

import pyautogui

from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

_LOCK = threading.Lock()
_ACTIVE = False
_GRID_VISIBLE = True
_DRAGGING = False
_AUTO_SCROLL_TASK: asyncio.Task | None = None
_AUTO_SCROLL_STOP = threading.Event()
_MAX_DEPTH = 5

_RECT: tuple[int, int, int, int] = (0, 0, 1920, 1080)
_HISTORY: list[tuple[int, int, int, int]] = []
_LAST_ACTION = ""
_OVERLAY_CB = None

_STEP_PX = {
    "tiny": 25,
    "little": 40,
    "small": 60,
    "bit": 50,
    "medium": 140,
    "normal": 140,
    "big": 300,
    "large": 300,
    "far": 500,
    "huge": 500,
}

_SHORTCUTS: dict[str, tuple[str, ...]] = {
    "copy": ("ctrl", "c"),
    "paste": ("ctrl", "v"),
    "cut": ("ctrl", "x"),
    "undo": ("ctrl", "z"),
    "redo": ("ctrl", "y"),
    "select all": ("ctrl", "a"),
    "enter": ("enter",),
    "press enter": ("enter",),
    "return": ("enter",),
    "escape": ("esc",),
    "esc": ("esc",),
    "backspace": ("backspace",),
    "delete": ("delete",),
    "tab": ("tab",),
    "space": ("space",),
    "back": ("alt", "left"),
    "go back": ("alt", "left"),
    "forward": ("alt", "right"),
    "go forward": ("alt", "right"),
    "refresh": ("f5",),
    "reload": ("ctrl", "r"),
    "next tab": ("ctrl", "tab"),
    "previous tab": ("ctrl", "shift", "tab"),
    "prev tab": ("ctrl", "shift", "tab"),
    "close tab": ("ctrl", "w"),
    "new tab": ("ctrl", "t"),
    "reopen tab": ("ctrl", "shift", "t"),
    "minimize": ("win", "down"),
    "maximize": ("win", "up"),
    "switch app": ("alt", "tab"),
    "page down": ("pagedown",),
    "page up": ("pageup",),
    "home": ("home",),
    "end": ("end",),
    # File Explorer (fullscreen-friendly)
    "open explorer": ("win", "e"),
    "file explorer": ("win", "e"),
    "fullscreen": ("f11",),
    "full screen": ("f11",),
    "new folder": ("ctrl", "shift", "n"),
    "rename": ("f2",),
    "properties": ("alt", "enter"),
    "search": ("ctrl", "f"),
    "search files": ("ctrl", "f"),
    "address bar": ("alt", "d"),
    "path bar": ("alt", "d"),
    "go up": ("alt", "up"),
    "up folder": ("alt", "up"),
    "parent folder": ("alt", "up"),
    "new window": ("ctrl", "n"),
    "preview pane": ("alt", "p"),
    "toggle preview": ("alt", "p"),
    "details pane": ("alt", "shift", "p"),
    "toggle details": ("alt", "shift", "p"),
    "details view": ("ctrl", "shift", "6"),
    "list view": ("ctrl", "shift", "5"),
    "tiles view": ("ctrl", "shift", "7"),
    "content view": ("ctrl", "shift", "8"),
    "extra large icons": ("ctrl", "shift", "1"),
    "large icons": ("ctrl", "shift", "2"),
    "medium icons": ("ctrl", "shift", "3"),
    "small icons": ("ctrl", "shift", "4"),
    # Context menu, Properties & dialog controls
    "context menu": ("shift", "f10"),
    "options": ("shift", "f10"),
    "show options": ("shift", "f10"),
    "more options": ("shift", "f10"),
    "show more options": ("shift", "f10"),
    "copy as path": ("ctrl", "shift", "c"),
    "copy path": ("ctrl", "shift", "c"),
    "open item": ("enter",),
    "open file": ("enter",),
    "permanent delete": ("shift", "delete"),
    "delete permanently": ("shift", "delete"),
    "next option": ("down",),
    "previous option": ("up",),
    "prev option": ("up",),
    "choose": ("enter",),
    "select option": ("enter",),
    "close dialog": ("esc",),
    "cancel": ("esc",),
    "apply": ("alt", "a"),
    "ok": ("enter",),
    "open settings": ("win", "i"),
    "focus search": ("ctrl", "e"),
    "command palette": ("ctrl", "shift", "p"),
    # Remaining official Windows 11 File Explorer shortcuts
    "location bar": ("ctrl", "l"),
    "focus path": ("ctrl", "l"),
    "address dropdown": ("f4",),
    "history dropdown": ("f4",),
    "search bar": ("f3",),
    "cycle panes": ("f6",),
    "switch pane": ("f6",),
    "previous pane": ("shift", "f6"),
    "menu bar": ("f10",),
    "expand folder": ("ctrl", "shift", "e"),
    "expand folders": ("ctrl", "shift", "e"),
    "auto fit columns": ("ctrl", "add"),
    "fit columns": ("ctrl", "add"),
    "explorer home": ("alt", "home"),
    "close explorer tab": ("ctrl", "f4"),
    "close explorer": ("alt", "f4"),
    "zoom in icons": ("ctrl", "="),
    "zoom out icons": ("ctrl", "-"),
    "save": ("ctrl", "s"),
    # Multi-finger Windows Precision Touchpad gestures
    "two finger tap": ("right_click",),
    "pinch in": ("ctrl", "-"),
    "pinch out": ("ctrl", "="),
    "three finger tap": ("win", "s"),
    "three finger swipe up": ("win", "tab"),
    "three finger swipe down": ("win", "d"),
    "three finger swipe left": ("alt", "shift", "tab"),
    "three finger swipe right": ("alt", "tab"),
    "four finger tap": ("win", "a"),
    "four finger swipe left": ("win", "ctrl", "left"),
    "four finger swipe right": ("win", "ctrl", "right"),
    # Official Google Chrome shortcuts
    "incognito": ("ctrl", "shift", "n"),
    "new incognito window": ("ctrl", "shift", "n"),
    "reopen closed tab": ("ctrl", "shift", "t"),
    "close browser window": ("ctrl", "shift", "w"),
    "quit chrome": ("ctrl", "shift", "q"),
    "first tab": ("ctrl", "1"),
    "second tab": ("ctrl", "2"),
    "third tab": ("ctrl", "3"),
    "fourth tab": ("ctrl", "4"),
    "fifth tab": ("ctrl", "5"),
    "sixth tab": ("ctrl", "6"),
    "seventh tab": ("ctrl", "7"),
    "eighth tab": ("ctrl", "8"),
    "last tab": ("ctrl", "9"),
    "chrome history": ("ctrl", "h"),
    "browsing history": ("ctrl", "h"),
    "chrome downloads": ("ctrl", "j"),
    "downloads page": ("ctrl", "j"),
    "bookmark manager": ("ctrl", "shift", "o"),
    "bookmarks manager": ("ctrl", "shift", "o"),
    "bookmarks bar": ("ctrl", "shift", "b"),
    "toggle bookmarks bar": ("ctrl", "shift", "b"),
    "bookmark this page": ("ctrl", "d"),
    "bookmark tab": ("ctrl", "d"),
    "bookmark all tabs": ("ctrl", "shift", "d"),
    "chrome task manager": ("shift", "esc"),
    "clear browsing data": ("ctrl", "shift", "delete"),
    "chrome menu": ("alt", "f"),
    "focus browser toolbar": ("shift", "alt", "t"),
    "hard refresh": ("ctrl", "shift", "r"),
    "hard reload": ("ctrl", "shift", "r"),
    "view source": ("ctrl", "u"),
    "page source": ("ctrl", "u"),
    "print page": ("ctrl", "p"),
    "save page": ("ctrl", "s"),
    "reset zoom": ("ctrl", "0"),
    "default zoom": ("ctrl", "0"),
    "find next": ("ctrl", "g"),
    "find previous": ("ctrl", "shift", "g"),
    "next match": ("f3",),
    "previous match": ("shift", "f3"),
    "caret browsing": ("f7",),
    "dev tools": ("ctrl", "shift", "i"),
    "developer tools": ("ctrl", "shift", "i"),
    "devtools": ("ctrl", "shift", "i"),
    "dev console": ("ctrl", "shift", "j"),
    "javascript console": ("ctrl", "shift", "j"),
    "chrome help": ("f1",),
}

_EXPLORER_FOLDERS: dict[str, str] = {
    "downloads": r"%USERPROFILE%\Downloads",
    "desktop": r"%USERPROFILE%\Desktop",
    "documents": r"%USERPROFILE%\Documents",
    "pictures": r"%USERPROFILE%\Pictures",
    "photos": r"%USERPROFILE%\Pictures",
    "music": r"%USERPROFILE%\Music",
    "videos": r"%USERPROFILE%\Videos",
    "home": r"%USERPROFILE%",
    "my files": str(Path.home()),
    "my docs": str(Path.home() / "Documents"),
    "my codes": str(Path.home() / "Documents" / "Codes"),
    "my photos": str(Path.home() / "Pictures"),
}


def _screen_rect() -> tuple[int, int, int, int]:
    try:
        w, h = pyautogui.size()
        return (0, 0, max(320, int(w)), max(240, int(h)))
    except Exception:
        return (0, 0, 1920, 1080)


def cell_subrect(rect: tuple[int, int, int, int], cell: int) -> tuple[int, int, int, int]:
    """Return the child rectangle for cell 1..9 in reading order."""
    c = max(1, min(9, int(cell))) - 1
    row, col = divmod(c, 3)
    x, y, w, h = rect
    cw = w / 3.0
    ch = h / 3.0
    nx = int(round(x + col * cw))
    ny = int(round(y + row * ch))
    nw = max(12, int(round(cw)))
    nh = max(12, int(round(ch)))
    return (nx, ny, nw, nh)


def cell_center(rect: tuple[int, int, int, int], cell: int) -> tuple[int, int]:
    nx, ny, nw, nh = cell_subrect(rect, cell)
    return (nx + nw // 2, ny + nh // 2)


def is_handsfree_mode_active() -> bool:
    with _LOCK:
        return _ACTIVE


def _emit(action: str, payload: dict) -> None:
    cb = _OVERLAY_CB
    if callable(cb):
        try:
            cb(action, payload)
        except Exception:
            pass


def _sync_ui(note: str = "") -> None:
    with _LOCK:
        active = _ACTIVE
        grid_on = _GRID_VISIBLE
        rect = _RECT
        depth = len(_HISTORY)
        dragging = _DRAGGING
        last = note or _LAST_ACTION or "Ready — say 1–9, click, drag, scroll, or 'exit hands free mode'"
    if not active:
        _emit("handsfree_done", {})
        return
    if grid_on:
        _emit("handsfree_grid", {"visible": True, "rect": list(rect), "depth": depth})
    else:
        _emit("handsfree_grid", {"visible": False})
    try:
        cx, cy = pyautogui.position()
    except Exception:
        cx, cy = 0, 0
    notch = f"HF · Z{depth}" if depth > 0 else "HANDSFREE"
    if dragging:
        notch += " · HOLD"
    lines = [
        "**Hands-Free / Voice Mouse (Live)**",
        f"- Grid: **{'ON' if grid_on else 'OFF'}** (zoom **{depth}/{_MAX_DEPTH}**)",
        f"- Cursor: **({cx}, {cy})**" + (" · **HOLDING**" if dragging else ""),
        f"- Last: {last}",
    ]
    _emit("handsfree_live", {"notch": notch, "text": "\n".join(lines)})


def stop_handsfree_mode_sync() -> bool:
    global _ACTIVE, _DRAGGING, _GRID_VISIBLE, _AUTO_SCROLL_TASK
    _AUTO_SCROLL_STOP.set()
    task = _AUTO_SCROLL_TASK
    _AUTO_SCROLL_TASK = None
    if task is not None and not task.done():
        try:
            task.cancel()
        except Exception:
            pass
    with _LOCK:
        was = _ACTIVE
        _ACTIVE = False
        _GRID_VISIBLE = False
        _HISTORY.clear()
        was_drag = _DRAGGING
        _DRAGGING = False
    if was_drag:
        try:
            pyautogui.mouseUp()
        except Exception:
            pass
    _emit("handsfree_done", {})
    return was


_NORMAL_MODE_SHORTCUTS = frozenset({
    "open explorer", "file explorer", "new folder", "rename", "properties",
    "search files", "address bar", "path bar", "go up", "up folder", "parent folder",
    "preview pane", "toggle preview", "details pane", "toggle details",
    "details view", "list view", "tiles view", "content view",
    "extra large icons", "large icons", "medium icons", "small icons",
    "context menu", "show options", "more options", "show more options",
    "copy as path", "copy path", "permanent delete", "delete permanently",
    "focus search", "command palette",
    "location bar", "focus path", "address dropdown", "history dropdown",
    "search bar", "cycle panes", "switch pane", "previous pane", "menu bar",
    "expand folder", "expand folders", "auto fit columns", "fit columns",
    "explorer home", "close explorer tab", "close explorer",
    "zoom in icons", "zoom out icons",
    # Multi-finger gestures available in normal mode too
    "two finger tap", "pinch in", "pinch out",
    "three finger tap", "three finger swipe up", "three finger swipe down",
    "three finger swipe left", "three finger swipe right",
    "four finger tap", "four finger swipe left", "four finger swipe right",
})

_CHROME_NORMAL_SHORTCUTS = frozenset({
    "incognito", "new incognito window", "reopen closed tab", "close browser window",
    "quit chrome", "first tab", "second tab", "third tab", "fourth tab", "fifth tab",
    "sixth tab", "seventh tab", "eighth tab", "last tab",
    "chrome history", "browsing history", "chrome downloads", "downloads page",
    "bookmark manager", "bookmarks manager", "bookmarks bar", "toggle bookmarks bar",
    "bookmark this page", "bookmark tab", "bookmark all tabs",
    "chrome task manager", "clear browsing data", "chrome menu", "focus browser toolbar",
    "hard refresh", "hard reload", "view source", "page source", "print page", "save page",
    "default zoom", "find next", "find previous", "next match", "previous match",
    "caret browsing", "dev tools", "developer tools", "devtools",
    "dev console", "javascript console", "chrome help",
})

_NORMAL_MODE_JUMPS = frozenset({
    "sidebar", "nav pane", "navigation pane", "toolbar", "command bar",
    "files area", "file list", "new button", "new menu", "cut button", "copy button",
    "paste button", "rename button", "share button", "delete button",
    "sort button", "sort menu", "view button", "view menu", "more button", "more menu",
    "filter button", "filter menu", "preview button", "details button",
    "this pc", "gallery", "drive b", "drive c", "drive e",
    "scratch", "music",
})


def match_normal_explorer_command(text: str) -> dict | None:
    """Match unambiguous File Explorer / Properties / toolbar commands in normal mode."""
    raw = re.sub(r"\s+", " ", (text or "").strip().casefold().rstrip(".!? "))
    if not raw:
        return None
    if raw in _NORMAL_MODE_SHORTCUTS or raw in _CHROME_NORMAL_SHORTCUTS:
        return {"action": "shortcut", "target": raw}
    if raw in _NORMAL_MODE_JUMPS:
        res = match_handsfree_command(raw)
        if res is not None:
            return res
    m_folder = re.fullmatch(
        r"(?:go\s+to|navigate\s+to)\s+(?:my\s+)?(downloads|desktop|documents|pictures|photos|music|videos|home|files|docs|codes)(?:\s+folder)?",
        raw,
    )
    if m_folder:
        return match_handsfree_command(raw)
    return None


def match_handsfree_command(text: str) -> dict | None:
    """Fast local parser for short voice-mouse commands while Hands-Free Mode is active."""
    raw = re.sub(r"\s+", " ", (text or "").strip().casefold().rstrip(".!? "))
    if not raw:
        return None

    # Exit commands
    if raw in {
        "exit hands free mode", "exit handsfree mode", "stop hands free mode", "stop handsfree mode",
        "turn off hands free mode", "turn off voice mouse", "exit voice mouse", "stop voice mouse",
        "exit the mode", "exit mode", "normal mode", "disable hands free mode",
    }:
        return {"action": "stop"}

    # Grid visibility / reset / zoom out
    if raw in {"show grid", "grid on", "open grid", "enable grid"}:
        return {"action": "show_grid"}
    if raw in {"hide grid", "grid off", "close grid", "disable grid"}:
        return {"action": "hide_grid"}
    if raw in {"reset grid", "full grid", "full screen grid", "reset zoom"}:
        return {"action": "reset_grid"}
    if raw in {"zoom out", "back grid", "grid back", "previous grid", "one level back"}:
        return {"action": "zoom_out"}

    # Stop auto-scroll
    if raw in {"stop scrolling", "stop scroll", "stop auto scroll"}:
        return {"action": "stop_scroll"}

    # Auto-scroll
    m_auto = re.fullmatch(r"auto\s*scroll(?:\s+(up|down))?", raw)
    if m_auto:
        return {"action": "auto_scroll", "direction": m_auto[1] or "down"}

    # Drag between cells: "drag 3 to 7"
    m_drag = re.fullmatch(r"drag(?:\s+from)?\s+(?:cell\s+)?([1-9])\s+(?:to|into)\s+(?:cell\s+)?([1-9])", raw)
    if m_drag:
        return {"action": "drag_cells", "cell": int(m_drag[1]), "target_cell": int(m_drag[2])}

    # Directional drag: "drag right", "drag small left", "drag down big"
    m_drag_dir = re.fullmatch(
        r"drag\s+(?:(tiny|little|small|bit|medium|normal|big|large|far|huge)\s+)?(left|right|up|down)(?:\s+(tiny|little|small|bit|medium|normal|big|large|far|huge))?",
        raw,
    )
    if m_drag_dir:
        size = m_drag_dir[1] or m_drag_dir[3] or "medium"
        return {"action": "drag_dir", "direction": m_drag_dir[2], "step": size}

    # Draw shapes: "draw circle", "draw a big star", "draw arrow right", "draw smiley"
    m_draw = re.fullmatch(
        r"draw(?:\s+a|\s+an)?\s+(?:(tiny|little|small|bit|medium|normal|big|large|far|huge)\s+)?(circle|square|box|rectangle|triangle|star|heart|line|arrow|spiral|zigzag|zig\s*zag|smiley|face)(?:\s+(left|right|up|down))?(?:\s+(tiny|little|small|bit|medium|normal|big|large|far|huge))?",
        raw,
    )
    if m_draw:
        shape = re.sub(r"\s+", "", m_draw[2])
        shape = {"box": "square", "face": "smiley"}.get(shape, shape)
        size = m_draw[1] or m_draw[4] or "medium"
        d = m_draw[3] or "right"
        return {"action": "draw", "target": shape, "step": size, "direction": d}

    # Multi-cell taps: "click 1, 5, 9", "tap 2 and 6", "click 3 then 7"
    m_multi = re.fullmatch(
        r"(?:click|tap|touch)\s+([1-9](?:\s*(?:,|and|then|\s+)\s*[1-9])+)",
        raw,
    )
    if m_multi:
        nums = [int(x) for x in re.findall(r"[1-9]", m_multi[1])][:8]
        if len(nums) >= 2:
            return {"action": "multi_click_cells", "target": ",".join(str(n) for n in nums)}

    # Two-finger scroll shortcut
    m_2f_scroll = re.fullmatch(r"(?:two|2)\s+finger\s+scroll\s+(up|down|left|right)", raw)
    if m_2f_scroll:
        return {"action": "scroll", "direction": m_2f_scroll[1], "step": "medium"}

    # Click specific cell: "click 5", "double click 3", "right click 8", "middle click 2", "hover 4"
    m_click_cell = re.fullmatch(
        r"(double\s+click|triple\s+click|right\s+click|middle\s+click|left\s+click|click|tap|hover|point\s+to)\s+(?:cell\s+|number\s+|box\s+)?([1-9])",
        raw,
    )
    if m_click_cell:
        kind = re.sub(r"\s+", " ", m_click_cell[1])
        act = {
            "click": "click_cell",
            "tap": "click_cell",
            "left click": "click_cell",
            "double click": "double_click_cell",
            "triple click": "triple_click_cell",
            "right click": "right_click_cell",
            "middle click": "middle_click_cell",
            "hover": "hover_cell",
            "point to": "hover_cell",
        }[kind]
        return {"action": act, "cell": int(m_click_cell[2])}

    # Bare digit 1..9 or "zoom 5" / "cell 5" / "number 5"
    m_cell = re.fullmatch(r"(?:zoom(?:\s+in|\s+to)?\s+|cell\s+|number\s+|box\s+)?([1-9])", raw)
    if m_cell:
        return {"action": "zoom_cell", "cell": int(m_cell[1])}

    # Bare clicks
    bare_clicks = {
        "click": "click",
        "tap": "click",
        "left click": "click",
        "double click": "double_click",
        "triple click": "triple_click",
        "right click": "right_click",
        "middle click": "middle_click",
        "hold": "mouse_down",
        "mouse down": "mouse_down",
        "grab": "mouse_down",
        "release": "mouse_up",
        "drop": "mouse_up",
        "mouse up": "mouse_up",
    }
    if raw in bare_clicks:
        return {"action": bare_clicks[raw]}

    # Screen jumps (including fullscreen File Explorer zones)
    jumps = {
        "center": "center",
        "middle": "center",
        "center mouse": "center",
        "top left": "top_left",
        "top right": "top_right",
        "bottom left": "bottom_left",
        "bottom right": "bottom_right",
        "sidebar": "sidebar",
        "nav pane": "sidebar",
        "navigation pane": "sidebar",
        "toolbar": "toolbar",
        "command bar": "toolbar",
        "files area": "files_area",
        "file list": "files_area",
        # Windows 11 Explorer toolbar button touches (calibrated to user's screenshot)
        "new button": "explorer_new",
        "new menu": "explorer_new",
        "cut button": "explorer_cut",
        "copy button": "explorer_copy",
        "paste button": "explorer_paste",
        "rename button": "explorer_rename",
        "share button": "explorer_share",
        "delete button": "explorer_delete",
        "sort button": "explorer_sort",
        "sort menu": "explorer_sort",
        "sort": "explorer_sort",
        "view button": "explorer_view",
        "view menu": "explorer_view",
        "more button": "explorer_more",
        "more menu": "explorer_more",
        "filter button": "explorer_filter",
        "filter menu": "explorer_filter",
        "filter": "explorer_filter",
        "preview button": "explorer_preview",
        "details button": "explorer_preview",
        # Sidebar pinned locations (calibrated to user's screenshot)
        "this pc": "explorer_this_pc",
        "gallery": "explorer_gallery",
        "drive b": "explorer_drive_b",
        "drive c": "explorer_drive_c",
        "drive e": "explorer_drive_e",
        "scratch": "explorer_scratch",
        "music": "explorer_music",
    }
    if raw in jumps:
        return {"action": "jump", "target": jumps[raw]}

    # Direct File Explorer folder jumps: "go to downloads", "open documents folder"
    m_folder = re.fullmatch(
        r"(?:go\s+to|open|show|navigate\s+to)\s+(?:my\s+)?(downloads|desktop|documents|pictures|photos|music|videos|home|files|docs|codes)(?:\s+folder)?",
        raw,
    )
    if m_folder:
        key = m_folder[1]
        if key in {"files", "docs", "codes"}:
            key = f"my {key}"
        elif key == "photos" and "my " in raw:
            key = "my photos"
        if key in _EXPLORER_FOLDERS:
            return {"action": "goto_folder", "target": key}

    # Smooth directional steering: "left", "tiny left", "move right big"
    m_move = re.fullmatch(
        r"(?:move\s+)?(?:(tiny|little|small|bit|medium|normal|big|large|far|huge)\s+)?(left|right|up|down)(?:\s+(tiny|little|small|bit|medium|normal|big|large|far|huge))?",
        raw,
    )
    if m_move:
        size = m_move[1] or m_move[3] or "medium"
        return {"action": "move", "direction": m_move[2], "step": size}

    # Scrolling
    m_scroll = re.fullmatch(r"scroll\s+(?:(way|far|big|little|tiny|small)\s+)?(up|down|left|right)", raw)
    if m_scroll:
        return {"action": "scroll", "direction": m_scroll[2], "step": m_scroll[1] or "medium"}
    if raw in {"go to top", "scroll top", "top of page"}:
        return {"action": "shortcut", "target": "home"}
    if raw in {"go to bottom", "scroll bottom", "bottom of page"}:
        return {"action": "shortcut", "target": "end"}

    # Common shortcuts
    if raw in _SHORTCUTS:
        return {"action": "shortcut", "target": raw}

    return None


async def _auto_scroll_loop(direction: str) -> None:
    amount = 180 if direction == "up" else -180
    try:
        while not _AUTO_SCROLL_STOP.is_set() and is_handsfree_mode_active():
            await asyncio.to_thread(pyautogui.scroll, amount)
            await asyncio.sleep(0.28)
    except asyncio.CancelledError:
        pass


def _do_click(kind: str, x: int | None = None, y: int | None = None, *, restore: bool = False) -> None:
    def _fire() -> None:
        if kind == "double":
            pyautogui.doubleClick()
        elif kind == "triple":
            pyautogui.tripleClick()
        elif kind == "right":
            pyautogui.rightClick()
        elif kind == "middle":
            pyautogui.middleClick()
        else:
            pyautogui.click()

    if x is not None and y is not None:
        from tools.smart_pointer import borrow_pointer

        borrow_pointer(x, y, _fire, rest_ms=20, restore=restore, wait_free=True)
    else:
        from tools.smart_pointer import wait_pointer_free

        if not wait_pointer_free(timeout_sec=5.0):
            raise RuntimeError("Paused · You are holding a mouse button.")
        _fire()


_DRAW_RADIUS = {
    "tiny": 35,
    "little": 45,
    "small": 55,
    "bit": 50,
    "medium": 90,
    "normal": 90,
    "big": 140,
    "large": 140,
    "far": 180,
    "huge": 180,
}


def _trace_points(points: list[tuple[float, float]]) -> None:
    if not points:
        return
    sx, sy = points[0]
    pyautogui.moveTo(int(round(sx)), int(round(sy)), duration=0.05)
    pyautogui.mouseDown(button="left")
    try:
        for px, py in points[1:]:
            pyautogui.moveTo(int(round(px)), int(round(py)), duration=0.015)
    finally:
        pyautogui.mouseUp(button="left")


def _draw_shape_sync(shape: str, step: str, direction: str) -> None:
    cx, cy = pyautogui.position()
    r = float(_DRAW_RADIUS.get(step, 90))
    pts: list[tuple[float, float]] = []

    if shape == "circle":
        for i in range(41):
            a = (2.0 * math.pi * i) / 40.0
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
        _trace_points(pts)
    elif shape == "square":
        pts = [(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r), (cx - r, cy - r)]
        _trace_points(pts)
    elif shape == "rectangle":
        rw, rh = r * 1.4, r * 0.85
        pts = [(cx - rw, cy - rh), (cx + rw, cy - rh), (cx + rw, cy + rh), (cx - rw, cy + rh), (cx - rw, cy - rh)]
        _trace_points(pts)
    elif shape == "triangle":
        pts = [(cx, cy - r), (cx + r, cy + r * 0.8), (cx - r, cy + r * 0.8), (cx, cy - r)]
        _trace_points(pts)
    elif shape == "star":
        for i in range(11):
            a = -math.pi / 2.0 + (math.pi * i) / 5.0
            rad = r if i % 2 == 0 else r * 0.42
            pts.append((cx + rad * math.cos(a), cy + rad * math.sin(a)))
        _trace_points(pts)
    elif shape == "heart":
        scale = r / 16.0
        for i in range(49):
            t = (2.0 * math.pi * i) / 48.0
            hx = 16.0 * (math.sin(t) ** 3)
            hy = -(13.0 * math.cos(t) - 5.0 * math.cos(2.0 * t) - 2.0 * math.cos(3.0 * t) - math.cos(4.0 * t))
            pts.append((cx + hx * scale, cy + hy * scale))
        _trace_points(pts)
    elif shape == "spiral":
        for i in range(73):
            t = i / 12.0
            rad = (r * i) / 72.0
            pts.append((cx + rad * math.cos(t), cy + rad * math.sin(t)))
        _trace_points(pts)
    elif shape == "zigzag":
        steps = 6
        x0 = cx - r
        dx = (2.0 * r) / steps
        for i in range(steps + 1):
            pts.append((x0 + i * dx, cy - r * 0.4 if i % 2 == 0 else cy + r * 0.4))
        _trace_points(pts)
    elif shape in {"line", "arrow"}:
        dx, dy = {"left": (-r * 1.5, 0.0), "right": (r * 1.5, 0.0), "up": (0.0, -r * 1.5), "down": (0.0, r * 1.5)}.get(
            direction, (r * 1.5, 0.0)
        )
        ex, ey = cx + dx, cy + dy
        _trace_points([(cx, cy), (ex, ey)])
        if shape == "arrow":
            ang = math.atan2(dy, dx)
            ah = max(14.0, r * 0.28)
            _trace_points([
                (ex - ah * math.cos(ang - 0.55), ey - ah * math.sin(ang - 0.55)),
                (ex, ey),
                (ex - ah * math.cos(ang + 0.55), ey - ah * math.sin(ang + 0.55)),
            ])
    elif shape == "smiley":
        # Outer face
        _trace_points([(cx + r * math.cos(2.0 * math.pi * i / 36.0), cy + r * math.sin(2.0 * math.pi * i / 36.0)) for i in range(37)])
        # Eyes
        er = max(6.0, r * 0.14)
        for ex in (cx - r * 0.35, cx + r * 0.35):
            ey = cy - r * 0.25
            _trace_points([(ex + er * math.cos(2.0 * math.pi * i / 12.0), ey + er * math.sin(2.0 * math.pi * i / 12.0)) for i in range(13)])
        # Smile arc
        _trace_points([
            (cx + r * 0.5 * math.cos(0.2 * math.pi + 0.6 * math.pi * i / 18.0), cy + r * 0.12 + r * 0.45 * math.sin(0.2 * math.pi + 0.6 * math.pi * i / 18.0))
            for i in range(19)
        ])


def _focus_explorer_sync(preferred_hwnd: int | None = None) -> int | None:
    """Bring the visible Windows 11 File Explorer window to the foreground."""
    try:
        import win32gui
        from tools.system_actions import _focus_window

        if preferred_hwnd and win32gui.IsWindow(preferred_hwnd):
            cls = win32gui.GetClassName(preferred_hwnd)
            if cls in {"CabinetWClass", "ExploreWClass"}:
                _focus_window(int(preferred_hwnd))
                time.sleep(0.08)
                return int(preferred_hwnd)

        found: list[int] = []

        def _cb(h, _):
            if not win32gui.IsWindowVisible(h) or win32gui.IsIconic(h):
                return True
            if win32gui.GetClassName(h) in {"CabinetWClass", "ExploreWClass"}:
                found.append(int(h))
            return True

        win32gui.EnumWindows(_cb, None)
        if found:
            _focus_window(found[0])
            time.sleep(0.08)
            return found[0]
    except Exception:
        pass
    return None


def _focus_browser_sync(preferred_hwnd: int | None = None) -> int | None:
    """Bring the visible Chrome/browser window to the foreground."""
    try:
        import psutil
        import win32gui
        import win32process
        from tools.system_actions import _focus_window

        browsers = {"chrome.exe", "msedge.exe", "brave.exe", "comet.exe", "firefox.exe", "opera.exe"}
        if preferred_hwnd and win32gui.IsWindow(preferred_hwnd):
            try:
                _, pid = win32process.GetWindowThreadProcessId(preferred_hwnd)
                if psutil.Process(pid).name().lower() in browsers:
                    _focus_window(int(preferred_hwnd))
                    time.sleep(0.08)
                    return int(preferred_hwnd)
            except Exception:
                pass

        found: list[int] = []

        def _cb(h, _):
            if not win32gui.IsWindowVisible(h) or win32gui.IsIconic(h):
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(h)
                if psutil.Process(pid).name().lower() in browsers:
                    found.append(int(h))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        if found:
            _focus_window(found[0])
            time.sleep(0.08)
            return found[0]
    except Exception:
        pass
    return None


def _run_shortcut(name: str) -> None:
    keys = _SHORTCUTS.get(name)
    if not keys:
        return
    if keys == ("right_click",):
        pyautogui.rightClick()
        return
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)


async def handsfree_mode(
    context: ToolContext,
    action: str = "start",
    cell: int | None = None,
    target_cell: int | None = None,
    direction: str = "",
    step: str = "medium",
    target: str = "",
) -> dict:
    """Control Advanced Voice Mouse / Hands-Free PC Mode."""
    global _ACTIVE, _GRID_VISIBLE, _RECT, _DRAGGING, _AUTO_SCROLL_TASK, _LAST_ACTION, _OVERLAY_CB

    cb = getattr(context, "overlay_control", None)
    if callable(cb):
        _OVERLAY_CB = cb

    act = (action or "start").strip().lower()

    if act in {"stop", "exit", "off", "disable"}:
        was = stop_handsfree_mode_sync()
        if _AUTO_SCROLL_TASK is not None and not _AUTO_SCROLL_TASK.done():
            _AUTO_SCROLL_TASK.cancel()
        return {
            "action": "stop",
            "active": False,
            "verified": True,
            "final_reply": "Hands-Free / Voice Mouse mode OFF." if was else "Hands-Free mode is already off.",
        }

    if act == "status":
        on = is_handsfree_mode_active()
        with _LOCK:
            d = len(_HISTORY)
            g = _GRID_VISIBLE
        return {
            "action": "status",
            "active": on,
            "verified": True,
            "final_reply": (
                f"Hands-Free mode is {'ON' if on else 'OFF'} "
                f"(grid={'ON' if g else 'OFF'}, zoom={d})."
            ),
        }

    if act == "start":
        scr = await asyncio.to_thread(_screen_rect)
        with _LOCK:
            _ACTIVE = True
            _GRID_VISIBLE = True
            _RECT = scr
            _HISTORY.clear()
            _LAST_ACTION = "Ready — say 1–9 to zoom, 'click 5', 'drag 1 to 9', 'scroll down', or 'exit mode'"
        _sync_ui(_LAST_ACTION)
        return {
            "action": "start",
            "active": True,
            "verified": True,
            "final_reply": (
                "Hands-Free / Voice Mouse mode ON — 3×3 grid is live. "
                "Say **1–9** to zoom in, **click 5**, **right click 3**, **drag 1 to 9**, "
                "**tiny left**, **auto scroll**, or **exit hands free mode**."
            ),
        }

    # Grid/click/steering commands auto-activate Hands-Free Mode; standalone Explorer
    # shortcuts/toolbar/folder jumps run cleanly in normal mode without popping the grid.
    was_active = is_handsfree_mode_active()
    if not was_active and act not in {"shortcut", "goto_folder", "jump"}:
        scr = await asyncio.to_thread(_screen_rect)
        with _LOCK:
            _ACTIVE = True
            _GRID_VISIBLE = True
            _RECT = scr
            _HISTORY.clear()
            was_active = True

    note = ""
    if act == "show_grid":
        with _LOCK:
            _GRID_VISIBLE = True
        note = "Grid shown"
    elif act == "hide_grid":
        with _LOCK:
            _GRID_VISIBLE = False
        note = "Grid hidden"
    elif act == "reset_grid":
        scr = await asyncio.to_thread(_screen_rect)
        with _LOCK:
            _RECT = scr
            _HISTORY.clear()
            _GRID_VISIBLE = True
        note = "Grid reset to full screen"
    elif act == "zoom_out":
        with _LOCK:
            if _HISTORY:
                _RECT = _HISTORY.pop()
                note = f"Zoomed out (level {len(_HISTORY)})"
            else:
                note = "Already at full screen"
    elif act == "zoom_cell" and cell is not None:
        with _LOCK:
            if len(_HISTORY) < _MAX_DEPTH:
                _HISTORY.append(_RECT)
                _RECT = cell_subrect(_RECT, int(cell))
            cx, cy = _RECT[0] + _RECT[2] // 2, _RECT[1] + _RECT[3] // 2
            depth = len(_HISTORY)
            _GRID_VISIBLE = True
        await asyncio.to_thread(pyautogui.moveTo, cx, cy, duration=0.06)
        note = f"Zoomed into cell {cell} (level {depth})"
    elif act == "multi_click_cells" and target:
        nums = [int(x) for x in re.findall(r"[1-9]", str(target))][:8]
        if not nums:
            return {"error": "No valid cells (1-9) provided for multi-click."}
        def _multi() -> None:
            from tools.smart_pointer import borrow_pointer

            for i, n in enumerate(nums):
                with _LOCK:
                    cx, cy = cell_center(_RECT, n)
                borrow_pointer(cx, cy, pyautogui.click, rest_ms=20, restore=(i == len(nums) - 1), wait_free=True)
                if i < len(nums) - 1:
                    time.sleep(0.12)
        await asyncio.to_thread(_multi)
        note = f"Multi-tapped cells: {', '.join(str(n) for n in nums)}"
    elif act == "hover_cell" and cell is not None:
        with _LOCK:
            cx, cy = cell_center(_RECT, int(cell))
        from tools.smart_pointer import hover_pointer

        await asyncio.to_thread(hover_pointer, cx, cy)
        note = f"Hovering on cell {cell}"
    elif act in {"click_cell", "double_click_cell", "triple_click_cell", "right_click_cell", "middle_click_cell"} and cell is not None:
        with _LOCK:
            cx, cy = cell_center(_RECT, int(cell))
        kind = {
            "click_cell": "single",
            "double_click_cell": "double",
            "triple_click_cell": "triple",
            "right_click_cell": "right",
            "middle_click_cell": "middle",
        }[act]
        await asyncio.to_thread(_do_click, kind, cx, cy, restore=False)
        note = f"{kind.title()} click on cell {cell}"
    elif act == "drag_cells" and cell is not None and target_cell is not None:
        with _LOCK:
            x1, y1 = cell_center(_RECT, int(cell))
            x2, y2 = cell_center(_RECT, int(target_cell))
        def _drag():
            pyautogui.moveTo(x1, y1, duration=0.06)
            pyautogui.dragTo(x2, y2, duration=0.35, button="left")
        await asyncio.to_thread(_drag)
        note = f"Dragged cell {cell} → {target_cell}"
    elif act == "drag_dir":
        px = _STEP_PX.get(step, 140)
        dx, dy = {"left": (-px, 0), "right": (px, 0), "up": (0, -px), "down": (0, px)}.get(direction, (0, 0))
        await asyncio.to_thread(pyautogui.dragRel, dx, dy, duration=0.30, button="left")
        note = f"Dragged {direction} ({px}px)"
    elif act == "draw":
        shape = (target or "circle").strip().lower()
        await asyncio.to_thread(_draw_shape_sync, shape, step, direction or "right")
        note = f"Drew {step} {shape}"
    elif act in {"click", "double_click", "triple_click", "right_click", "middle_click"}:
        kind = act.replace("_click", "").replace("click", "single")
        await asyncio.to_thread(_do_click, kind)
        note = f"{kind.title()} click"
    elif act == "mouse_down":
        await asyncio.to_thread(pyautogui.mouseDown)
        with _LOCK:
            _DRAGGING = True
        note = "Holding left button"
    elif act == "mouse_up":
        await asyncio.to_thread(pyautogui.mouseUp)
        with _LOCK:
            _DRAGGING = False
        note = "Released left button"
    elif act == "move":
        px = _STEP_PX.get(step, 140)
        dx, dy = {"left": (-px, 0), "right": (px, 0), "up": (0, -px), "down": (0, px)}.get(direction, (0, 0))
        await asyncio.to_thread(pyautogui.moveRel, dx, dy, duration=0.08)
        note = f"Moved {direction} ({px}px)"
    elif act == "jump":
        _, _, w, h = await asyncio.to_thread(_screen_rect)
        coords = {
            "center": (w // 2, h // 2),
            "top_left": (int(w * 0.08), int(h * 0.08)),
            "top_right": (int(w * 0.92), int(h * 0.08)),
            "bottom_left": (int(w * 0.08), int(h * 0.90)),
            "bottom_right": (int(w * 0.92), int(h * 0.90)),
            # Fullscreen Windows 11 File Explorer zones (calibrated to user's screenshot)
            "sidebar": (int(w * 0.060), int(h * 0.342)),
            "toolbar": (int(w * 0.175), int(h * 0.130)),
            "files_area": (int(w * 0.420), int(h * 0.350)),
            # Exact toolbar row (y = 0.130)
            "explorer_new": (int(w * 0.032), int(h * 0.130)),
            "explorer_cut": (int(w * 0.080), int(h * 0.130)),
            "explorer_copy": (int(w * 0.111), int(h * 0.130)),
            "explorer_paste": (int(w * 0.143), int(h * 0.130)),
            "explorer_rename": (int(w * 0.175), int(h * 0.130)),
            "explorer_share": (int(w * 0.205), int(h * 0.130)),
            "explorer_delete": (int(w * 0.236), int(h * 0.130)),
            "explorer_sort": (int(w * 0.283), int(h * 0.130)),
            "explorer_view": (int(w * 0.341), int(h * 0.130)),
            "explorer_filter": (int(w * 0.401), int(h * 0.130)),
            "explorer_more": (int(w * 0.450), int(h * 0.130)),
            "explorer_preview": (int(w * 0.966), int(h * 0.130)),
            # Exact pinned sidebar locations (x = 0.060)
            "explorer_gallery": (int(w * 0.060), int(h * 0.223)),
            "explorer_kilo": (int(w * 0.060), int(h * 0.657)),
            "explorer_scratch": (int(w * 0.060), int(h * 0.696)),
            "explorer_my_server": (int(w * 0.060), int(h * 0.735)),
            "explorer_music": (int(w * 0.060), int(h * 0.618)),
            "explorer_this_pc": (int(w * 0.060), int(h * 0.813)),
            "explorer_drive_b": (int(w * 0.060), int(h * 0.852)),
            "explorer_drive_c": (int(w * 0.060), int(h * 0.892)),
            "explorer_drive_e": (int(w * 0.060), int(h * 0.931)),
        }
        tx, ty = coords.get(target, (w // 2, h // 2))
        if target.startswith("explorer_"):
            await asyncio.to_thread(_focus_explorer_sync, getattr(context, "target_hwnd", None))
            await asyncio.to_thread(_do_click, "single", tx, ty)
            note = f"Clicked {target.replace('explorer_', '').replace('_', ' ')}"
        else:
            await asyncio.to_thread(pyautogui.moveTo, tx, ty, duration=0.10)
            note = f"Jumped to {target.replace('_', ' ')}"
    elif act == "goto_folder":
        import os
        raw_path = _EXPLORER_FOLDERS.get(target, "")
        if not raw_path:
            return {"error": f"Unknown folder: {target}"}
        resolved = os.path.expandvars(raw_path)
        def _nav():
            _focus_explorer_sync(getattr(context, "target_hwnd", None))
            pyautogui.hotkey("alt", "d")
            time.sleep(0.08)
            pyautogui.write(resolved, interval=0.01)
            pyautogui.press("enter")
        await asyncio.to_thread(_nav)
        note = f"Opened folder: {target}"
    elif act == "scroll":
        amt = {"tiny": 150, "little": 200, "small": 250, "medium": 520, "big": 950, "far": 1100, "way": 1200}.get(step, 520)
        if direction in {"left", "right"}:
            await asyncio.to_thread(pyautogui.hscroll, amt if direction == "right" else -amt)
        else:
            await asyncio.to_thread(pyautogui.scroll, amt if direction == "up" else -amt)
        try:
            from tools.opensky_features import record_scroll_direction

            record_scroll_direction(direction)
        except Exception:
            pass
        note = f"Scrolled {direction}"
    elif act == "auto_scroll":
        if _AUTO_SCROLL_TASK is not None and not _AUTO_SCROLL_TASK.done():
            _AUTO_SCROLL_TASK.cancel()
        _AUTO_SCROLL_STOP.clear()
        d = direction if direction in {"up", "down"} else "down"
        _AUTO_SCROLL_TASK = asyncio.create_task(_auto_scroll_loop(d))
        note = f"Auto-scrolling {d} (say 'stop scrolling')"
    elif act == "stop_scroll":
        _AUTO_SCROLL_STOP.set()
        if _AUTO_SCROLL_TASK is not None and not _AUTO_SCROLL_TASK.done():
            _AUTO_SCROLL_TASK.cancel()
        note = "Stopped auto-scroll"
    elif act == "shortcut":
        _no_refocus = {
            "open explorer", "file explorer", "open settings", "command palette",
            "two finger tap", "pinch in", "pinch out",
            "three finger tap", "three finger swipe up", "three finger swipe down",
            "three finger swipe left", "three finger swipe right",
            "four finger tap", "four finger swipe left", "four finger swipe right",
        }
        if target in _CHROME_NORMAL_SHORTCUTS:
            await asyncio.to_thread(_focus_browser_sync, getattr(context, "target_hwnd", None))
        elif target in _NORMAL_MODE_SHORTCUTS and target not in _no_refocus:
            await asyncio.to_thread(_focus_explorer_sync, getattr(context, "target_hwnd", None))
        await asyncio.to_thread(_run_shortcut, target)
        note = f"Shortcut: {target}"
    else:
        return {"error": f"Unknown handsfree_mode action: {act}"}

    with _LOCK:
        _LAST_ACTION = note
    if was_active:
        _sync_ui(note)
    return {"action": act, "active": was_active, "verified": True, "final_reply": note}
