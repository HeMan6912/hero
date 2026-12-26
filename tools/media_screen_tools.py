"""Screen recording, color picking, media conversion, QR code, and screen translation tools."""

from __future__ import annotations

import asyncio
from datetime import datetime
import io
import logging
import math
import os
from pathlib import Path
import threading
import time

import mss
import numpy as np
from PIL import Image
import pyperclip
import win32gui

from tools.tool_registry import ToolContext
from tools.vision_tools import capture_full_screen, discard_capture, ocr_image

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code Encoder (Byte Mode, ECC Level M, V1-V6)
# ---------------------------------------------------------------------------
# (version, total_data_bytes, ecc_per_block, g1_blocks, g1_data, g2_blocks, g2_data, alignment_centers)
_QR_SPECS = [
    (1, 16, 10, 1, 16, 0, 0, ()),
    (2, 28, 16, 1, 28, 0, 0, (6, 18)),
    (3, 44, 26, 1, 44, 0, 0, (6, 22)),
    (4, 64, 18, 2, 32, 0, 0, (6, 26)),
    (5, 86, 24, 2, 43, 0, 0, (6, 30)),
    (6, 108, 16, 4, 27, 0, 0, (6, 34)),
    (8, 152, 22, 2, 38, 2, 39, (6, 24, 42)),
    (10, 213, 26, 4, 43, 1, 44, (6, 28, 50)),
]

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator(ecc_len)
    res = list(data) + [0] * ecc_len
    for i in range(len(data)):
        factor = res[i]
        if factor != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], factor)
    return res[len(data):]


def _bch_format(data_bits_5: int) -> int:
    d = data_bits_5 << 10
    g = 0x537
    for i in range(4, -1, -1):
        if d & (1 << (i + 10)):
            d ^= g << i
    return ((data_bits_5 << 10) | d) ^ 0x5412


def _bch_version(ver: int) -> int:
    d = ver << 12
    g = 0x1F25
    for i in range(5, -1, -1):
        if d & (1 << (i + 12)):
            d ^= g << i
    return (ver << 12) | d


def encode_qr_matrix(text: str) -> list[list[bool]]:
    """Encode UTF-8 text into a boolean QR code matrix (no external libraries)."""
    payload = text.encode("utf-8")
    spec = None
    for candidate in _QR_SPECS:
        # 4-bit mode + 8-bit length (for V1-V9) or 16-bit (for V10) -> max bytes
        hdr_bytes = 2 if candidate[0] <= 9 else 3
        if len(payload) + hdr_bytes <= candidate[1]:
            spec = candidate
            break
    if spec is None:
        raise ValueError("Text too long for offline QR encoder (max ~210 UTF-8 bytes).")

    ver, total_data, ecc_len, g1_blk, g1_len, g2_blk, g2_len, align = spec
    size = ver * 4 + 17

    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8 if ver <= 9 else 16)
    for b in payload:
        push(b, 8)
    cap_bits = total_data * 8
    push(0, min(4, cap_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)
    pad = (0xEC, 0x11)
    p_idx = 0
    while len(bits) < cap_bits:
        push(pad[p_idx % 2], 8)
        p_idx += 1

    data_bytes = [
        sum(bits[i + b] << (7 - b) for b in range(8))
        for i in range(0, len(bits), 8)
    ]

    blocks: list[list[int]] = []
    eccs: list[list[int]] = []
    offset = 0
    for count, length in ((g1_blk, g1_len), (g2_blk, g2_len)):
        for _ in range(count):
            blk = data_bytes[offset : offset + length]
            offset += length
            blocks.append(blk)
            eccs.append(_rs_remainder(blk, ecc_len))

    final_bytes: list[int] = []
    max_data_len = max(len(b) for b in blocks)
    for i in range(max_data_len):
        for b in blocks:
            if i < len(b):
                final_bytes.append(b[i])
    for i in range(ecc_len):
        for e in eccs:
            final_bytes.append(e[i])

    stream_bits: list[int] = []
    for byte in final_bytes:
        for shift in range(7, -1, -1):
            stream_bits.append((byte >> shift) & 1)

    mat: list[list[bool | None]] = [[None] * size for _ in range(size)]
    func: list[list[bool]] = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            mat[r][c] = val
            func[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = top + r, left + c
                if not (0 <= rr < size and 0 <= cc < size):
                    continue
                on = (
                    0 <= r <= 6
                    and 0 <= c <= 6
                    and (r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4))
                )
                set_func(rr, cc, on)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    if align:
        for ar in align:
            for ac in align:
                if func[ar][ac]:
                    continue
                for r in range(-2, 3):
                    for c in range(-2, 3):
                        set_func(ar + r, ac + c, abs(r) == 2 or abs(c) == 2 or (r == 0 and c == 0))

    for i in range(8, size - 8):
        val = i % 2 == 0
        if not func[6][i]:
            set_func(6, i, val)
        if not func[i][6]:
            set_func(i, 6, val)

    set_func(size - 8, 8, True)  # Dark module

    # Reserve format & version cells
    for i in range(9):
        if not func[8][i]:
            set_func(8, i, False)
        if not func[i][8]:
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
    for i in range(7):
        set_func(size - 1 - i, 8, False)
    if ver >= 7:
        v_bits = _bch_version(ver)
        for i in range(18):
            bit = bool((v_bits >> i) & 1)
            set_func(i // 3, size - 11 + (i % 3), bit)
            set_func(size - 11 + (i % 3), i // 3, bit)

    # Zigzag data placement
    bit_idx = 0
    col = size - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                cc = col + dc
                if not func[r][cc]:
                    val = bool(stream_bits[bit_idx]) if bit_idx < len(stream_bits) else False
                    mat[r][cc] = val
                    bit_idx += 1
        up = not up
        col -= 2

    def apply_mask(mask_id: int) -> list[list[bool]]:
        grid = [[bool(mat[r][c]) for c in range(size)] for r in range(size)]
        for r in range(size):
            for c in range(size):
                if func[r][c]:
                    continue
                invert = (
                    (r + c) % 2 == 0 if mask_id == 0 else
                    r % 2 == 0 if mask_id == 1 else
                    c % 3 == 0 if mask_id == 2 else
                    (r + c) % 3 == 0 if mask_id == 3 else
                    ((r // 2) + (c // 3)) % 2 == 0 if mask_id == 4 else
                    ((r * c) % 2 + (r * c) % 3) == 0 if mask_id == 5 else
                    (((r * c) % 2 + (r * c) % 3) % 2) == 0 if mask_id == 6 else
                    (((r + c) % 2 + (r * c) % 3) % 2) == 0
                )
                if invert:
                    grid[r][c] = not grid[r][c]
        fmt = _bch_format((0b00 << 3) | mask_id)  # ECC Level M = 00
        for i in range(15):
            bit = bool((fmt >> i) & 1)
            if i < 6:
                grid[8][i] = bit
            elif i < 8:
                grid[8][i + 1] = bit
            else:
                grid[14 - i][8] = bit
            if i < 7:
                grid[size - 1 - i][8] = bit
            else:
                grid[8][size - 15 + i] = bit
        return grid

    def penalty(grid: list[list[bool]]) -> int:
        score = 0
        for line in grid + [[grid[r][c] for r in range(size)] for c in range(size)]:
            run = 1
            for i in range(1, size):
                if line[i] == line[i - 1]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        dark = sum(1 for r in grid for v in r if v)
        score += abs((dark * 100) // (size * size) - 50) // 5 * 10
        return score

    best_grid = min((apply_mask(m) for m in range(8)), key=penalty)
    return best_grid


def render_qr_png(text: str, out_path: Path, box_size: int = 10, border: int = 4) -> Path:
    matrix = encode_qr_matrix(text)
    dim = len(matrix)
    img_px = (dim + 2 * border) * box_size
    img = Image.new("RGB", (img_px, img_px), "white")
    px = img.load()
    for r, row in enumerate(matrix):
        for c, on in enumerate(row):
            if on:
                x0 = (c + border) * box_size
                y0 = (r + border) * box_size
                for yy in range(y0, y0 + box_size):
                    for xx in range(x0, x0 + box_size):
                        px[xx, yy] = (0, 0, 0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


# ---------------------------------------------------------------------------
# Screen Recorder (MP4 via PyAV + mss, or GIF via Pillow)
# ---------------------------------------------------------------------------
class _ScreenRecorder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._active = False
        self._path: Path | None = None
        self._started_at = 0.0
        self._frames = 0
        self._error: str | None = None

    def status(self) -> dict:
        with self._lock:
            return {
                "recording": self._active,
                "path": str(self._path) if self._path else None,
                "elapsed_seconds": round(max(0.0, time.monotonic() - self._started_at), 1) if self._active else 0.0,
                "frames": self._frames,
                "error": self._error,
            }

    def start(self, out_path: Path, fps: int = 12, duration_seconds: float = 0.0, fmt: str = "mp4") -> dict:
        with self._lock:
            if self._active:
                return {"error": f"Already recording to {self._path}. Say 'stop recording' first."}
            self._stop_event.clear()
            self._active = True
            self._path = out_path
            self._started_at = time.monotonic()
            self._frames = 0
            self._error = None

        self._thread = threading.Thread(
            target=self._record_loop,
            args=(out_path, max(2, min(30, int(fps))), max(0.0, float(duration_seconds)), fmt.lower()),
            daemon=True,
        )
        self._thread.start()
        return {"started": True, "path": str(out_path)}

    def stop(self) -> dict:
        thread = self._thread
        if not self._active and thread is None:
            return {"error": "No screen recording is currently active."}
        self._stop_event.set()
        if thread is not None:
            thread.join(timeout=10.0)
        with self._lock:
            path = self._path
            frames = self._frames
            err = self._error
            elapsed = round(max(0.0, time.monotonic() - self._started_at), 1)
            self._active = False
            self._thread = None
        if err:
            return {"error": err}
        size_kb = round(path.stat().st_size / 1024.0, 1) if path and path.exists() else 0.0
        return {
            "path": str(path) if path else "",
            "frames": frames,
            "duration_seconds": elapsed,
            "size_kb": size_kb,
            "verified": bool(path and path.exists()),
        }

    def _record_loop(self, out_path: Path, fps: int, duration_seconds: float, fmt: str) -> None:
        container = None
        gif_frames: list[Image.Image] = []
        interval = 1.0 / max(1, fps)
        deadline = (time.monotonic() + duration_seconds) if duration_seconds > 0 else None
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                width = int(mon["width"]) - (int(mon["width"]) % 2)
                height = int(mon["height"]) - (int(mon["height"]) % 2)
                stream = None
                if fmt != "gif":
                    import av

                    container = av.open(str(out_path), mode="w")
                    try:
                        stream = container.add_stream("libx264", rate=fps)
                        stream.options = {"preset": "ultrafast", "crf": "26"}
                    except Exception:
                        stream = container.add_stream("mpeg4", rate=fps)
                    stream.width = width
                    stream.height = height
                    stream.pix_fmt = "yuv420p"

                next_tick = time.monotonic()
                while not self._stop_event.is_set():
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    grab = sct.grab(mon)
                    arr = np.frombuffer(grab.bgra, dtype=np.uint8).reshape(grab.height, grab.width, 4)
                    rgb = arr[:height, :width, 2::-1]  # BGRA -> RGB even dimensions
                    if fmt == "gif":
                        im = Image.fromarray(rgb, mode="RGB")
                        if width > 960:
                            im.thumbnail((960, 540), Image.Resampling.BILINEAR)
                        gif_frames.append(im)
                    else:
                        import av

                        frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb), format="rgb24")
                        for packet in stream.encode(frame):
                            container.mux(packet)
                    with self._lock:
                        self._frames += 1
                    next_tick += interval
                    delay = next_tick - time.monotonic()
                    if delay > 0:
                        self._stop_event.wait(delay)
                    else:
                        next_tick = time.monotonic()

                if fmt == "gif":
                    if gif_frames:
                        gif_frames[0].save(
                            out_path,
                            save_all=True,
                            append_images=gif_frames[1:],
                            duration=int(1000 / max(1, fps)),
                            loop=0,
                            optimize=True,
                        )
                elif container is not None and stream is not None:
                    for packet in stream.encode():
                        container.mux(packet)
        except Exception as exc:
            log.warning("Screen recording failed: %s", exc, exc_info=True)
            with self._lock:
                self._error = f"Screen recording failed: {exc}"
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
            with self._lock:
                self._active = False


_RECORDER = _ScreenRecorder()


def _recordings_dir() -> Path:
    for p in (
        Path.home() / "OneDrive" / "Videos" / "Screen Recordings",
        Path.home() / "Videos" / "Screen Recordings",
        Path.home() / "Videos",
    ):
        if p.parent.exists():
            return p
    return Path.home() / ".hero" / "recordings"


async def record_screen(
    context: ToolContext,
    action: str = "start",
    duration_seconds: float = 0.0,
    fps: int = 12,
    format: str = "mp4",
) -> dict:
    """Start, stop, check status of, or capture a timed screen recording (.mp4 or .gif)."""
    act = (action or "start").strip().lower()
    if act == "status":
        st = _RECORDER.status()
        reply = (
            f"Recording active ({st['elapsed_seconds']}s, {st['frames']} frames) -> {st['path']}."
            if st["recording"]
            else "No screen recording is currently active."
        )
        return {**st, "verified": True, "final_reply": reply}

    if act == "stop":
        res = await asyncio.to_thread(_RECORDER.stop)
        if "error" in res:
            return {"error": res["error"], "verified": False, "final_reply": res["error"]}
        return {
            **res,
            "final_reply": f"Saved screen recording ({res['duration_seconds']}s, {res['size_kb']} KB) to {res['path']}.",
        }

    if act in {"start", "record"}:
        fmt = "gif" if str(format).strip().lower() == "gif" else "mp4"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = _recordings_dir() / f"hero_rec_{stamp}.{fmt}"
        dur = max(0.0, min(300.0, float(duration_seconds or 0.0)))
        started = _RECORDER.start(out_path, fps=fps, duration_seconds=dur, fmt=fmt)
        if "error" in started:
            return {"error": started["error"], "verified": False, "final_reply": started["error"]}
        if dur > 0 and dur <= 12.0:
            await asyncio.sleep(dur + 0.35)
            res = await asyncio.to_thread(_RECORDER.stop)
            if "error" in res:
                return {"error": res["error"], "verified": False, "final_reply": res["error"]}
            return {
                **res,
                "final_reply": f"Recorded {dur:.0f}s screen clip ({res['size_kb']} KB) to {res['path']}.",
            }
        note = f" for {dur:.0f}s" if dur > 0 else " (say 'stop screen recording' when done)"
        return {
            "recording": True,
            "path": str(out_path),
            "format": fmt,
            "verified": True,
            "final_reply": f"Started screen recording{note} -> {out_path}.",
        }

    return {"error": f"Unsupported action '{action}'. Use start, stop, record, or status.", "verified": False}


# ---------------------------------------------------------------------------
# Color Picker
# ---------------------------------------------------------------------------
_NAMED_COLORS = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (220, 38, 38),
    "green": (34, 197, 94), "blue": (59, 130, 246), "yellow": (234, 179, 8),
    "cyan": (6, 182, 212), "magenta": (217, 70, 239), "orange": (249, 115, 22),
    "purple": (147, 51, 234), "pink": (236, 72, 153), "gray": (107, 114, 128),
    "navy": (30, 58, 138), "teal": (20, 184, 166),
}


def _nearest_color_name(r: int, g: int, b: int) -> str:
    return min(
        _NAMED_COLORS,
        key=lambda n: (r - _NAMED_COLORS[n][0]) ** 2 + (g - _NAMED_COLORS[n][1]) ** 2 + (b - _NAMED_COLORS[n][2]) ** 2,
    )


def _pick_color_sync(x: int | None, y: int | None, copy: bool) -> dict:
    cx, cy = win32gui.GetCursorPos() if (x is None or y is None) else (int(x), int(y))
    with mss.mss() as sct:
        grab = sct.grab({"left": cx, "top": cy, "width": 1, "height": 1})
        b, g, r = grab.pixel(0, 0)[:3] if hasattr(grab, "pixel") else (grab.bgra[0], grab.bgra[1], grab.bgra[2])
    hex_code = f"#{r:02X}{g:02X}{b:02X}"
    rgb_str = f"rgb({r}, {g}, {b})"
    approx = _nearest_color_name(r, g, b)
    copied = False
    if copy:
        try:
            pyperclip.copy(hex_code)
            copied = True
        except Exception:
            pass
    return {
        "x": cx, "y": cy, "r": r, "g": g, "b": b,
        "hex": hex_code, "rgb": rgb_str, "color_name": approx,
        "copied": copied, "verified": True,
        "final_reply": f"Picked {hex_code} ({rgb_str}, ~{approx}) at ({cx}, {cy})" + (" and copied to clipboard." if copied else "."),
    }


async def pick_color(context: ToolContext, x: int | None = None, y: int | None = None, copy: bool = True) -> dict:
    """Sample the screen pixel color at (x, y) or cursor position and copy its HEX value."""
    try:
        return await asyncio.to_thread(_pick_color_sync, x, y, bool(copy))
    except Exception as exc:
        return {"error": f"Could not sample pixel color: {exc}", "verified": False, "final_reply": f"Color pick failed: {exc}"}


# ---------------------------------------------------------------------------
# Offline Image / Audio / PDF Toolkit (Pillow + PyAV)
# ---------------------------------------------------------------------------
def _media_toolkit_sync(
    action: str, source: str, target: str, output_format: str, quality: int, max_width: int
) -> dict:
    act = (action or "").strip().lower()
    src_raw = (source or "").strip().strip('"').strip("'")
    if not src_raw:
        return {"error": "Provide a source file or folder path.", "verified": False}

    img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".ico", ".gif", ".tiff"}
    fmt = (output_format or "png").strip().lower().lstrip(".")
    if fmt == "jpg":
        fmt = "jpeg"

    if act == "images_to_pdf":
        parts = [Path(os.path.expandvars(p.strip().strip('"'))).expanduser().resolve() for p in src_raw.split(",") if p.strip()]
        files: list[Path] = []
        for p in parts:
            if p.is_dir():
                files.extend(sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in img_exts))
            elif p.is_file():
                files.append(p)
        if not files:
            return {"error": "No image files found to bundle into PDF.", "verified": False}
        out = Path(os.path.expandvars(target.strip())).expanduser().resolve() if target.strip() else (files[0].parent / f"{files[0].stem}_bundle.pdf")
        out.parent.mkdir(parents=True, exist_ok=True)
        pages = [Image.open(f).convert("RGB") for f in files]
        pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:])
        for im in pages:
            im.close()
        return {"path": str(out), "page_count": len(files), "verified": True, "final_reply": f"Created PDF with {len(files)} page(s) at {out}."}

    src = Path(os.path.expandvars(src_raw)).expanduser().resolve()
    if not src.exists():
        return {"error": f"Source not found: {src}", "verified": False}

    if act == "convert_image":
        if fmt not in {"png", "jpeg", "webp", "bmp", "ico", "gif", "pdf", "tiff"}:
            return {"error": f"Unsupported image output format '{output_format}'.", "verified": False}
        ext_out = "jpg" if fmt == "jpeg" else fmt
        targets = [f for f in sorted(src.iterdir()) if f.is_file() and f.suffix.lower() in img_exts] if src.is_dir() else [src]
        if not targets:
            return {"error": "No image files matched for conversion.", "verified": False}
        out_dir = Path(os.path.expandvars(target.strip())).expanduser().resolve() if (src.is_dir() and target.strip()) else None
        converted: list[str] = []
        for f in targets:
            dest = (out_dir / f"{f.stem}.{ext_out}") if out_dir else (Path(os.path.expandvars(target.strip())).expanduser().resolve() if (target.strip() and len(targets) == 1) else f.with_suffix(f".{ext_out}"))
            if dest == f:
                dest = f.with_name(f"{f.stem}_converted.{ext_out}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(f) as im:
                save_im = im.convert("RGB") if fmt in {"jpeg", "pdf", "bmp"} else im
                save_kwargs = {"quality": max(10, min(100, int(quality or 88)))} if fmt in {"jpeg", "webp"} else {}
                save_im.save(dest, format=fmt.upper(), **save_kwargs)
            converted.append(str(dest))
        return {"converted_count": len(converted), "outputs": converted[:20], "verified": True,
                "final_reply": f"Converted {len(converted)} image(s) to .{ext_out}" + (f" -> {converted[0]}" if len(converted) == 1 else ".")}

    if act == "compress_image":
        if not src.is_file():
            return {"error": "Specify an image file to compress.", "verified": False}
        dest = Path(os.path.expandvars(target.strip())).expanduser().resolve() if target.strip() else src.with_name(f"{src.stem}_compressed{src.suffix}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        q = max(10, min(95, int(quality or 72)))
        with Image.open(src) as im:
            work = im.copy()
            if max_width and int(max_width) > 0 and work.width > int(max_width):
                new_h = max(1, int(work.height * (int(max_width) / work.width)))
                work = work.resize((int(max_width), new_h), Image.Resampling.LANCZOS)
            out_fmt = (dest.suffix.lstrip(".") or "jpeg").lower()
            if out_fmt == "jpg":
                out_fmt = "jpeg"
            if out_fmt in {"jpeg", "bmp"}:
                work = work.convert("RGB")
            if out_fmt == "png":
                work.save(dest, format="PNG", optimize=True)
            else:
                work.save(dest, format=out_fmt.upper(), quality=q, optimize=True)
        old_kb = round(src.stat().st_size / 1024.0, 1)
        new_kb = round(dest.stat().st_size / 1024.0, 1)
        return {"path": str(dest), "before_kb": old_kb, "after_kb": new_kb, "verified": True,
                "final_reply": f"Compressed {src.name} ({old_kb} KB -> {new_kb} KB) to {dest}."}

    if act == "extract_audio":
        if not src.is_file():
            return {"error": "Specify a video/audio file path.", "verified": False}
        aud_fmt = fmt if fmt in {"mp3", "wav", "aac", "m4a"} else "mp3"
        dest = Path(os.path.expandvars(target.strip())).expanduser().resolve() if target.strip() else src.with_suffix(f".{aud_fmt}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        import av

        with av.open(str(src)) as inp:
            in_aud = next((s for s in inp.streams if s.type == "audio"), None)
            if in_aud is None:
                return {"error": f"No audio stream found in {src.name}.", "verified": False}
            codec = "pcm_s16le" if aud_fmt == "wav" else ("aac" if aud_fmt in {"aac", "m4a"} else "libmp3lame")
            with av.open(str(dest), mode="w") as out:
                out_stream = out.add_stream(codec, rate=in_aud.rate or 44100)
                for frame in inp.decode(in_aud):
                    for packet in out_stream.encode(frame):
                        out.mux(packet)
                for packet in out_stream.encode():
                    out.mux(packet)
        return {"path": str(dest), "verified": True, "final_reply": f"Extracted audio to {dest}."}

    return {"error": f"Unsupported media_toolkit action '{action}'.", "verified": False}


async def media_toolkit(
    context: ToolContext,
    action: str,
    source: str = "",
    target: str = "",
    output_format: str = "png",
    quality: int = 85,
    max_width: int = 0,
) -> dict:
    """Offline image conversion/compression, multi-image PDF export, and audio extraction."""
    try:
        res = await asyncio.to_thread(_media_toolkit_sync, action, source, target, output_format, quality, max_width)
        if "error" in res and "final_reply" not in res:
            res["final_reply"] = res["error"]
        return res
    except Exception as exc:
        return {"error": f"Media operation failed: {exc}", "verified": False, "final_reply": f"Media operation failed: {exc}"}


# ---------------------------------------------------------------------------
# QR Code Tool (Pure-Python Offline Generator + Online Vision Decoder)
# ---------------------------------------------------------------------------
async def qr_tool(
    context: ToolContext,
    action: str = "generate",
    data: str = "",
    output_path: str = "",
    image_path: str = "",
) -> dict:
    """Generate QR codes completely offline, or decode a QR code via screen/image."""
    act = (action or "generate").strip().lower()
    if act == "generate":
        payload = (data or "").strip()
        if not payload:
            return {"error": "Provide text or a URL to encode as a QR code.", "verified": False, "final_reply": "Provide text or URL for the QR code."}
        out = (
            Path(os.path.expandvars(output_path.strip())).expanduser().resolve()
            if output_path.strip()
            else Path.home() / ".hero" / "captures" / f"qr_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        )
        try:
            saved = await asyncio.to_thread(render_qr_png, payload, out)
            try:
                await asyncio.to_thread(os.startfile, str(saved))
            except OSError:
                pass
            return {
                "path": str(saved), "data": payload, "verified": True,
                "final_reply": f"Generated QR code at {saved}.",
            }
        except Exception as exc:
            return {"error": f"Could not generate QR code: {exc}", "verified": False, "final_reply": f"QR generation failed: {exc}"}

    if act == "scan":
        cleanup_path = None
        src = Path(os.path.expandvars(image_path.strip())).expanduser().resolve() if image_path.strip() else None
        if src is None or not src.exists():
            guard = getattr(context, "capture_guard", None)
            if guard is not None:
                async with guard():
                    shot = await asyncio.to_thread(capture_full_screen, 0)
            else:
                shot = await asyncio.to_thread(capture_full_screen, 0)
            if "error" in shot:
                return {"error": shot["error"], "verified": False, "final_reply": shot["error"]}
            src = Path(shot["path"])
            cleanup_path = src
        try:
            provider = getattr(context, "gemini", None)
            if provider is None:
                return {
                    "error": "Offline QR decoding is unavailable (no Vision provider configured right now).",
                    "verified": False,
                    "final_reply": "Connect to Gemini online to scan QR codes from screen or images.",
                }
            raw_bytes = src.read_bytes()
            answer = await provider.ask_vision_or_text(
                "Find any QR code or barcode in this image and output ONLY its exact decoded URL or text (nothing else). If none is visible, say NONE.",
                raw_bytes,
            )
            decoded = (answer or "").strip()
            if not decoded or decoded.upper() == "NONE":
                return {"error": "No QR code detected.", "verified": False, "final_reply": "No readable QR code was found."}
            try:
                pyperclip.copy(decoded)
            except Exception:
                pass
            return {"decoded": decoded, "verified": True, "final_reply": f"Decoded QR: {decoded} (copied to clipboard)."}
        except Exception as exc:
            return {"error": f"QR scan failed: {exc}", "verified": False, "final_reply": f"QR scan failed: {exc}"}
        finally:
            if cleanup_path is not None:
                discard_capture(str(cleanup_path))

    return {"error": f"Unsupported qr_tool action '{action}'. Use generate or scan.", "verified": False}


# ---------------------------------------------------------------------------
# Instant Screen / Text Translator
# ---------------------------------------------------------------------------
async def translate_screen_or_text(
    context: ToolContext,
    text: str = "",
    target_language: str = "English",
    capture: bool = False,
) -> dict:
    """Translate clipboard, supplied text, or text captured from screen into target_language."""
    lang = (target_language or "English").strip() or "English"
    raw = (text or "").strip()
    if raw.lower() == "clipboard":
        try:
            raw = pyperclip.paste().strip()
        except Exception:
            raw = ""

    provider = getattr(context, "gemini", None)
    if (not raw or capture) and provider is not None:
        guard = getattr(context, "capture_guard", None)
        if guard is not None:
            async with guard():
                shot = await asyncio.to_thread(capture_full_screen, 0)
        else:
            shot = await asyncio.to_thread(capture_full_screen, 0)
        if "error" not in shot:
            p = Path(shot["path"])
            try:
                if capture or not raw:
                    ocr_txt = await asyncio.to_thread(ocr_image, str(p), "")
                    if ocr_txt and len(ocr_txt.strip()) >= 4 and not ocr_txt.startswith("[OCR unavailable"):
                        raw = ocr_txt.strip()
                    else:
                        img_ans = await provider.ask_vision_or_text(
                            f"Extract the main readable text shown on screen and translate it naturally to {lang}.",
                            p.read_bytes(),
                        )
                        return {"translation": img_ans.strip(), "target_language": lang, "verified": True, "final_reply": img_ans.strip()}
            finally:
                discard_capture(str(p))

    if not raw:
        return {"error": "No text provided or found on screen to translate.", "verified": False, "final_reply": "No text found to translate."}

    if provider is not None:
        try:
            translated = await provider.ask_vision_or_text(
                f"Translate the following text cleanly into {lang}. Output ONLY the translation:\n\n{raw[:4000]}"
            )
            if translated and translated.strip():
                return {"translation": translated.strip(), "target_language": lang, "verified": True, "final_reply": translated.strip()}
        except Exception:
            pass
    return {"error": "Translation requires an active Gemini connection.", "source_text": raw[:800], "verified": False,
            "final_reply": f"Extracted text (translation offline):\n{raw[:800]}"}
