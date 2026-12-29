"""Live Macro Recorder for Hero (pure stdlib ctypes, zero extra installs).

Records real mouse clicks (left / right / middle) with exact physical-pixel
coordinates and timing deltas while ignoring clicks inside Hero's own window.
Saves reusable macros to ``<data_dir>/macros.json`` and replays them smoothly
via ``tools.native_win32.send_click(..., pin=True)``.
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from core.config_manager import ConfigManager
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

_VK_LBUTTON = 0x01
_VK_RBUTTON = 0x02
_VK_MBUTTON = 0x04
_MAX_EVENTS = 120
_MAX_RECORD_SEC = 180.0

_LOCK = threading.Lock()
_RECORDING = False
_STOP_EVENT = threading.Event()
_THREAD: threading.Thread | None = None
_ACTIVE_NAME = "last-macro"
_EVENTS: list[dict[str, Any]] = []


def _macros_path() -> Path:
    return ConfigManager.data_dir() / "macros.json"


def _load_macros() -> dict[str, list[dict[str, Any]]]:
    p = _macros_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_macros(data: dict[str, list[dict[str, Any]]]) -> None:
    p = _macros_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _normalize_name(raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "-", (raw or "").strip()).strip("-").lower()
    return clean[:48] or "last-macro"


def is_recording() -> bool:
    with _LOCK:
        return _RECORDING


def _is_own_window_at(x: int, y: int) -> bool:
    try:
        u = ctypes.windll.user32
        pt = wt.POINT(int(x), int(y))
        hwnd = u.WindowFromPoint(pt)
        if not hwnd:
            return False
        pid = wt.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) == os.getpid()
    except Exception:
        return False


def _record_loop() -> None:
    from tools.native_win32 import ensure_dpi_aware

    ensure_dpi_aware()
    u = ctypes.windll.user32
    prev_down = {
        _VK_LBUTTON: False,
        _VK_RBUTTON: False,
        _VK_MBUTTON: False,
    }
    btn_map = {
        _VK_LBUTTON: "left",
        _VK_RBUTTON: "right",
        _VK_MBUTTON: "middle",
    }
    active_drag: dict[int, dict[str, Any]] = {}
    started = time.monotonic()
    last_ts = started
    pt = wt.POINT()

    while not _STOP_EVENT.is_set() and (time.monotonic() - started) < _MAX_RECORD_SEC:
        for vk, btn_name in btn_map.items():
            is_down = (u.GetAsyncKeyState(vk) & 0x8000) != 0
            if is_down and not prev_down[vk]:
                if u.GetCursorPos(ctypes.byref(pt)):
                    x, y = int(pt.x), int(pt.y)
                    if not _is_own_window_at(x, y):
                        now = time.monotonic()
                        delay = round(min(2.5, max(0.08, now - last_ts)), 3)
                        active_drag[vk] = {
                            "button": btn_name,
                            "start": (x, y),
                            "points": [(x, y)],
                            "delay": delay,
                            "ts": now,
                        }
            elif is_down and prev_down[vk] and vk in active_drag:
                if u.GetCursorPos(ctypes.byref(pt)):
                    x, y = int(pt.x), int(pt.y)
                    pts = active_drag[vk]["points"]
                    lx, ly = pts[-1]
                    if abs(x - lx) + abs(y - ly) >= 6 and len(pts) < 160:
                        pts.append((x, y))
            elif (not is_down) and prev_down[vk] and vk in active_drag:
                rec = active_drag.pop(vk)
                sx, sy = rec["start"]
                if u.GetCursorPos(ctypes.byref(pt)):
                    ex, ey = int(pt.x), int(pt.y)
                else:
                    ex, ey = rec["points"][-1]
                pts = rec["points"]
                if pts[-1] != (ex, ey):
                    pts.append((ex, ey))
                last_ts = time.monotonic()
                dist = ((ex - sx) ** 2 + (ey - sy) ** 2) ** 0.5
                with _LOCK:
                    if len(_EVENTS) < _MAX_EVENTS:
                        if dist >= 15.0:
                            _EVENTS.append({
                                "type": "drag",
                                "button": rec["button"],
                                "x1": sx,
                                "y1": sy,
                                "x2": ex,
                                "y2": ey,
                                "points": pts,
                                "delay": rec["delay"],
                            })
                        else:
                            _EVENTS.append({
                                "type": "click",
                                "button": rec["button"],
                                "x": sx,
                                "y": sy,
                                "delay": rec["delay"],
                            })
            prev_down[vk] = is_down
        time.sleep(0.015)


async def macro_recorder(
    context: ToolContext | None,
    action: str = "status",
    name: str = "",
) -> dict[str, Any]:
    """Record, stop, replay, list, or delete live mouse macros."""
    global _RECORDING, _THREAD, _ACTIVE_NAME, _EVENTS
    act = (action or "status").strip().lower()
    mname = _normalize_name(name) if name else ""

    if act == "start":
        with _LOCK:
            if _RECORDING:
                return {
                    "recording": True,
                    "name": _ACTIVE_NAME,
                    "verified": True,
                    "final_reply": f"Already recording macro **`{_ACTIVE_NAME}`** ({len(_EVENTS)} event(s)). Say **`stop recording`** when done.",
                }
            _ACTIVE_NAME = mname or "last-macro"
            _EVENTS = []
            _STOP_EVENT.clear()
            _RECORDING = True
        _THREAD = threading.Thread(target=_record_loop, name="hero-macro-rec", daemon=True)
        _THREAD.start()
        return {
            "recording": True,
            "name": _ACTIVE_NAME,
            "verified": True,
            "final_reply": (
                f"🔴 Recording macro **`{_ACTIVE_NAME}`** — perform your clicks now. "
                f"Say **`stop recording`** to save (Hero's own window is ignored)."
            ),
        }

    if act == "stop":
        with _LOCK:
            was_rec = _RECORDING
            _STOP_EVENT.set()
            _RECORDING = False
            rec_name = mname or _ACTIVE_NAME or "last-macro"
            events = list(_EVENTS)
        if not was_rec and not events:
            return {"recording": False, "verified": True, "final_reply": "No macro recording is currently active."}
        if not events:
            return {"recording": False, "saved": False, "verified": True, "final_reply": "Stopped recording — no clicks were captured."}
        with _LOCK:
            data = _load_macros()
            data[rec_name] = events
            _save_macros(data)
        return {
            "recording": False,
            "saved": True,
            "name": rec_name,
            "count": len(events),
            "verified": True,
            "final_reply": f"Saved macro **`{rec_name}`** ({len(events)} click(s)). Replay with: `play macro {rec_name}`",
        }

    if act == "play":
        with _LOCK:
            data = _load_macros()
            if mname:
                target_name = mname
            elif _ACTIVE_NAME in data:
                target_name = _ACTIVE_NAME
            elif data:
                target_name = list(data.keys())[-1]
            else:
                target_name = "last-macro"
            events = list(data.get(target_name) or [])
        if not events:
            return {"error": f"No saved macro named '{target_name}'.", "verified": False, "final_reply": f"No saved macro named **`{target_name}`**."}
        from tools.native_win32 import send_click
        from tools.paint_draw import _draw_strokes_win32

        replayed = 0
        for ev in events:
            delay = min(2.5, max(0.05, float(ev.get("delay", 0.25))))
            await asyncio.sleep(delay)
            etype = ev.get("type")
            if etype == "drag":
                pts = ev.get("points") or [[ev["x1"], ev["y1"]], [ev["x2"], ev["y2"]]]
                norm_pts = [(int(p[0]), int(p[1])) for p in pts if len(p) >= 2]
                if len(norm_pts) >= 2:
                    await asyncio.to_thread(_draw_strokes_win32, [norm_pts])
                    replayed += 1
            elif etype == "click":
                await asyncio.to_thread(
                    send_click,
                    int(ev["x"]),
                    int(ev["y"]),
                    str(ev.get("button") or "left"),
                    1,
                    (),
                    0,
                    True,
                )
                replayed += 1
        return {
            "name": target_name,
            "replayed": replayed,
            "verified": replayed > 0,
            "final_reply": f"Replayed macro **`{target_name}`** ({replayed} action(s)).",
        }

    if act == "delete":
        if not mname:
            return {"error": "Macro name required.", "final_reply": "Specify a macro name to delete."}
        with _LOCK:
            data = _load_macros()
            if mname not in data:
                return {"error": f"No macro named '{mname}'.", "final_reply": f"No saved macro named **`{mname}`**."}
            del data[mname]
            _save_macros(data)
        return {"deleted": mname, "verified": True, "final_reply": f"Deleted macro **`{mname}`**."}

    if act == "list":
        with _LOCK:
            data = _load_macros()
        if not data:
            return {"macros": {}, "verified": True, "final_reply": "No saved macros yet. Say **`record macro`** to create one."}
        lines = [f"**Saved Macros ({len(data)}):**"]
        for k, evs in sorted(data.items()):
            lines.append(f"- **`{k}`** — {len(evs)} click(s)")
        return {"macros": data, "verified": True, "final_reply": "\n".join(lines)}

    # status
    with _LOCK:
        return {
            "recording": _RECORDING,
            "name": _ACTIVE_NAME,
            "count": len(_EVENTS),
            "verified": True,
            "final_reply": (
                f"Macro recorder is **{'RECORDING' if _RECORDING else 'IDLE'}**"
                + (f" (`{_ACTIVE_NAME}`, {len(_EVENTS)} event(s))." if _RECORDING else ".")
            ),
        }
