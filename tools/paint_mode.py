"""Full Windows 11 Microsoft Paint Mode for Hero.

Implements all 10 Paint Mode capabilities (zero extra installs, zero prompts):
1. Color switching by scanning Paint's live top-ribbon RGB color palette
2. Tool switching (pencil, fill bucket, text, eraser, color picker, magnifier, brush size)
3. Auto-fill enclosed shapes with a chosen color
4. Canvas controls (clear, new, undo, redo, gridlines, rulers, fullscreen, zoom, shortcuts)
5. Write text on canvas via Paint's Text tool (A) + native Unicode SendInput
6. Multi-object scene composer (auto side-by-side non-overlapping layout)
7. Auto-save drawing to filename (Ctrl+S -> type name -> Enter)
8. Connected contour image tracing (pure Pillow edge chaining)
9. Reuses locked left-click SendInput engine (works on Paint or any canvas)
10. Mid-stroke abort via STOP_EVENT ("stop drawing" immediately releases left-click)
"""

from __future__ import annotations

import asyncio
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

from tools.paint_draw import (
    _clean_subject,
    _draw_strokes_win32,
    _ensure_paint_ready,
    _find_paint_hwnd,
    build_paint_strokes,
    draw_on_paint,
    paint_shortcuts_text,
)
from tools.tool_registry import ToolContext

# ---------------------------------------------------------------------------
# Shared Paint Mode State & Emergency Stop Event
# ---------------------------------------------------------------------------

_MODE_ACTIVE = False
_LAST_COLOR = "black"
_LAST_TOOL = "brush"
STOP_EVENT = threading.Event()


def is_paint_mode_active() -> bool:
    return _MODE_ACTIVE


def request_stop_drawing() -> None:
    STOP_EVENT.set()


# Standard Paint palette target RGBs (for dynamic swatch pixel matching)
_PALETTE_RGB: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "gray": (127, 127, 127),
    "grey": (127, 127, 127),
    "white": (255, 255, 255),
    "dark red": (136, 0, 21),
    "red": (237, 28, 36),
    "orange": (255, 127, 39),
    "yellow": (255, 242, 0),
    "green": (34, 177, 76),
    "cyan": (0, 162, 232),
    "turquoise": (0, 162, 232),
    "light blue": (0, 162, 232),
    "blue": (63, 72, 204),
    "indigo": (63, 72, 204),
    "purple": (163, 73, 164),
    "violet": (163, 73, 164),
    "pink": (255, 174, 201),
    "brown": (185, 122, 87),
    "gold": (255, 201, 14),
}

# Exact UIA names for Windows 11 Paint tools & fallback ratios measured on 1920x1020
_TOOL_UIA: dict[str, str] = {
    "pencil": "Pencil",
    "fill": "Fill",
    "bucket": "Fill",
    "text": "Text",
    "eraser": "Eraser",
    "picker": "Color picker",
    "eyedropper": "Color picker",
    "magnifier": "Magnifier",
    "zoom": "Magnifier",
    "brush": "Brushes",
}

_TOOL_FRAC: dict[str, tuple[float, float]] = {
    "pencil": (0.170, 0.108),
    "fill": (0.196, 0.108),
    "bucket": (0.196, 0.108),
    "text": (0.222, 0.108),
    "eraser": (0.170, 0.157),
    "picker": (0.196, 0.157),
    "eyedropper": (0.196, 0.157),
    "magnifier": (0.222, 0.157),
    "zoom": (0.222, 0.157),
    "brush": (0.2625, 0.131),
}

# Exact Windows 11 Paint UIA swatch names (prevents "blue" matching "Blue-gray")
_COLOR_UIA: dict[str, str] = {
    "black": "Black",
    "gray": "Gray-50%",
    "grey": "Gray-50%",
    "white": "White",
    "dark red": "Dark red",
    "red": "Red",
    "orange": "Orange",
    "yellow": "Yellow",
    "green": "Green",
    "cyan": "Turquoise",
    "turquoise": "Turquoise",
    "light blue": "Light turquoise",
    "blue": "Indigo",
    "indigo": "Indigo",
    "purple": "Purple",
    "violet": "Purple",
    "pink": "Rose",
    "brown": "Brown",
    "gold": "Gold",
}


def _find_color_swatch_xy(frame: tuple[int, int, int, int], target_rgb: tuple[int, int, int]) -> tuple[int, int] | None:
    """Scan Paint's top-right color palette band for the closest matching RGB swatch."""
    try:
        import mss
        from PIL import Image

        fx, fy, fw, fh = frame
        band = {
            "left": fx + int(fw * 0.49),
            "top": fy + int(fh * 0.085),
            "width": max(40, int(fw * 0.18)),
            "height": max(30, int(fh * 0.085)),
        }
        with mss.mss() as sct:
            shot = sct.grab(band)
            im = Image.frombytes("RGB", shot.size, shot.rgb)
        w, h = im.size
        px = im.load()
        tr, tg, tb = target_rgb
        best_dist = 1e9
        best_xy = None
        for y in range(2, h - 2, 2):
            for x in range(2, w - 2, 2):
                r, g, b = px[x, y]
                dist = (r - tr) ** 2 + (g - tg) ** 2 + (b - tb) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best_xy = (band["left"] + x, band["top"] + y)
        if best_xy is not None and best_dist < 65 ** 2:
            return best_xy
    except Exception:
        pass
    return None


def _select_color_sync(color: str) -> tuple[bool, str]:
    global _LAST_COLOR
    cname = (color or "").strip().lower()
    rgb = _PALETTE_RGB.get(cname)
    if rgb is None:
        return False, f"Unknown color `{cname}`. Try red, blue, green, yellow, orange, purple, pink, brown, cyan, black, white, or gray."
    from tools.native_win32 import get_visible_frame, send_click
    from tools.system_actions import uia_find_element

    hwnd, _ = _ensure_paint_ready()
    uia_name = _COLOR_UIA.get(cname, cname.title())
    hit = uia_find_element(uia_name, hwnd, 95)
    if hit is not None:
        cx, cy = int(hit["x"]), int(hit["y"])
        send_click(cx, cy, button="left", count=1, pin=True)
        _LAST_COLOR = cname
        return True, f"Switched Paint color to **{cname}** ({hit['label']}) at `({cx}, {cy})`."

    frame = get_visible_frame(hwnd)
    if frame is None:
        return False, "Could not read Paint window frame."
    xy = _find_color_swatch_xy(frame, rgb)
    if xy is None:
        return False, f"Could not locate the **{cname}** swatch on Paint's color bar."
    send_click(xy[0], xy[1], button="left", count=1, pin=True)
    _LAST_COLOR = cname
    return True, f"Switched Paint color to **{cname}** at `({xy[0]}, {xy[1]})`."


def _select_tool_sync(tool: str) -> tuple[bool, str]:
    global _LAST_TOOL
    tname = (tool or "").strip().lower().replace("paint ", "").replace(" tool", "")
    frac = _TOOL_FRAC.get(tname)
    if frac is None:
        return False, f"Unknown tool `{tname}`. Try pencil, brush, fill, text, eraser, picker, or magnifier."
    from tools.native_win32 import get_visible_frame, send_click
    from tools.system_actions import uia_find_element

    hwnd, _ = _ensure_paint_ready()
    uia_name = _TOOL_UIA.get(tname)
    if uia_name:
        hit = uia_find_element(uia_name, hwnd, 85)
        if hit is not None:
            tx, ty = int(hit["x"]), int(hit["y"])
            send_click(tx, ty, button="left", count=1, pin=True)
            _LAST_TOOL = tname
            return True, f"Selected Paint **{tname}** tool at `({tx}, {ty})`."

    frame = get_visible_frame(hwnd)
    if frame is None:
        return False, "Could not read Paint window frame."
    fx, fy, fw, fh = frame
    tx = fx + int(round(fw * frac[0]))
    ty = fy + int(round(fh * frac[1]))
    send_click(tx, ty, button="left", count=1, pin=True)
    _LAST_TOOL = tname
    return True, f"Selected Paint **{tname}** tool."


def _canvas_hotkey_sync(action: str) -> tuple[bool, str]:
    from tools.native_win32 import press_chord

    _ensure_paint_ready()
    mapping: dict[str, tuple[tuple[int, ...], str]] = {
        "clear": ((0x11, 0x41), "Cleared canvas"),     # Ctrl+A then Delete
        "undo": ((0x11, 0x5A), "Undid last stroke"),   # Ctrl+Z
        "redo": ((0x11, 0x59), "Redid last stroke"),   # Ctrl+Y
        "new": ((0x11, 0x4E), "Opened new canvas"),    # Ctrl+N
        "gridlines": ((0x11, 0x47), "Toggled gridlines"),
        "rulers": ((0x11, 0x52), "Toggled rulers"),
        "fullscreen": ((0x7A,), "Toggled full screen"),
        "zoom_in": ((0x11, 0x21), "Zoomed in"),
        "zoom_out": ((0x11, 0x22), "Zoomed out"),
        "bigger_brush": ((0x11, 0x6B), "Increased brush size"),
        "smaller_brush": ((0x11, 0x6D), "Decreased brush size"),
        "new_layer": ((0x11, 0x10, 0x4E), "Added new layer"),
        "crop": ((0x11, 0x10, 0x58), "Cropped selection"),
        "resize": ((0x11, 0x57), "Opened Resize and Skew"),
        "properties": ((0x11, 0x45), "Opened Image Properties"),
        "select_all": ((0x11, 0x41), "Selected all"),
        "copy": ((0x11, 0x43), "Copied selection"),
        "paste": ((0x11, 0x56), "Pasted from clipboard"),
        "cut": ((0x11, 0x58), "Cut selection"),
        "delete": ((0x2E,), "Deleted selection"),
    }
    entry = mapping.get(action)
    if entry is None:
        return False, f"Unknown canvas action `{action}`."
    keys, msg = entry
    press_chord(*keys)
    if action == "clear":
        time.sleep(0.08)
        press_chord(0x2E)  # Delete
    return True, msg + "."


def _write_text_sync(text: str) -> tuple[bool, str]:
    from tools.native_win32 import send_click, type_text_native

    msg = (text or "").strip()
    if not msg:
        return False, "Tell me what text to write on Paint."
    _, canvas_rect = _ensure_paint_ready()
    _select_tool_sync("text")
    time.sleep(0.15)
    left, top, right, bottom = canvas_rect
    cx = (left + right) // 2 - min(120, (right - left) // 6)
    cy = (top + bottom) // 2
    send_click(cx, cy, button="left", count=1, pin=True)
    time.sleep(0.2)
    type_text_native(msg)
    return True, f"Wrote **\"{msg}\"** on Paint."


def _save_drawing_sync(filename: str) -> tuple[bool, str]:
    from tools.native_win32 import press_chord, type_text_native

    name = (filename or "hero_drawing.png").strip().strip('"\'')
    if not re.search(r"\.(?:png|jpe?g|bmp|webp)$", name, re.IGNORECASE):
        name += ".png"
    _ensure_paint_ready()
    press_chord(0x11, 0x53)  # Ctrl+S
    time.sleep(0.75)
    type_text_native(name)
    time.sleep(0.15)
    press_chord(0x0D)  # Enter
    return True, f"Saved Paint drawing as **`{name}`**."


def trace_image_contours(image_path: str, canvas_rect: tuple[int, int, int, int], max_strokes: int = 40) -> list[list[tuple[int, int]]]:
    """Trace connected edge contours (pure Pillow, zero external installs)."""
    from PIL import Image, ImageFilter

    p = Path(image_path.strip().strip('"\''))
    if not p.is_file():
        return []
    try:
        with Image.open(p) as im:
            gray = im.convert("L")
            gray.thumbnail((120, 120), Image.Resampling.BILINEAR)
            edges = gray.filter(ImageFilter.FIND_EDGES)
            w, h = edges.size
            px = edges.load()
        edge_pts = {(x, y) for y in range(h) for x in range(w) if px[x, y] >= 60}
        if not edge_pts:
            return []

        left, top, right, bottom = canvas_rect
        cw, ch = max(1, right - left), max(1, bottom - top)
        scale = min((cw * 0.84) / max(1, w), (ch * 0.84) / max(1, h))
        ox = left + (cw - w * scale) / 2.0
        oy = top + (ch - h * scale) / 2.0

        visited: set[tuple[int, int]] = set()
        raw_chains: list[list[tuple[int, int]]] = []
        nbrs = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)]
        for start in sorted(edge_pts):
            if start in visited:
                continue
            chain = [start]
            visited.add(start)
            cur = start
            for _ in range(250):
                nxt = None
                for dx, dy in nbrs:
                    cand = (cur[0] + dx, cur[1] + dy)
                    if cand in edge_pts and cand not in visited:
                        nxt = cand
                        break
                if nxt is None:
                    break
                visited.add(nxt)
                chain.append(nxt)
                cur = nxt
            if len(chain) >= 6:
                raw_chains.append(chain)

        raw_chains.sort(key=len, reverse=True)
        strokes: list[list[tuple[int, int]]] = []
        for chain in raw_chains[:max_strokes]:
            sampled = chain[::2]
            if sampled[-1] != chain[-1]:
                sampled.append(chain[-1])
            pts = [(int(round(ox + x * scale)), int(round(oy + y * scale))) for (x, y) in sampled]
            if len(pts) >= 2:
                strokes.append(pts)
        return strokes
    except Exception:
        return []


def split_scene_objects(raw: str) -> list[str]:
    """Split multi-object requests like 'a house, a sun, and a tree' into clean subjects."""
    text = re.sub(r"^(?:draw|sketch|paint)\s+", "", (raw or "").strip(), flags=re.IGNORECASE)
    text = re.sub(r"\s+(?:on|in|inside)\s+(?:ms\s*)?paint(?:\s+app)?$", "", text, flags=re.IGNORECASE)
    parts = re.split(r"\s*(?:,|;|\band\s+then\b|\bthen\b|\band\b)\s*", text, flags=re.IGNORECASE)
    out = []
    for p in parts:
        c = _clean_subject(p)
        if c:
            out.append(c)
    return out[:6]


def compose_scene_slots(count: int, canvas_rect: tuple[int, int, int, int]) -> list[tuple[int, int, int]]:
    """Return non-overlapping (cx, cy, size) slots across the Paint canvas."""
    left, top, right, bottom = canvas_rect
    cw, ch = max(120, right - left), max(120, bottom - top)
    cols = min(3, max(1, count))
    rows = max(1, math.ceil(count / cols))
    cell_w = cw / cols
    cell_h = ch / rows
    size = max(90, int(min(cell_w, cell_h) * 0.72))
    slots: list[tuple[int, int, int]] = []
    for i in range(count):
        r, c = divmod(i, cols)
        cx = int(round(left + cell_w * (c + 0.5)))
        cy = int(round(top + cell_h * (r + 0.5)))
        slots.append((cx, cy, size))
    return slots


def match_paint_mode_command(text: str) -> dict[str, Any] | None:
    """Match Paint Mode commands (always for start/stop/stop-drawing, or any command while active)."""
    raw = (text or "").strip()
    low = raw.lower().rstrip(" .!?")
    if low in {"paint mode", "start paint mode", "open paint mode", "enter paint mode", "enable paint mode"}:
        return {"action": "start"}
    if low in {"exit paint mode", "stop paint mode", "close paint mode", "leave paint mode", "disable paint mode"}:
        return {"action": "stop"}
    if low in {"stop drawing", "halt drawing", "abort drawing", "cancel drawing"}:
        return {"action": "stop_drawing"}
    if low in {"paint mode status", "paint status"}:
        return {"action": "status"}
    if low in {"paint shortcuts", "show paint shortcuts", "paint hotkeys"}:
        return {"action": "shortcuts"}

    # Active-mode commands (or explicit Paint commands)
    if not _MODE_ACTIVE:
        return None

    m_col = re.fullmatch(r"(?:use|pick|select|switch\s+to|color)\s+(?:color\s+)?([a-z ]+)", low)
    if m_col and m_col[1].strip() in _PALETTE_RGB:
        return {"action": "color", "value": m_col[1].strip()}

    m_tool = re.fullmatch(r"(?:use|pick|select|switch\s+to)\s+(?:the\s+)?(pencil|brush|fill|bucket|fill\s+bucket|text|eraser|picker|eyedropper|magnifier)(?:\s+tool)?", low)
    if m_tool:
        t = "fill" if "fill" in m_tool[1] or "bucket" in m_tool[1] else m_tool[1]
        return {"action": "tool", "value": t}

    if low in {"clear", "clear canvas", "wipe canvas", "erase all"}:
        return {"action": "canvas", "value": "clear"}
    if low in {"undo", "undo that"}:
        return {"action": "canvas", "value": "undo"}
    if low in {"redo", "redo that"}:
        return {"action": "canvas", "value": "redo"}
    if low in {"new canvas", "new page", "blank canvas"}:
        return {"action": "canvas", "value": "new"}
    if low in {"grid", "gridlines", "toggle grid", "toggle gridlines"}:
        return {"action": "canvas", "value": "gridlines"}
    if low in {"ruler", "rulers", "toggle rulers"}:
        return {"action": "canvas", "value": "rulers"}
    if low in {"full screen", "fullscreen"}:
        return {"action": "canvas", "value": "fullscreen"}
    if low in {"zoom in"}:
        return {"action": "canvas", "value": "zoom_in"}
    if low in {"zoom out"}:
        return {"action": "canvas", "value": "zoom_out"}
    if low in {"bigger brush", "larger brush", "increase brush", "thicker brush"}:
        return {"action": "canvas", "value": "bigger_brush"}
    if low in {"smaller brush", "thinner brush", "decrease brush"}:
        return {"action": "canvas", "value": "smaller_brush"}
    if low in {"new layer", "add layer"}:
        return {"action": "canvas", "value": "new_layer"}
    if low in {"crop", "crop image", "crop selection"}:
        return {"action": "canvas", "value": "crop"}
    if low in {"resize", "resize canvas", "resize image"}:
        return {"action": "canvas", "value": "resize"}
    if low in {"properties", "image properties", "canvas size"}:
        return {"action": "canvas", "value": "properties"}
    if low in {"select all"}:
        return {"action": "canvas", "value": "select_all"}
    if low in {"copy", "copy canvas", "copy selection"}:
        return {"action": "canvas", "value": "copy"}
    if low in {"paste"}:
        return {"action": "canvas", "value": "paste"}
    if low in {"cut"}:
        return {"action": "canvas", "value": "cut"}
    if low in {"delete selection"}:
        return {"action": "canvas", "value": "delete"}
    if low in {"layers", "toggle layers", "show layers", "layers panel"}:
        return {"action": "uia_button", "value": "Layers"}
    if low in {"remove background", "remove bg", "cut out background"}:
        return {"action": "uia_button", "value": "Remove background"}
    if low in {"focus paint", "back to paint", "show paint"}:
        return {"action": "start"}

    m_shape = re.fullmatch(r"(?:vector\s+|native\s+)?shape\s+(.+)", low)
    if m_shape and m_shape[1].strip():
        return {"action": "shape", "value": m_shape[1].strip()}

    m_brush = re.fullmatch(r"(?:brush|use\s+brush|pick\s+brush|switch\s+to\s+brush)\s+(.+)", low)
    if m_brush and m_brush[1].strip():
        return {"action": "brush_type", "value": m_brush[1].strip()}

    m_rot = re.fullmatch(r"(rotate\s+(?:90|right|left|180)|flip\s+(?:horizontal|horizontally|vertical|vertically))", low)
    if m_rot:
        return {"action": "rotate", "value": m_rot[1].strip()}

    m_fill = re.fullmatch(r"fill(?:\s+with)?\s+([a-z ]+)", low)
    if m_fill and m_fill[1].strip() in _PALETTE_RGB:
        return {"action": "fill", "value": m_fill[1].strip()}

    m_write = re.fullmatch(r"(?:write|type|label)\s+(.+)", raw, flags=re.IGNORECASE)
    if m_write and m_write[1].strip():
        return {"action": "write", "value": m_write[1].strip()}

    m_save = re.fullmatch(r"save(?:\s+(?:this\s+)?drawing)?(?:\s+as)?\s+(.+)", raw, flags=re.IGNORECASE)
    if m_save and m_save[1].strip():
        return {"action": "save", "value": m_save[1].strip()}

    m_trace = re.fullmatch(r"trace(?:\s+image)?\s+(.+)", raw, flags=re.IGNORECASE)
    if m_trace and m_trace[1].strip():
        return {"action": "trace", "value": m_trace[1].strip()}

    m_draw = re.fullmatch(r"(?:draw|sketch|paint)\s+(.+)", raw, flags=re.IGNORECASE)
    if m_draw and m_draw[1].strip():
        return {"action": "draw", "value": m_draw[1].strip()}

    return None


_SIZE_MAP = {
    "tiny": 120,
    "mini": 130,
    "small": 180,
    "little": 180,
    "medium": 300,
    "normal": 300,
    "big": 420,
    "large": 420,
    "huge": 510,
    "giant": 530,
}

_POS_FRAC = {
    "top left": (0.24, 0.28),
    "top right": (0.76, 0.28),
    "bottom left": (0.24, 0.72),
    "bottom right": (0.76, 0.72),
    "left": (0.26, 0.50),
    "right": (0.74, 0.50),
    "top": (0.50, 0.28),
    "bottom": (0.50, 0.72),
    "center": (0.50, 0.50),
    "middle": (0.50, 0.50),
}


def parse_draw_modifiers(raw: str) -> dict[str, Any]:
    """Extract optional color, size, repeat count, position, and clean subject from a draw phrase."""
    text = (raw or "").strip()
    low = text.lower()
    low = re.sub(r"^(?:draw|sketch|paint)\s+", "", low).strip()

    # Position phrase
    position = "center"
    for pos_key in sorted(_POS_FRAC.keys(), key=len, reverse=True):
        pat = rf"\s+(?:at|on|in|to)\s+(?:the\s+)?{re.escape(pos_key)}$"
        if re.search(pat, low):
            position = pos_key
            low = re.sub(pat, "", low).strip()
            break

    # Repeat count ("draw 3 stars")
    count = 1
    m_cnt = re.match(r"^(?:a|an|the)?\s*(\d+)\s+(.+)$", low)
    if m_cnt:
        count = max(1, min(6, int(m_cnt[1])))
        low = m_cnt[2].strip()
        # Basic singularization for known plural shapes
        if low.endswith("ies") and len(low) > 4:
            low = low[:-3] + "y"
        elif low.endswith("es") and low[:-2] in {"box", "fish", "cross"}:
            low = low[:-2]
        elif low.endswith("s") and not low.endswith("ss") and len(low) > 3:
            low = low[:-1]

    # Leading articles stripped
    low = re.sub(r"^(?:a|an|the|some)\s+", "", low).strip()

    # Size modifier
    size = 300
    for sz_key, sz_val in _SIZE_MAP.items():
        m_sz = re.match(rf"^{sz_key}\s+(.+)$", low)
        if m_sz:
            size = sz_val
            low = m_sz[1].strip()
            break

    # Inline color word ("red heart", "yellow sun")
    color = ""
    for col_key in sorted(_PALETTE_RGB.keys(), key=len, reverse=True):
        m_c = re.match(rf"^{re.escape(col_key)}\s+(.+)$", low)
        if m_c:
            color = col_key
            low = m_c[1].strip()
            break

    return {
        "subject": _clean_subject(low) or low.strip(" .!?"),
        "color": color,
        "size": size,
        "count": count,
        "position": position,
    }


def _grab_canvas_rgb(canvas_rect: tuple[int, int, int, int]) -> bytes | None:
    try:
        import mss
        from PIL import Image
        import io

        left, top, right, bottom = canvas_rect
        with mss.mss() as sct:
            shot = sct.grab({"left": left, "top": top, "width": max(10, right - left), "height": max(10, bottom - top)})
            im = Image.frombytes("RGB", shot.size, shot.rgb)
        buf = io.BytesIO()
        im.resize((160, 90), Image.Resampling.BILINEAR).save(buf, format="JPEG", quality=80)
        return buf.getvalue()
    except Exception:
        return None


def _canvas_diff_pct(before: bytes | None, after: bytes | None) -> float:
    if not before or not after:
        return 0.0
    try:
        import io
        from PIL import Image, ImageChops

        with Image.open(io.BytesIO(before)) as a, Image.open(io.BytesIO(after)) as b:
            diff = ImageChops.difference(a.convert("L"), b.convert("L"))
            px = list(diff.get_flattened_data()) if hasattr(diff, "get_flattened_data") else list(diff.getdata())
            return round((sum(1 for v in px if v >= 12) * 100.0) / max(1, len(px)), 2)
    except Exception:
        return 0.0


def _draw_rainbow_sync(canvas_rect: tuple[int, int, int, int], size: int) -> tuple[int, float]:
    left, top, right, bottom = canvas_rect
    cx = (left + right) // 2
    cy = bottom - int((bottom - top) * 0.18)
    max_r = min(int((right - left) * 0.42), int((bottom - top) * 0.62), max(140, size))
    colors = ["red", "orange", "yellow", "green", "blue", "purple"]
    before = _grab_canvas_rgb(canvas_rect)
    total = 0
    for i, cname in enumerate(colors):
        _select_color_sync(cname)
        rr = max_r - i * max(12, int(max_r * 0.1))
        arc = [
            (int(round(cx + rr * math.cos(math.radians(a)))), int(round(cy + rr * math.sin(math.radians(a)))))
            for a in range(180, 361, 8)
        ]
        total += _draw_strokes_win32([arc])
        if STOP_EVENT.is_set():
            break
    after = _grab_canvas_rgb(canvas_rect)
    return total, _canvas_diff_pct(before, after)


async def paint_mode(
    context: ToolContext | None,
    action: str = "start",
    value: str = "",
) -> dict[str, Any]:
    """Run full interactive Microsoft Paint Mode (start/stop/status/color/tool/canvas/fill/write/save/trace/draw)."""
    global _MODE_ACTIVE, _LAST_TOOL
    act = (action or "start").strip().lower()

    if act == "stop_drawing":
        request_stop_drawing()
        return {"stopped": True, "verified": True, "final_reply": "Stopped drawing immediately and released left-click."}

    if act == "stop":
        _MODE_ACTIVE = False
        request_stop_drawing()
        return {"active": False, "verified": True, "final_reply": "Paint Mode **OFF**."}

    if act == "status":
        return {
            "active": _MODE_ACTIVE,
            "color": _LAST_COLOR,
            "tool": _LAST_TOOL,
            "verified": True,
            "final_reply": f"Paint Mode is **{'ON' if _MODE_ACTIVE else 'OFF'}** · Color: **{_LAST_COLOR}** · Tool: **{_LAST_TOOL}**.",
        }

    if act == "shortcuts":
        return {"verified": True, "final_reply": paint_shortcuts_text()}

    if act == "start":
        _MODE_ACTIVE = True
        STOP_EVENT.clear()
        try:
            await asyncio.to_thread(_ensure_paint_ready)
        except Exception as exc:
            return {"active": True, "error": str(exc), "final_reply": f"Paint Mode **ON**, but couldn't launch Paint: {exc}"}
        return {
            "active": True,
            "verified": True,
            "final_reply": (
                "**Paint Mode ON 🎨** — Paint is focused and ready.\n"
                "- **Draw:** `draw a house`, `draw a nike logo`, `draw a house, a sun, and a tree`\n"
                "- **Colors & Tools:** `use red`, `use blue`, `use pencil`, `use fill bucket`, `use eraser`, `bigger brush`\n"
                "- **Canvas:** `write Hello`, `fill yellow`, `clear canvas`, `undo`, `save drawing as art.png`, `trace <image_path>`\n"
                "- **Control:** `paint shortcuts`, `stop drawing`, or **`exit paint mode`**"
            ),
        }

    STOP_EVENT.clear()
    if act == "color":
        ok, msg = await asyncio.to_thread(_select_color_sync, value)
        return {"ok": ok, "verified": ok, "final_reply": msg}

    if act == "tool":
        ok, msg = await asyncio.to_thread(_select_tool_sync, value)
        return {"ok": ok, "verified": ok, "final_reply": msg}

    if act == "canvas":
        ok, msg = await asyncio.to_thread(_canvas_hotkey_sync, value)
        return {"ok": ok, "verified": ok, "final_reply": msg}

    if act == "uia_button":
        from tools.native_win32 import send_click
        from tools.system_actions import uia_find_element

        hwnd, _ = await asyncio.to_thread(_ensure_paint_ready)
        hit = await asyncio.to_thread(uia_find_element, value, hwnd, 75)
        if hit is None:
            return {"ok": False, "verified": False, "final_reply": f"Could not find Paint button **`{value}`**."}
        await asyncio.to_thread(send_click, int(hit["x"]), int(hit["y"]), "left", 1, (), hwnd, True)
        return {"ok": True, "verified": True, "final_reply": f"Clicked Paint **`{hit['label']}`** button."}

    if act == "shape":
        from tools.native_win32 import send_click
        from tools.system_actions import uia_find_element

        shape_map = {
            "line": "Line", "curve": "Curve", "oval": "Oval", "circle": "Oval",
            "rectangle": "Rectangle", "square": "Rectangle",
            "rounded rectangle": "Rounded rectangle", "polygon": "Polygon",
            "triangle": "Triangle", "right triangle": "Right triangle",
            "diamond": "Diamond", "pentagon": "Pentagon", "hexagon": "Hexagon",
            "arrow": "Right arrow", "right arrow": "Right arrow", "left arrow": "Left arrow",
            "up arrow": "Up arrow", "down arrow": "Down arrow",
            "star": "Five-point star", "heart": "Heart", "lightning": "Lightning",
            "cloud": "Cloud callout", "callout": "Rounded rectangular callout",
        }
        sname = shape_map.get(value.strip().lower(), value.strip().title())
        hwnd, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
        hit = await asyncio.to_thread(uia_find_element, sname, hwnd, 80)
        if hit is None:
            return {"ok": False, "verified": False, "final_reply": f"Could not find vector shape **`{sname}`** in Paint's Shapes gallery."}
        await asyncio.to_thread(send_click, int(hit["x"]), int(hit["y"]), "left", 1, (), hwnd, True)
        await asyncio.sleep(0.15)
        # Drag cleanly across center of Paint's canvas to place the vector shape
        left, top, right, bottom = canvas_rect
        cx, cy = (left + right) // 2, (top + bottom) // 2
        sz = min(220, int(min(right - left, bottom - top) * 0.36))
        await asyncio.to_thread(_draw_strokes_win32, [[(cx - sz, cy - sz), (cx + sz, cy + sz)]])
        _LAST_TOOL = "shape"
        return {"ok": True, "verified": True, "final_reply": f"Drew vector shape **`{hit['label']}`** on Paint canvas."}

    if act == "brush_type":
        from tools.native_win32 import send_click
        from tools.system_actions import uia_find_element

        brush_map = {
            "brush": "Brush", "calligraphy": "Calligraphy brush",
            "calligraphy pen": "Calligraphy pen", "airbrush": "Airbrush",
            "oil": "Oil brush", "oil brush": "Oil brush",
            "crayon": "Crayon", "marker": "Marker",
            "natural pencil": "Natural pencil", "pencil": "Natural pencil",
            "watercolor": "Watercolor brush",
        }
        bname = brush_map.get(value.strip().lower(), value.strip().title())
        hwnd, _ = await asyncio.to_thread(_ensure_paint_ready)
        dd = await asyncio.to_thread(uia_find_element, "Brushes", hwnd, 80)
        if dd is not None:
            await asyncio.to_thread(send_click, int(dd["x"]), int(dd["y"]), "left", 1, (), hwnd, True)
            await asyncio.sleep(0.2)
        item = await asyncio.to_thread(uia_find_element, bname, hwnd, 75)
        if item is None:
            return {"ok": False, "verified": False, "final_reply": f"Opened Brushes menu, but couldn't find **`{bname}`**."}
        await asyncio.to_thread(send_click, int(item["x"]), int(item["y"]), "left", 1, (), hwnd, True)
        _LAST_TOOL = "brush"
        return {"ok": True, "verified": True, "final_reply": f"Switched brush subtype to **`{item['label']}`**."}

    if act == "rotate":
        from tools.native_win32 import send_click
        from tools.system_actions import uia_find_element

        rot_map = {
            "rotate 90": "Rotate right 90°", "rotate right": "Rotate right 90°",
            "rotate left": "Rotate left 90°", "rotate 180": "Rotate 180°",
            "flip horizontal": "Flip horizontal", "flip horizontally": "Flip horizontal",
            "flip vertical": "Flip vertical", "flip vertically": "Flip vertical",
        }
        rname = rot_map.get(value.strip().lower(), value.strip().title())
        hwnd, _ = await asyncio.to_thread(_ensure_paint_ready)
        btn = await asyncio.to_thread(uia_find_element, "Rotate", hwnd, 75)
        if btn is not None:
            await asyncio.to_thread(send_click, int(btn["x"]), int(btn["y"]), "left", 1, (), hwnd, True)
            await asyncio.sleep(0.2)
        opt = await asyncio.to_thread(uia_find_element, rname, hwnd, 70)
        if opt is None:
            return {"ok": False, "verified": False, "final_reply": f"Opened Rotate menu, but couldn't find **`{rname}`**."}
        await asyncio.to_thread(send_click, int(opt["x"]), int(opt["y"]), "left", 1, (), hwnd, True)
        return {"ok": True, "verified": True, "final_reply": f"Applied **`{opt['label']}`**."}

    if act == "fill":
        from tools.native_win32 import send_click
        from tools.system_actions import uia_find_element

        cname = (value or "").strip().lower()
        rgb = _PALETTE_RGB.get(cname)
        if rgb is None:
            return {"ok": False, "verified": False, "final_reply": f"Unknown color `{cname}`."}

        hwnd, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
        before = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)

        # 1. Select color swatch (single focus, UIA-exact)
        ok_c, msg_c = await asyncio.to_thread(_select_color_sync, cname)
        if not ok_c:
            return {"ok": False, "verified": False, "final_reply": msg_c}
        await asyncio.sleep(0.12)

        # 2. Select Fill bucket tool (UIA-exact)
        hit_fill = await asyncio.to_thread(uia_find_element, "Fill", hwnd, 85)
        if hit_fill is not None:
            await asyncio.to_thread(send_click, int(hit_fill["x"]), int(hit_fill["y"]), "left", 1, (), hwnd, True)
        else:
            ok_t, msg_t = await asyncio.to_thread(_select_tool_sync, "fill")
            if not ok_t:
                return {"ok": False, "verified": False, "final_reply": msg_t}
        await asyncio.sleep(0.16)

        # 3. Click canvas center (with small nudge retries if center sits on a drawn outline)
        cx = (canvas_rect[0] + canvas_rect[2]) // 2
        cy = (canvas_rect[1] + canvas_rect[3]) // 2
        offsets = [(0, 0), (14, 14), (-18, -14)]
        diff_pct = 0.0
        for dx, dy in offsets:
            await asyncio.to_thread(send_click, cx + dx, cy + dy, "left", 1, (), hwnd, True)
            await asyncio.sleep(0.24)
            after = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
            diff_pct = _canvas_diff_pct(before, after)
            if diff_pct >= 0.4:
                break

        # 4. Auto-switch back to pencil so the next draw never splatters with Fill Bucket
        hit_pen = await asyncio.to_thread(uia_find_element, "Pencil", hwnd, 85)
        if hit_pen is not None:
            await asyncio.to_thread(send_click, int(hit_pen["x"]), int(hit_pen["y"]), "left", 1, (), hwnd, True)
            _LAST_TOOL = "pencil"
        else:
            await asyncio.to_thread(_select_tool_sync, "pencil")

        ok = diff_pct >= 0.4
        return {
            "ok": True,
            "verified": ok,
            "diff_pct": diff_pct,
            "final_reply": (
                f"Filled with **{cname}** ({diff_pct}% canvas changed) and switched back to **pencil**."
                if ok
                else f"Clicked Fill (**{cname}**) at canvas center, but no visible change ({diff_pct}%). Make sure the area is inside a closed shape or try another spot."
            ),
        }

    if act == "write":
        ok, msg = await asyncio.to_thread(_write_text_sync, value)
        if ok:
            await asyncio.sleep(0.08)
            await asyncio.to_thread(_select_tool_sync, "pencil")
            msg = msg.rstrip(".") + " and switched back to **pencil**."
        return {"ok": ok, "verified": ok, "final_reply": msg}

    if act == "save":
        ok, msg = await asyncio.to_thread(_save_drawing_sync, value)
        return {"ok": ok, "verified": ok, "final_reply": msg}

    if act == "trace":
        _, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
        strokes = await asyncio.to_thread(trace_image_contours, value, canvas_rect)
        if not strokes:
            return {"ok": False, "verified": False, "final_reply": f"Could not trace contours from `{value}`."}
        drawn = await asyncio.to_thread(_draw_strokes_win32, strokes)
        return {"ok": True, "strokes": drawn, "verified": drawn > 0, "final_reply": f"Traced **{drawn} contour stroke(s)** from `{value}` onto Paint."}

    if act == "draw":
        # CRITICAL: Always ensure Paint is on the pen (pencil) before drawing!
        if _LAST_TOOL not in {"pencil", "brush"}:
            await asyncio.to_thread(_select_tool_sync, "pencil")
            await asyncio.sleep(0.12)

        mods = parse_draw_modifiers(value)
        subj = mods["subject"]
        color = mods["color"]
        size = mods["size"]
        count = mods["count"]
        pos = mods["position"]

        # Special multi-color rainbow arc
        if subj in {"rainbow", "a rainbow"}:
            _, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
            drawn, diff_pct = await asyncio.to_thread(_draw_rainbow_sync, canvas_rect, size)
            return {
                "subject": "rainbow",
                "strokes": drawn,
                "diff_pct": diff_pct,
                "verified": drawn > 0,
                "final_reply": f"Drew a 6-color **rainbow** ({drawn} arcs, verified {diff_pct}% ink).",
            }

        # Multi-object scene composer (comma/'and' separated)
        objects = split_scene_objects(value) if (count == 1 and re.search(r",|\band\b|\bthen\b|;", value, re.IGNORECASE)) else []
        if len(objects) >= 2:
            _, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
            before = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
            slots = compose_scene_slots(len(objects), canvas_rect)
            total_drawn = 0
            for obj, (cx, cy, sz) in zip(objects, slots):
                om = parse_draw_modifiers(obj)
                if om["color"]:
                    await asyncio.to_thread(_select_color_sync, om["color"])
                part = build_paint_strokes(om["subject"], cx, cy, size=sz)
                if part:
                    total_drawn += await asyncio.to_thread(_draw_strokes_win32, part)
                if STOP_EVENT.is_set():
                    break
            after = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
            diff_pct = _canvas_diff_pct(before, after)
            return {
                "objects": objects,
                "strokes": total_drawn,
                "diff_pct": diff_pct,
                "verified": total_drawn > 0,
                "final_reply": f"Composed scene with **{', '.join(objects)}** ({total_drawn} strokes, {diff_pct}% ink).",
            }

        # Apply optional inline color before drawing
        if color:
            await asyncio.to_thread(_select_color_sync, color)

        # Multi-copy layout ("draw 3 stars") or positioned single draw ("draw a red heart top right")
        if count >= 2 or pos != "center":
            _, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
            before = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
            left, top, right, bottom = canvas_rect
            if count >= 2:
                slots = compose_scene_slots(count, canvas_rect)
            else:
                fx, fy = _POS_FRAC.get(pos, (0.5, 0.5))
                px = int(round(left + (right - left) * fx))
                py = int(round(top + (bottom - top) * fy))
                slots = [(px, py, min(size, int(min(right - left, bottom - top) * 0.42)))]
            all_strokes: list[list[tuple[int, int]]] = []
            for cx, cy, sz in slots:
                part = build_paint_strokes(subj, cx, cy, size=min(sz, size))
                if part:
                    all_strokes.extend(part)
            if all_strokes:
                drawn = await asyncio.to_thread(_draw_strokes_win32, all_strokes)
                after = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
                diff_pct = _canvas_diff_pct(before, after)
                c_lbl = f"{color} " if color else ""
                n_lbl = f"{count}x " if count >= 2 else ""
                return {
                    "subject": subj,
                    "strokes": drawn,
                    "diff_pct": diff_pct,
                    "verified": drawn > 0,
                    "final_reply": f"Drew **{n_lbl}{c_lbl}{subj}** at **{pos}** ({drawn} strokes, {diff_pct}% ink).",
                }

        # Default single draw (supports local shapes, logos, image trace, & AI fallback)
        _, canvas_rect = await asyncio.to_thread(_ensure_paint_ready)
        before = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
        res = await draw_on_paint(context, subj, size=size)
        after = await asyncio.to_thread(_grab_canvas_rgb, canvas_rect)
        diff_pct = _canvas_diff_pct(before, after)
        res["diff_pct"] = diff_pct
        if color:
            res["color"] = color
            res["final_reply"] = res.get("final_reply", "").replace(f"**{subj}**", f"**{color} {subj}**")
        if res.get("verified"):
            res["final_reply"] = res.get("final_reply", "").rstrip(".") + f" ({diff_pct}% ink verified)."
        return res

    return {"error": f"Unknown Paint Mode action '{act}'."}
