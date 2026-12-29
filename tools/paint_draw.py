"""Smooth automated drawing on Windows Paint (mspaint.exe).

Supports:
1. Instant built-in local shapes (reuses tools.mouse_actions._build_shape_strokes)
   plus multi-stroke composite sketches (house, sun, stickman, tree, flower, car).
2. AI-generated normalized 0..1000 polyline strokes for any custom drawing prompt
   (e.g. "draw a rocket on paint", "draw a cat in paint").
3. Automatic Paint launch / focus + canvas-safe bounding box calculation so strokes
   always land inside the white Paint canvas (skipping the top ribbon & status bar).
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wt
import json
import logging
import math
import re
import subprocess
import time
from typing import Any, Callable

import win32gui
import win32process
import psutil
from google import genai
from google.genai import types

from core.config_manager import ConfigManager
from tools.mouse_actions import _build_shape_strokes
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_INPUT_MOUSE = 0
_ULONG_PTR = ctypes.c_size_t

_KNOWN_SIMPLE_SHAPES = frozenset({
    "line", "horizontal line", "vertical line", "square", "box",
    "rectangle", "rect", "triangle", "diamond", "circle", "oval",
    "star", "heart", "spiral", "zigzag", "smiley", "smile", "arrow",
})


_PAINT_SHORTCUTS: list[tuple[str, str]] = [
    ("Ctrl + N", "New canvas"),
    ("Ctrl + O", "Open image"),
    ("Ctrl + S", "Save"),
    ("F12", "Save As"),
    ("Ctrl + P", "Print"),
    ("Ctrl + Z", "Undo"),
    ("Ctrl + Y", "Redo"),
    ("Ctrl + A", "Select all"),
    ("Ctrl + X / C / V", "Cut / Copy / Paste"),
    ("Delete", "Delete selection"),
    ("Ctrl + W", "Resize and skew"),
    ("Ctrl + E", "Image properties"),
    ("Ctrl + Shift + X", "Crop selection"),
    ("Ctrl + Page Up", "Zoom in"),
    ("Ctrl + Page Down", "Zoom out"),
    ("Ctrl + G", "Toggle gridlines"),
    ("Ctrl + R", "Toggle rulers"),
    ("F11", "Full-screen view"),
    ("Ctrl + Numpad +", "Increase brush/eraser size"),
    ("Ctrl + Numpad -", "Decrease brush/eraser size"),
    ("Ctrl + Shift + N", "New layer (Win 11 Paint)"),
    ("F10 / Alt", "Show ribbon keytips"),
    ("Alt + F4", "Close Paint"),
]


def paint_shortcuts_text() -> str:
    return "**Microsoft Paint Shortcuts:**\n" + "\n".join(f"- `{k}` — {v}" for k, v in _PAINT_SHORTCUTS)


def trace_image_strokes(image_path: str, canvas_rect: tuple[int, int, int, int], max_strokes: int = 80) -> list[list[tuple[int, int]]]:
    """Trace an image file's edges into horizontal pen strokes using Pillow (zero extra installs)."""
    from pathlib import Path
    from PIL import Image, ImageFilter

    p = Path(image_path.strip().strip('"\''))
    if not p.is_file():
        return []
    try:
        with Image.open(p) as im:
            gray = im.convert("L")
            gray.thumbnail((140, 140), Image.Resampling.BILINEAR)
            edges = gray.filter(ImageFilter.FIND_EDGES)
            w, h = edges.size
            px = edges.load()
        left, top, right, bottom = canvas_rect
        cw, ch = max(1, right - left), max(1, bottom - top)
        scale = min((cw * 0.86) / max(1, w), (ch * 0.86) / max(1, h))
        ox = left + (cw - w * scale) / 2.0
        oy = top + (ch - h * scale) / 2.0
        strokes: list[list[tuple[int, int]]] = []
        step_y = max(1, h // 60)
        for y in range(0, h, step_y):
            run_start = None
            for x in range(w):
                is_edge = px[x, y] >= 55
                if is_edge and run_start is None:
                    run_start = x
                elif not is_edge and run_start is not None:
                    if x - run_start >= 2:
                        strokes.append([
                            (int(round(ox + run_start * scale)), int(round(oy + y * scale))),
                            (int(round(ox + (x - 1) * scale)), int(round(oy + y * scale))),
                        ])
                    run_start = None
            if run_start is not None and w - run_start >= 2:
                strokes.append([
                    (int(round(ox + run_start * scale)), int(round(oy + y * scale))),
                    (int(round(ox + (w - 1) * scale)), int(round(oy + y * scale))),
                ])
            if len(strokes) >= max_strokes:
                break
        return strokes[:max_strokes]
    except Exception:
        return []


_TYPO_FIXES = {
    "cicle": "circle",
    "cirle": "circle",
    "circel": "circle",
    "crcl": "circle",
    "sqare": "square",
    "sqaure": "square",
    "triagle": "triangle",
    "tringle": "triangle",
    "rectagle": "rectangle",
    "recangle": "rectangle",
    "dimond": "diamond",
    "hearrt": "heart",
    "hert": "heart",
    "stra": "star",
    "satar": "star",
    "pentagn": "pentagon",
    "hexagn": "hexagon",
    "heptagn": "heptagon",
    "octagn": "octagon",
    "clynder": "cylinder",
    "roket": "rocket",
    "buterfly": "butterfly",
    "umbrela": "umbrella",
    "flwr": "flower",
    "stikman": "stickman",
    "smily": "smiley",
    "lite": "lightning",
    "cresant": "crescent",
    "cresent": "crescent",
    "tick": "checkmark",
    "check": "checkmark",
    "plus": "cross",
    "bolt": "lightning",
    "moon": "crescent",
}


def _polygon_pts(cx: float, cy: float, r: float, sides: int, start_deg: float = -90.0) -> list[tuple[int, int]]:
    pts = []
    for i in range(sides):
        ang = math.radians(start_deg + (360.0 * i / sides))
        pts.append((int(round(cx + r * math.cos(ang))), int(round(cy + r * math.sin(ang)))))
    pts.append(pts[0])
    return pts


def _clean_subject(raw: str) -> str:
    s = (raw or "").strip().lower()
    s = re.sub(r"^(?:analyse|analyze)\s+(?:the\s+)?screen[, ]+(?:and\s+)?", "", s).strip()
    s = re.sub(r"^(?:open\s+(?:ms\s*)?paint(?:\s+app)?\s+(?:and|then)\s+)", "", s).strip()
    s = re.sub(r"^(?:draw|sketch|paint)\s+", "", s).strip()
    s = re.sub(r"^(?:a|an|the|some|me\s+a|me\s+an|me)\s+", "", s).strip()
    s = re.sub(r"\s+(?:on|in|inside|using|with)\s+(?:ms\s*)?paint(?:\s+app)?$", "", s).strip()
    s = re.sub(r"\s+(?:in|at|on)\s+(?:the\s+)?(?:centerr?|centre|middle)(?:\s+of\s+(?:the\s+)?(?:screen|canvas|paint))?$", "", s).strip()
    s = s.strip(" .!?")
    return _TYPO_FIXES.get(s, s)


def _circle_pts(cx: float, cy: float, rx: float, ry: float, steps: int = 24) -> list[tuple[int, int]]:
    return [
        (int(round(cx + rx * math.cos(2 * math.pi * i / steps))), int(round(cy + ry * math.sin(2 * math.pi * i / steps))))
        for i in range(steps + 1)
    ]


def build_paint_strokes(subject: str, cx: int, cy: int, size: int = 260) -> list[list[tuple[int, int]]] | None:
    """Return local polyline strokes for known shapes & composite sketches, or None for AI mode."""
    sub = _clean_subject(subject)
    if not sub:
        return None
    s = max(80, min(560, int(size)))
    r = s / 2.0

    # High-smoothness primary shapes
    if sub == "circle":
        return [_circle_pts(cx, cy, r, r, 48)]
    if sub == "oval":
        return [_circle_pts(cx, cy, r * 1.3, r * 0.78, 48)]
    if sub == "heart":
        pts = []
        for i in range(41):
            t = 2 * math.pi * i / 40.0
            hx = 16.0 * (math.sin(t) ** 3)
            hy = -(13.0 * math.cos(t) - 5.0 * math.cos(2 * t) - 2.0 * math.cos(3 * t) - math.cos(4 * t))
            pts.append((int(round(cx + (hx / 16.0) * r * 0.92)), int(round(cy + (hy / 16.0) * r * 0.92))))
        return [pts]
    if sub == "pentagon":
        return [_polygon_pts(cx, cy, r, 5)]
    if sub == "hexagon":
        return [_polygon_pts(cx, cy, r, 6)]
    if sub == "heptagon":
        return [_polygon_pts(cx, cy, r, 7)]
    if sub == "octagon":
        return [_polygon_pts(cx, cy, r, 8, start_deg=-67.5)]
    if sub == "nonagon":
        return [_polygon_pts(cx, cy, r, 9)]
    if sub == "decagon":
        return [_polygon_pts(cx, cy, r, 10)]
    if sub == "right triangle":
        return [[(int(cx - r * 0.8), int(cy + r * 0.8)), (int(cx - r * 0.8), int(cy - r * 0.8)),
                 (int(cx + r * 0.85), int(cy + r * 0.8)), (int(cx - r * 0.8), int(cy + r * 0.8))]]
    if sub == "cube":
        d = r * 0.58
        off_x, off_y = r * 0.38, -r * 0.34
        front = [(int(cx - d - off_x * 0.3), int(cy - d - off_y * 0.3)),
                 (int(cx + d - off_x * 0.3), int(cy - d - off_y * 0.3)),
                 (int(cx + d - off_x * 0.3), int(cy + d - off_y * 0.3)),
                 (int(cx - d - off_x * 0.3), int(cy + d - off_y * 0.3))]
        front.append(front[0])
        back = [(int(x + off_x), int(y + off_y)) for (x, y) in front[:4]]
        back.append(back[0])
        edges = [[front[i], back[i]] for i in range(4)]
        return [front, back, *edges]
    if sub == "cylinder":
        rx, ry = r * 0.65, r * 0.24
        top_e = _circle_pts(cx, cy - r * 0.62, rx, ry, 36)
        bot_e = _circle_pts(cx, cy + r * 0.62, rx, ry, 36)
        left_s = [(int(cx - rx), int(cy - r * 0.62)), (int(cx - rx), int(cy + r * 0.62))]
        right_s = [(int(cx + rx), int(cy - r * 0.62)), (int(cx + rx), int(cy + r * 0.62))]
        return [top_e, bot_e, left_s, right_s]
    if sub == "cone":
        rx, ry = r * 0.65, r * 0.22
        apex = (cx, int(cy - r * 0.8))
        base = _circle_pts(cx, cy + r * 0.62, rx, ry, 36)
        left_s = [apex, (int(cx - rx), int(cy + r * 0.62))]
        right_s = [apex, (int(cx + rx), int(cy + r * 0.62))]
        return [base, left_s, right_s]
    if sub == "pyramid":
        apex = (cx, int(cy - r * 0.82))
        bl = (int(cx - r * 0.78), int(cy + r * 0.56))
        bc = (int(cx + r * 0.12), int(cy + r * 0.82))
        br = (int(cx + r * 0.82), int(cy + r * 0.42))
        return [[bl, bc, br, apex, bl], [apex, bc]]
    if sub == "crescent":
        outer = [(int(round(cx + r * 0.82 * math.cos(math.radians(a)))), int(round(cy + r * 0.82 * math.sin(math.radians(a)))))
                 for a in range(-120, 121, 10)]
        inner = [(int(round(cx + r * 0.28 + r * 0.68 * math.cos(math.radians(a)))), int(round(cy + r * 0.68 * math.sin(math.radians(a)))))
                 for a in range(110, -111, -10)]
        outer.extend(inner)
        outer.append(outer[0])
        return [outer]
    if sub == "cloud":
        return [
            _circle_pts(cx - r * 0.42, cy + r * 0.1, r * 0.34, r * 0.28, 22),
            _circle_pts(cx, cy - r * 0.12, r * 0.42, r * 0.34, 24),
            _circle_pts(cx + r * 0.44, cy + r * 0.1, r * 0.34, r * 0.28, 22),
            [(int(cx - r * 0.68), int(cy + r * 0.34)), (int(cx + r * 0.68), int(cy + r * 0.34))],
        ]
    if sub == "cross":
        w, h = r * 0.26, r * 0.85
        pts = [(cx - w, cy - h), (cx + w, cy - h), (cx + w, cy - w), (cx + h, cy - w),
               (cx + h, cy + w), (cx + w, cy + w), (cx + w, cy + h), (cx - w, cy + h),
               (cx - w, cy + w), (cx - h, cy + w), (cx - h, cy - w), (cx - w, cy - w), (cx - w, cy - h)]
        return [[(int(x), int(y)) for (x, y) in pts]]
    if sub == "checkmark":
        return [[(int(cx - r * 0.68), int(cy + r * 0.05)), (int(cx - r * 0.18), int(cy + r * 0.56)), (int(cx + r * 0.72), int(cy - r * 0.55))]]
    if sub == "lightning":
        pts = [(cx + r * 0.15, cy - r * 0.9), (cx - r * 0.42, cy + r * 0.04), (cx + r * 0.06, cy + r * 0.04),
               (cx - r * 0.18, cy + r * 0.9), (cx + r * 0.45, cy - r * 0.12), (cx - r * 0.04, cy - r * 0.12), (cx + r * 0.15, cy - r * 0.9)]
        return [[(int(x), int(y)) for (x, y) in pts]]
    if sub == "infinity":
        pts = []
        for i in range(49):
            t = 2 * math.pi * i / 48.0
            denom = 1.0 + math.sin(t) ** 2
            ix = (r * 0.95 * math.cos(t)) / denom
            iy = (r * 0.75 * math.sin(t) * math.cos(t)) / denom
            pts.append((int(round(cx + ix)), int(round(cy + iy))))
        return [pts]
    if sub == "crown":
        pts = [(cx - r * 0.8, cy + r * 0.5), (cx - r * 0.85, cy - r * 0.35), (cx - r * 0.35, cy + r * 0.05),
               (cx, cy - r * 0.65), (cx + r * 0.35, cy + r * 0.05), (cx + r * 0.85, cy - r * 0.35),
               (cx + r * 0.8, cy + r * 0.5), (cx - r * 0.8, cy + r * 0.5)]
        return [[(int(x), int(y)) for (x, y) in pts]]
    if sub == "envelope":
        w, h = r * 0.9, r * 0.62
        box = [(int(cx - w), int(cy - h)), (int(cx + w), int(cy - h)), (int(cx + w), int(cy + h)), (int(cx - w), int(cy + h)), (int(cx - w), int(cy - h))]
        flap = [(int(cx - w), int(cy - h)), (cx, int(cy + h * 0.18)), (int(cx + w), int(cy - h))]
        return [box, flap]
    if sub == "flag":
        pole = [(int(cx - r * 0.5), int(cy + r * 0.9)), (int(cx - r * 0.5), int(cy - r * 0.85))]
        cloth = [(int(cx - r * 0.5), int(cy - r * 0.85)), (int(cx + r * 0.7), int(cy - r * 0.45)), (int(cx - r * 0.5), int(cy - r * 0.05))]
        return [pole, cloth]
    if sub == "rocket":
        body = [(cx, int(cy - r * 0.9)), (int(cx + r * 0.32), int(cy - r * 0.35)), (int(cx + r * 0.32), int(cy + r * 0.48)),
                (int(cx - r * 0.32), int(cy + r * 0.48)), (int(cx - r * 0.32), int(cy - r * 0.35)), (cx, int(cy - r * 0.9))]
        fin_l = [(int(cx - r * 0.32), int(cy + r * 0.12)), (int(cx - r * 0.65), int(cy + r * 0.62)), (int(cx - r * 0.32), int(cy + r * 0.48))]
        fin_r = [(int(cx + r * 0.32), int(cy + r * 0.12)), (int(cx + r * 0.65), int(cy + r * 0.62)), (int(cx + r * 0.32), int(cy + r * 0.48))]
        win = _circle_pts(cx, cy - r * 0.15, r * 0.14, r * 0.14, 18)
        flame = [(int(cx - r * 0.18), int(cy + r * 0.48)), (cx, int(cy + r * 0.9)), (int(cx + r * 0.18), int(cy + r * 0.48))]
        return [body, fin_l, fin_r, win, flame]
    if sub == "balloon":
        oval = _circle_pts(cx, cy - r * 0.25, r * 0.48, r * 0.6, 36)
        string = [(cx, int(cy + r * 0.35)), (int(cx - r * 0.12), int(cy + r * 0.58)), (int(cx + r * 0.12), int(cy + r * 0.78)), (cx, int(cy + r * 0.95))]
        return [oval, string]
    if sub == "umbrella":
        dome = [(int(round(cx + r * 0.85 * math.cos(math.radians(a)))), int(round(cy + r * 0.15 + r * 0.75 * math.sin(math.radians(a)))))
                for a in range(180, 361, 10)]
        dome.append(dome[0])
        handle = [(cx, int(cy + r * 0.15)), (cx, int(cy + r * 0.78)), (int(cx - r * 0.14), int(cy + r * 0.9)), (int(cx - r * 0.28), int(cy + r * 0.76))]
        return [dome, handle]
    if sub == "fish":
        body = _circle_pts(cx - r * 0.1, cy, r * 0.68, r * 0.38, 32)
        tail = [(int(cx + r * 0.55), cy), (int(cx + r * 0.95), int(cy - r * 0.38)), (int(cx + r * 0.95), int(cy + r * 0.38)), (int(cx + r * 0.55), cy)]
        eye = _circle_pts(cx - r * 0.45, cy - r * 0.08, r * 0.06, r * 0.06, 12)
        return [body, tail, eye]
    if sub == "butterfly":
        wl1 = _circle_pts(cx - r * 0.44, cy - r * 0.22, r * 0.38, r * 0.28, 22)
        wl2 = _circle_pts(cx - r * 0.36, cy + r * 0.26, r * 0.28, r * 0.22, 20)
        wr1 = _circle_pts(cx + r * 0.44, cy - r * 0.22, r * 0.38, r * 0.28, 22)
        wr2 = _circle_pts(cx + r * 0.36, cy + r * 0.26, r * 0.28, r * 0.22, 20)
        body = [(cx, int(cy - r * 0.48)), (cx, int(cy + r * 0.52))]
        ant_l = [(cx, int(cy - r * 0.48)), (int(cx - r * 0.2), int(cy - r * 0.78))]
        ant_r = [(cx, int(cy - r * 0.48)), (int(cx + r * 0.2), int(cy - r * 0.78))]
        return [wl1, wl2, wr1, wr2, body, ant_l, ant_r]
    if sub == "cat":
        head = _circle_pts(cx, cy + r * 0.08, r * 0.62, r * 0.54, 36)
        ear_l = [(int(cx - r * 0.48), int(cy - r * 0.24)), (int(cx - r * 0.56), int(cy - r * 0.78)), (int(cx - r * 0.14), int(cy - r * 0.42))]
        ear_r = [(int(cx + r * 0.48), int(cy - r * 0.24)), (int(cx + r * 0.56), int(cy - r * 0.78)), (int(cx + r * 0.14), int(cy - r * 0.42))]
        eye_l = _circle_pts(cx - r * 0.22, cy - r * 0.04, r * 0.07, r * 0.07, 12)
        eye_r = _circle_pts(cx + r * 0.22, cy - r * 0.04, r * 0.07, r * 0.07, 12)
        nose = [(int(cx - r * 0.08), int(cy + r * 0.12)), (int(cx + r * 0.08), int(cy + r * 0.12)), (cx, int(cy + r * 0.22)), (int(cx - r * 0.08), int(cy + r * 0.12))]
        w_l = [(int(cx - r * 0.25), int(cy + r * 0.18)), (int(cx - r * 0.85), int(cy + r * 0.12))]
        w_r = [(int(cx + r * 0.25), int(cy + r * 0.18)), (int(cx + r * 0.85), int(cy + r * 0.12))]
        return [head, ear_l, ear_r, eye_l, eye_r, nose, w_l, w_r]
    if sub == "robot":
        head = [(int(cx - r * 0.55), int(cy - r * 0.5)), (int(cx + r * 0.55), int(cy - r * 0.5)),
                (int(cx + r * 0.55), int(cy + r * 0.5)), (int(cx - r * 0.55), int(cy + r * 0.5)), (int(cx - r * 0.55), int(cy - r * 0.5))]
        ant = [(cx, int(cy - r * 0.5)), (cx, int(cy - r * 0.82))]
        bulb = _circle_pts(cx, cy - r * 0.86, r * 0.08, r * 0.08, 12)
        eye_l = _circle_pts(cx - r * 0.22, cy - r * 0.12, r * 0.1, r * 0.1, 14)
        eye_r = _circle_pts(cx + r * 0.22, cy - r * 0.12, r * 0.1, r * 0.1, 14)
        mouth = [(int(cx - r * 0.28), int(cy + r * 0.22)), (int(cx + r * 0.28), int(cy + r * 0.22))]
        return [head, ant, bulb, eye_l, eye_r, mouth]

    if sub in {"nike", "nike logo", "swoosh"}:
        pts = [(cx - r * 0.88, cy - r * 0.18), (cx - r * 0.62, cy + r * 0.28),
               (cx - r * 0.28, cy + r * 0.22), (cx + r * 0.92, cy - r * 0.34),
               (cx - r * 0.32, cy + r * 0.04), (cx - r * 0.62, cy + r * 0.02), (cx - r * 0.88, cy - r * 0.18)]
        return [[(int(x), int(y)) for (x, y) in pts]]
    if sub in {"windows", "windows logo"}:
        g = r * 0.06
        w = r * 0.42
        boxes = []
        for ox in (-w - g, g):
            for oy in (-w - g, g):
                boxes.append([
                    (int(cx + ox), int(cy + oy)), (int(cx + ox + w), int(cy + oy)),
                    (int(cx + ox + w), int(cy + oy + w)), (int(cx + ox), int(cy + oy + w)),
                    (int(cx + ox), int(cy + oy)),
                ])
        return boxes
    if sub in {"youtube", "youtube logo"}:
        w, h = r * 0.88, r * 0.58
        frame = [(int(cx - w), int(cy - h)), (int(cx + w), int(cy - h)),
                 (int(cx + w), int(cy + h)), (int(cx - w), int(cy + h)), (int(cx - w), int(cy - h))]
        play = [(int(cx - r * 0.22), int(cy - r * 0.28)), (int(cx + r * 0.32), cy),
                (int(cx - r * 0.22), int(cy + r * 0.28)), (int(cx - r * 0.22), int(cy - r * 0.28))]
        return [frame, play]
    if sub in {"instagram", "instagram logo"}:
        w = r * 0.72
        frame = [(int(cx - w), int(cy - w)), (int(cx + w), int(cy - w)),
                 (int(cx + w), int(cy + w)), (int(cx - w), int(cy + w)), (int(cx - w), int(cy - w))]
        lens = _circle_pts(cx, cy, r * 0.32, r * 0.32, 32)
        dot = _circle_pts(cx + r * 0.42, cy - r * 0.42, r * 0.08, r * 0.08, 12)
        return [frame, lens, dot]
    if sub in {"olympics", "olympic rings", "olympic logo"}:
        rr = r * 0.24
        return [
            _circle_pts(cx - rr * 2.2, cy - rr * 0.3, rr, rr, 28),
            _circle_pts(cx, cy - rr * 0.3, rr, rr, 28),
            _circle_pts(cx + rr * 2.2, cy - rr * 0.3, rr, rr, 28),
            _circle_pts(cx - rr * 1.1, cy + rr * 0.7, rr, rr, 28),
            _circle_pts(cx + rr * 1.1, cy + rr * 0.7, rr, rr, 28),
        ]
    if sub in {"peace", "peace sign", "peace logo"}:
        return [
            _circle_pts(cx, cy, r * 0.85, r * 0.85, 40),
            [(cx, int(cy - r * 0.85)), (cx, int(cy + r * 0.85))],
            [(cx, cy), (int(cx - r * 0.6), int(cy + r * 0.6))],
            [(cx, cy), (int(cx + r * 0.6), int(cy + r * 0.6))],
        ]
    if sub in {"triforce", "triforce logo"}:
        t1 = [(cx, int(cy - r * 0.8)), (int(cx - r * 0.42), cy), (int(cx + r * 0.42), cy), (cx, int(cy - r * 0.8))]
        t2 = [(int(cx - r * 0.42), cy), (int(cx - r * 0.84), int(cy + r * 0.8)), (cx, int(cy + r * 0.8)), (int(cx - r * 0.42), cy)]
        t3 = [(int(cx + r * 0.42), cy), (cx, int(cy + r * 0.8)), (int(cx + r * 0.84), int(cy + r * 0.8)), (int(cx + r * 0.42), cy)]
        return [t1, t2, t3]
    if sub in {"pokeball", "poke ball"}:
        return [
            _circle_pts(cx, cy, r * 0.82, r * 0.82, 40),
            [(int(cx - r * 0.82), cy), (int(cx - r * 0.22), cy)],
            [(int(cx + r * 0.22), cy), (int(cx + r * 0.82), cy)],
            _circle_pts(cx, cy, r * 0.22, r * 0.22, 20),
            _circle_pts(cx, cy, r * 0.1, r * 0.1, 14),
        ]
    if sub in {"tesla", "tesla logo"}:
        top = [(int(cx - r * 0.78), int(cy - r * 0.62)), (cx, int(cy - r * 0.82)), (int(cx + r * 0.78), int(cy - r * 0.62))]
        bar = [(int(cx - r * 0.62), int(cy - r * 0.42)), (cx, int(cy - r * 0.54)), (int(cx + r * 0.62), int(cy - r * 0.42))]
        stem = [(int(cx - r * 0.22), int(cy - r * 0.46)), (cx, int(cy + r * 0.86)), (int(cx + r * 0.22), int(cy - r * 0.46))]
        return [top, bar, stem]
    if sub in {"apple", "apple logo"}:
        body = _circle_pts(cx, cy + r * 0.1, r * 0.62, r * 0.66, 36)
        leaf = [(cx, int(cy - r * 0.56)), (int(cx + r * 0.16), int(cy - r * 0.88)), (int(cx + r * 0.34), int(cy - r * 0.72)), (cx, int(cy - r * 0.56))]
        return [body, leaf]

    # Simple single/sketch shapes from existing Hero generator
    if sub in _KNOWN_SIMPLE_SHAPES:
        return _build_shape_strokes(sub, cx, cy, s)

    if sub in {"house", "home"}:
        w, h = r * 0.9, r * 0.65
        base = [(int(cx - w), int(cy - h * 0.3)), (int(cx + w), int(cy - h * 0.3)),
                (int(cx + w), int(cy + h)), (int(cx - w), int(cy + h)), (int(cx - w), int(cy - h * 0.3))]
        roof = [(int(cx - w * 1.15), int(cy - h * 0.3)), (cx, int(cy - h * 1.3)), (int(cx + w * 1.15), int(cy - h * 0.3))]
        door = [(int(cx - w * 0.2), int(cy + h)), (int(cx - w * 0.2), int(cy + h * 0.2)),
                (int(cx + w * 0.2), int(cy + h * 0.2)), (int(cx + w * 0.2), int(cy + h))]
        win_l = [(int(cx - w * 0.72), int(cy + h * 0.02)), (int(cx - w * 0.38), int(cy + h * 0.02)),
                 (int(cx - w * 0.38), int(cy + h * 0.36)), (int(cx - w * 0.72), int(cy + h * 0.36)),
                 (int(cx - w * 0.72), int(cy + h * 0.02))]
        win_r = [(int(cx + w * 0.38), int(cy + h * 0.02)), (int(cx + w * 0.72), int(cy + h * 0.02)),
                 (int(cx + w * 0.72), int(cy + h * 0.36)), (int(cx + w * 0.38), int(cy + h * 0.36)),
                 (int(cx + w * 0.38), int(cy + h * 0.02))]
        return [base, roof, door, win_l, win_r]

    if sub in {"sun"}:
        strokes = [_circle_pts(cx, cy, r * 0.45, r * 0.45, 28)]
        for i in range(10):
            ang = 2 * math.pi * i / 10.0
            strokes.append([
                (int(round(cx + r * 0.56 * math.cos(ang))), int(round(cy + r * 0.56 * math.sin(ang)))),
                (int(round(cx + r * 0.92 * math.cos(ang))), int(round(cy + r * 0.92 * math.sin(ang)))),
            ])
        return strokes

    if sub in {"stickman", "stick man", "person", "man"}:
        head = _circle_pts(cx, cy - r * 0.65, r * 0.22, r * 0.22, 20)
        body = [(cx, int(cy - r * 0.43)), (cx, int(cy + r * 0.22))]
        arms = [(int(cx - r * 0.45), int(cy - r * 0.08)), (cx, int(cy - r * 0.25)), (int(cx + r * 0.45), int(cy - r * 0.08))]
        legs = [(int(cx - r * 0.38), int(cy + r * 0.8)), (cx, int(cy + r * 0.22)), (int(cx + r * 0.38), int(cy + r * 0.8))]
        return [head, body, arms, legs]

    if sub in {"tree"}:
        trunk = [(int(cx - r * 0.14), int(cy + r * 0.85)), (int(cx - r * 0.1), int(cy + r * 0.05)),
                 (int(cx + r * 0.1), int(cy + r * 0.05)), (int(cx + r * 0.14), int(cy + r * 0.85))]
        crown = _circle_pts(cx, cy - r * 0.22, r * 0.56, r * 0.46, 26)
        puff_l = _circle_pts(cx - r * 0.35, cy - r * 0.08, r * 0.32, r * 0.28, 20)
        puff_r = _circle_pts(cx + r * 0.35, cy - r * 0.08, r * 0.32, r * 0.28, 20)
        return [trunk, crown, puff_l, puff_r]

    if sub in {"flower"}:
        strokes = [_circle_pts(cx, cy - r * 0.15, r * 0.16, r * 0.16, 16)]
        for i in range(6):
            ang = 2 * math.pi * i / 6.0
            px = cx + r * 0.36 * math.cos(ang)
            py = (cy - r * 0.15) + r * 0.36 * math.sin(ang)
            strokes.append(_circle_pts(px, py, r * 0.19, r * 0.19, 14))
        stem = [(cx, int(cy + r * 0.02)), (cx, int(cy + r * 0.88))]
        leaf = [(cx, int(cy + r * 0.5)), (int(cx + r * 0.28), int(cy + r * 0.35)), (cx, int(cy + r * 0.6))]
        strokes.extend([stem, leaf])
        return strokes

    if sub in {"car"}:
        body = [(int(cx - r), int(cy + r * 0.22)), (int(cx - r), int(cy - r * 0.08)),
                (int(cx - r * 0.55), int(cy - r * 0.08)), (int(cx - r * 0.35), int(cy - r * 0.45)),
                (int(cx + r * 0.32), int(cy - r * 0.45)), (int(cx + r * 0.55), int(cy - r * 0.08)),
                (int(cx + r), int(cy - r * 0.08)), (int(cx + r), int(cy + r * 0.22)),
                (int(cx - r), int(cy + r * 0.22))]
        w_l = _circle_pts(cx - r * 0.55, cy + r * 0.25, r * 0.2, r * 0.2, 18)
        w_r = _circle_pts(cx + r * 0.55, cy + r * 0.25, r * 0.2, r * 0.2, 18)
        return [body, w_l, w_r]

    return None


def _find_paint_hwnd() -> int:
    found: list[int] = []

    def _cb(hwnd: int, _) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return True
            name = psutil.Process(pid).name().lower()
            title = (win32gui.GetWindowText(hwnd) or "").lower()
            if "opensky" in title or "hero" in title:
                return True
            if name in {"mspaint.exe", "paint.exe"} or title.endswith("- paint") or title == "paint":
                found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return found[0] if found else 0


def _detect_white_canvas_rect(frame: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Scan a downsampled screenshot of Paint's window to find the exact white canvas bounds."""
    try:
        import mss
        from PIL import Image

        fx, fy, fw, fh = frame
        if fw < 200 or fh < 200:
            return None
        with mss.mss() as sct:
            shot = sct.grab({"left": fx, "top": fy, "width": fw, "height": fh})
            im = Image.frombytes("RGB", shot.size, shot.rgb)
        sw, sh = 192, 108
        small = im.resize((sw, sh), Image.Resampling.BILINEAR)
        px = small.load()
        y_start = int(sh * 0.16)  # skip titlebar & top toolbar
        y_end = int(sh * 0.94)    # skip bottom status bar
        row_counts = []
        row_bounds = []
        for y in range(y_start, y_end):
            xs = []
            for x in range(sw):
                r, g, b = px[x, y]
                if r >= 238 and g >= 238 and b >= 238:
                    xs.append(x)
            row_counts.append(len(xs))
            row_bounds.append((xs[0], xs[-1]) if xs else None)
        if not row_counts:
            return None
        peak = max(row_counts)
        if peak < int(sw * 0.25):
            return None
        valid_rows = [i for i, c in enumerate(row_counts) if c >= int(peak * 0.72) and row_bounds[i] is not None]
        if len(valid_rows) < 6:
            return None
        cy0 = y_start + valid_rows[0]
        cy1 = y_start + valid_rows[-1]
        lefts = sorted(row_bounds[i][0] for i in valid_rows)
        rights = sorted(row_bounds[i][1] for i in valid_rows)
        cx0 = lefts[len(lefts) // 2]
        cx1 = rights[len(rights) // 2]
        left = fx + int(round((cx0 / sw) * fw))
        right = fx + int(round((cx1 / sw) * fw))
        top = fy + int(round((cy0 / sh) * fh))
        bottom = fy + int(round((cy1 / sh) * fh))
        if right - left >= 160 and bottom - top >= 120:
            return (left, top, right, bottom)
    except Exception:
        pass
    return None


def _ensure_paint_ready() -> tuple[int, tuple[int, int, int, int]]:
    """Open/focus Paint and return (hwnd, canvas_rect=(left, top, right, bottom))."""
    from tools.native_win32 import ensure_dpi_aware, get_visible_frame
    from tools.system_actions import _focus_window

    ensure_dpi_aware()
    hwnd = _find_paint_hwnd()
    if not hwnd:
        subprocess.Popen(["mspaint.exe"], shell=False)
        for _ in range(30):
            time.sleep(0.25)
            hwnd = _find_paint_hwnd()
            if hwnd:
                break
    if not hwnd:
        raise RuntimeError("Could not launch or find Microsoft Paint.")

    try:
        win32gui.ShowWindow(hwnd, 3)  # SW_MAXIMIZE for generous clean canvas
    except Exception:
        pass
    _focus_window(hwnd)
    time.sleep(0.35)

    frame = get_visible_frame(hwnd)
    if frame is not None:
        detected = _detect_white_canvas_rect(frame)
        if detected is not None:
            return hwnd, detected
        fx, fy, fw, fh = frame
        left = fx + int(fw * 0.18)
        right = fx + int(fw * 0.82)
        top = fy + int(fh * 0.27)
        bottom = fy + int(fh * 0.86)
        return hwnd, (left, top, max(left + 120, right), max(top + 120, bottom))
    return hwnd, (380, 270, 1540, 910)


def _interpolate_stroke(pts: list[tuple[int, int]], max_step_px: float = 10.0) -> list[tuple[int, int]]:
    if len(pts) < 2:
        return pts
    out: list[tuple[int, int]] = [pts[0]]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, int(math.ceil(dist / max_step_px)))
        for s in range(1, steps + 1):
            t = s / float(steps)
            out.append((int(round(x0 + (x1 - x0) * t)), int(round(y0 + (y1 - y0) * t))))
    return out


def _draw_strokes_win32(strokes: list[list[tuple[int, int]]]) -> int:
    """Draw smooth continuous strokes by locking left-click via real SendInput drag events.

    Windows 11 Paint (WinUI 3) ignores SetCursorPos() while dragging; real
    MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK events
    with LEFTDOWN held produce continuous ink strokes.
    """
    from tools.native_win32 import (
        MOUSEEVENTF_ABSOLUTE,
        MOUSEEVENTF_LEFTDOWN,
        MOUSEEVENTF_LEFTUP,
        MOUSEEVENTF_MOVE,
        MOUSEEVENTF_VIRTUALDESK,
        _mouse_input,
        _send_inputs,
        _to_abs_virtual,
        ensure_dpi_aware,
    )

    ensure_dpi_aware()
    abs_flags = MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK

    def _move_to(px: int, py: int) -> None:
        ax, ay = _to_abs_virtual(int(px), int(py))
        _send_inputs([_mouse_input(ax, ay, MOUSEEVENTF_MOVE | abs_flags)])

    def _btn(px: int, py: int, down: bool) -> None:
        ax, ay = _to_abs_virtual(int(px), int(py))
        flag = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
        _send_inputs([_mouse_input(ax, ay, flag | abs_flags)])

    drawn = 0
    for stroke in strokes:
        try:
            from tools.paint_mode import STOP_EVENT
            if STOP_EVENT.is_set():
                break
        except Exception:
            STOP_EVENT = None
        pts = _interpolate_stroke(stroke, max_step_px=8.0)
        if len(pts) < 2:
            continue
        x0, y0 = pts[0]
        _move_to(x0, y0)
        time.sleep(0.025)
        _btn(x0, y0, True)
        time.sleep(0.02)
        try:
            for px, py in pts[1:]:
                if STOP_EVENT is not None and STOP_EVENT.is_set():
                    break
                _move_to(px, py)
                time.sleep(0.006)
        finally:
            lx, ly = pts[-1]
            _btn(lx, ly, False)
        time.sleep(0.04)
        drawn += 1
    return drawn


_CACHED_PAINT_CLIENT: tuple[str, genai.Client] | None = None


def _get_paint_client(api_key: str) -> genai.Client:
    global _CACHED_PAINT_CLIENT
    if _CACHED_PAINT_CLIENT is not None and _CACHED_PAINT_CLIENT[0] == api_key:
        return _CACHED_PAINT_CLIENT[1]
    client = genai.Client(api_key=api_key, http_options={"timeout": 10000})
    _CACHED_PAINT_CLIENT = (api_key, client)
    return client


def _ask_compat_strokes(prompt: str) -> str:
    """Fast fallback to configured OpenAI-compatible provider (e.g. Groq) when Gemini returns 503/504."""
    try:
        import urllib.request

        cfg = ConfigManager().config.compat
        api_key = (cfg.api_key or "").strip()
        base_url = (cfg.base_url or "").strip().rstrip("/")
        models = [m.strip() for m in (cfg.model or "").split(",") if m.strip()]
        if not api_key or not base_url or not models:
            return ""
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        for model in models[:2]:
            try:
                body = json.dumps({
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                }).encode("utf-8")
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "User-Agent": "Hero/1.0",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return str(payload["choices"][0]["message"]["content"] or "")
            except Exception as exc:
                log.warning("draw_on_paint compat fallback failed on %s: %s", model, exc)
                continue
    except Exception:
        pass
    return ""


def _ask_ai_strokes(subject: str, canvas_rect: tuple[int, int, int, int], api_key: str, models: list[str]) -> list[list[tuple[int, int]]]:
    """Ask Gemini (with fast Groq/Compat fallback on 503/504) for normalized 0..1000 polyline strokes."""
    prompt = (
        f'Generate crisp, iconic, recognizable line-art strokes to draw the object/logo/image "{subject}" on a blank square canvas.\n'
        f"Use normalized 0..1000 coordinates inside 120..880 safe margin. Close loops by repeating the first point at the end.\n"
        f"Return ONLY valid JSON: {{\"strokes\": [[[x1,y1],[x2,y2],...], ...]}}.\n"
        f"Use 3 to 20 smooth strokes, 4 to 36 points per stroke. No text labels."
    )
    raw = ""
    if api_key:
        client = _get_paint_client(api_key)
        cfg = types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2)
        for model in models:
            try:
                resp = client.models.generate_content(model=model, contents=prompt, config=cfg)
                raw = resp.text or ""
                if raw:
                    break
            except Exception as exc:
                log.warning("draw_on_paint AI strokes failed on %s: %s", model, exc)
                continue
    if not raw:
        raw = _ask_compat_strokes(prompt)
    if not raw:
        return []
    try:
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        data = json.loads(m.group(0) if m else raw)
        left, top, right, bottom = canvas_rect
        cw = max(1, right - left)
        ch = max(1, bottom - top)
        side = min(cw, ch) * 0.85
        ox = left + (cw - side) / 2.0
        oy = top + (ch - side) / 2.0
        out: list[list[tuple[int, int]]] = []
        for st in data.get("strokes", [])[:12]:
            pts = []
            for pt in st:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    nx = max(0.0, min(1000.0, float(pt[0])))
                    ny = max(0.0, min(1000.0, float(pt[1])))
                    pts.append((int(round(ox + (nx / 1000.0) * side)), int(round(oy + (ny / 1000.0) * side))))
            if len(pts) >= 2:
                out.append(pts)
        return out
    except Exception:
        return []


async def draw_on_paint(
    context: ToolContext | None,
    subject: str,
    size: int = 300,
    *,
    _ensure_fn: Callable[[], tuple[int, tuple[int, int, int, int]]] | None = None,
    _draw_fn: Callable[[list[list[tuple[int, int]]]], int] | None = None,
) -> dict[str, Any]:
    """Open/focus Microsoft Paint and draw a shape, sketch, or AI-generated drawing."""
    clean = _clean_subject(subject)
    if not clean:
        return {"error": "Tell me what to draw on Paint, e.g. `draw a house on paint`."}

    ensure = _ensure_fn or _ensure_paint_ready
    draw = _draw_fn or _draw_strokes_win32

    try:
        hwnd, canvas_rect = await asyncio.to_thread(ensure)
    except Exception as exc:
        return {"error": str(exc), "verified": False, "final_reply": str(exc)}

    left, top, right, bottom = canvas_rect
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    max_fit = int(min(right - left, bottom - top) * 0.78)
    eff_size = max(80, min(int(size or 300), max(120, max_fit)))

    # If the user passed a local image file path, trace its edges directly onto Paint!
    strokes: list[list[tuple[int, int]]] | None = None
    source = "local"
    if re.search(r"\.(?:png|jpe?g|webp|bmp)$", subject.strip().strip('"\''), re.IGNORECASE):
        strokes = await asyncio.to_thread(trace_image_strokes, subject, canvas_rect)
        source = "image_trace"
    if not strokes:
        strokes = build_paint_strokes(clean, cx, cy, size=eff_size)
        source = "local"
    if not strokes:
        source = "ai"
        cm = getattr(context, "config_manager", None) if context is not None else None
        cfg = getattr(cm, "config", None) if cm is not None else ConfigManager().config
        models = [cfg.gemini.model] + [m for m in (cfg.gemini.fallback_models or []) if m and m != cfg.gemini.model]
        strokes = await asyncio.to_thread(_ask_ai_strokes, clean, canvas_rect, cfg.gemini.api_key, models)

    if not strokes:
        return {
            "error": f"Could not generate drawing strokes for '{clean}'.",
            "verified": False,
            "final_reply": f"I couldn't generate strokes for **{clean}** — try `house`, `star`, `heart`, `circle`, `sun`, `tree`, `car`, `flower`, or `stickman`.",
        }

    drawn = await asyncio.to_thread(draw, strokes)
    return {
        "subject": clean,
        "strokes": drawn,
        "source": source,
        "hwnd": hwnd,
        "verified": drawn > 0,
        "final_reply": f"Drew **{clean}** on Paint ({drawn} stroke(s), {'instant shape' if source == 'local' else 'AI sketch'}).",
    }
