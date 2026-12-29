"""Shorts / Reels Mode: predictive auto-scroll for YouTube Shorts & Instagram Reels.

Uses Gemini Vision to predict when the current video finishes:
- Focuses your browser window immediately on start so the video is visible.
- Saves a compact screenshot to ``<data_dir>/captures/shorts_mode`` (auto-deleting
  screenshots older than 7 days).
- Asks Gemini Vision to predict ``remaining_seconds`` until the video ends (using
  progress bar position, pacing, and previous frame elapsed time when available).
- Counts down live in BOTH Hero chat and the Dynamic Notch Bar, and performs the
  scroll right when the predicted finish time hits zero.
- For long videos (>22s) with medium/low confidence, takes one quick refinement
  check ~10s before the predicted finish time to lock onto the exact end.
- Stops immediately when you say "exit the mode" or run any other Hero command.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from PIL import Image, ImageGrab
import pyautogui

from core.config_manager import ConfigManager
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

_SHORTS_DIR_NAME = "shorts_mode"
_DEFAULT_INTERVAL = 4.0
_CALIBRATION_SECONDS = 3.0
_SCROLL_BUFFER_SECONDS = 0.5
_GEMINI_VISION_MODELS = ("gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-3.8-flash")
_MAX_SHORTS_FILES = 150
_MIN_BAR_RATE = 0.5   # %/s -> max ~200s video
_MAX_BAR_RATE = 30.0  # %/s -> min ~3.3s video (rejects noisy pixel spikes)

_STATE_LOCK = threading.Lock()
_ACTIVE = False
_STOP_EVENT = threading.Event()
_TASK: asyncio.Task | None = None
_STATS: dict = {
    "checks": 0,
    "scrolls": 0,
    "ads_skipped": 0,
    "last_decision": "",
    "deleted_old": 0,
}

_AD_CHECK_PROMPT = (
    "Look at this YouTube Short, Instagram Reel, or TikTok screenshot.\n"
    "Is this currently an AD / SPONSORED / PROMOTED video?\n"
    "Strong signs: 'Sponsored' label, 'Ad' badge, 'Promoted' tag, 'Visit advertiser', 'Skip ad', "
    "or a prominent ad CTA button like 'Shop now', 'Install', 'Download', 'Sign up', 'Get offer', "
    "'Order now', 'Learn more', 'Book now'.\n"
    "Reply ONLY with valid JSON (no markdown, no extra text):\n"
    '{"is_ad": true or false, "reason": "very short reason"}'
)

_PROMPT = (
    "You are measuring the playback speed of a YouTube Short, Instagram Reel, or TikTok on Windows.\n"
    "Image 1 and Image 2 are two screenshots of the SAME video taken a few seconds apart (exact gap provided below).\n"
    "First check if this is an AD / SPONSORED / PROMOTED video ('Sponsored', 'Ad', 'Promoted', 'Shop now', "
    "'Install', 'Visit advertiser', 'Skip ad', 'Learn more' CTA).\n"
    "Then look closely at the thin red/white progress bar along the bottom edge of the video player:\n"
    "- Report its horizontal fill percentage (0 to 100) in Image 1 as progress_start_pct.\n"
    "- Report its horizontal fill percentage (0 to 100) in Image 2 as progress_now_pct.\n"
    "- If there is NO visible progress bar (e.g. some Reels), set both to null and estimate remaining_seconds.\n"
    "- If the video is already at the end screen / replay icon, set remaining_seconds to 0.\n"
    "- If NO Short/Reel/vertical video is visible on screen at all, set video_visible to false.\n"
    "Reply ONLY with valid JSON (no markdown, no extra text):\n"
    '{"video_visible": true or false, "is_ad": true or false, "progress_start_pct": number or null, '
    '"progress_now_pct": number or null, "remaining_seconds": number 0 to 180, '
    '"confidence": "high" or "medium" or "low", "reason": "very short reason"}'
)


def _shorts_captures_dir() -> Path:
    d = ConfigManager.data_dir() / "captures" / _SHORTS_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def cleanup_old_shorts_screenshots(max_age_days: int = 7) -> int:
    """Delete Shorts/Reels mode screenshots older than ``max_age_days`` (default 7 days)."""
    folder = ConfigManager.data_dir() / "captures" / _SHORTS_DIR_NAME
    if not folder.exists():
        return 0
    cutoff = time.time() - max(1, int(max_age_days)) * 24 * 3600
    removed = 0
    files: list[Path] = []
    for item in folder.iterdir():
        try:
            if item.is_file() and item.suffix.lower() in {".jpg", ".jpeg", ".png"}:
                if item.stat().st_mtime < cutoff:
                    item.unlink()
                    removed += 1
                else:
                    files.append(item)
        except OSError:
            pass
    # Also enforce a bounded disk count cap (keep newest _MAX_SHORTS_FILES).
    if len(files) > _MAX_SHORTS_FILES:
        files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
        for extra in files[_MAX_SHORTS_FILES:]:
            try:
                extra.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        log.info("Shorts mode: auto-deleted %d screenshot(s) older than %d days", removed, max_age_days)
    return removed


def is_shorts_mode_active() -> bool:
    with _STATE_LOCK:
        return _ACTIVE


def stop_shorts_mode_sync() -> bool:
    """Request the running Shorts/Reels loop to exit immediately."""
    global _ACTIVE
    with _STATE_LOCK:
        was_active = _ACTIVE
        _STOP_EVENT.set()
        _ACTIVE = False
    return was_active


def _find_video_browser_hwnd(preferred_hwnd: int | None) -> int | None:
    try:
        import psutil
        import win32gui
        import win32process

        browsers = {"chrome.exe", "msedge.exe", "comet.exe", "firefox.exe", "brave.exe", "opera.exe"}
        if preferred_hwnd and win32gui.IsWindow(preferred_hwnd) and win32gui.IsWindowVisible(preferred_hwnd):
            try:
                _, pid = win32process.GetWindowThreadProcessId(preferred_hwnd)
                if psutil.Process(pid).name().lower() in browsers:
                    return int(preferred_hwnd)
            except Exception:
                pass
        found: list[int] = []

        def _cb(h, _):
            if not win32gui.IsWindowVisible(h) or win32gui.IsIconic(h):
                return True
            t = (win32gui.GetWindowText(h) or "").strip()
            if not t:
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(h)
                if psutil.Process(pid).name().lower() in browsers:
                    found.append(int(h))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        return found[0] if found else None
    except Exception:
        return None


def _focus_and_scroll_next_sync(hwnd: int | None, *, force_wheel: bool = False) -> bool:
    """Focus the browser and advance by EXACTLY ONE Short/Reel.

    Uses a direct Win32 SendInput mouse-wheel event over the video player center
    inside borrow_pointer (works even when the Shorts player lacks keyboard focus,
    never pauses playback, and restores the user's cursor). Falls back to extended
    VK_DOWN (0x28) when requested or if wheel fails.
    """
    try:
        import win32gui
        from tools.native_win32 import ensure_dpi_aware, get_visible_frame, press_chord, send_scroll
        from tools.smart_pointer import WHEEL_REST_MS, borrow_pointer
        from tools.system_actions import _focus_window

        ensure_dpi_aware()
        target = _find_video_browser_hwnd(hwnd) or hwnd
        if target and win32gui.IsWindow(target):
            _focus_window(target)
            time.sleep(0.08)
            frame = get_visible_frame(target)
            if frame is not None:
                fx, fy, fw, fh = frame
                cx = fx + fw // 2
                cy = fy + fh // 2
            else:
                sw, sh = pyautogui.size()
                cx, cy = sw // 2, sh // 2

            # Primary: single wheel burst over the video player (works without player keyboard focus).
            try:
                borrow_pointer(
                    cx,
                    cy,
                    lambda: send_scroll(-720 if not force_wheel else -1080),
                    rest_ms=WHEEL_REST_MS,
                    restore=True,
                    wait_free=False,
                )
                return True
            except Exception as exc:
                log.debug("Shorts wheel scroll fallback to VK_DOWN: %s", exc)

        # Fallback: extended Win32 VK_DOWN scan code (immune to PyAutoGUI corner fail-safe).
        press_chord(0x28)
        return True
    except Exception as exc:
        log.warning("Shorts mode scroll failed: %s", exc)
        return False


def _capture_and_save_jpeg() -> tuple[bytes, Path]:
    shot = ImageGrab.grab(all_screens=False)
    shot.thumbnail((960, 540), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    shot.convert("RGB").save(buf, format="JPEG", quality=68)
    data = buf.getvalue()
    path = _shorts_captures_dir() / f"short_{int(time.time() * 1000)}.jpg"
    path.write_bytes(data)
    return data, path


def _is_red_bar_pixel(r: int, g: int, b: int) -> bool:
    # Matches YouTube Shorts' full red-to-magenta/pink gradient progress bar.
    if r >= 130 and g <= 120 and (r - g) >= 65 and b <= (r - 15):
        return True
    return r >= 165 and g <= 110 and (r - g) >= 75 and b <= (r + 10)


def _is_track_pixel(r: int, g: int, b: int) -> bool:
    return 35 <= r <= 155 and 35 <= g <= 155 and 35 <= b <= 155 and abs(r - g) <= 22 and abs(g - b) <= 22


_CACHED_TRACK: tuple[float, float, float] | None = None  # (y_frac, x0_frac, x1_frac)


def _measure_on_track(px, y_bar: int, tx0: int, tx1: int, h: int) -> float | None:
    span = max(1, tx1 - tx0)
    y_lo = max(0, y_bar - 8)
    y_hi = min(h, y_bar + 9)
    best_x: int | None = None
    for x in range(tx0, tx1 + 1):
        if any(_is_red_bar_pixel(*px[x, y]) for y in range(y_lo, y_hi)):
            best_x = x
        elif best_x is not None and x > best_x + 8:
            break
    if best_x is None:
        return None
    return round(max(0.0, min(100.0, ((best_x - tx0) / span) * 100.0)), 2)


def _measure_red_bar_pct(jpeg_bytes: bytes) -> float | None:
    """Measure the exact fill percentage (0-100) of the YouTube Shorts progress bar.

    Uses a normalized cached track rectangle once discovered so bright video frames
    behind the translucent gray track never hide the bar.
    """
    global _CACHED_TRACK
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            px = rgb.load()

        # Fast path: reuse normalized track geometry across slightly varying heights.
        if _CACHED_TRACK is not None:
            yf, x0f, x1f = _CACHED_TRACK
            cy = int(round(yf * h))
            cx0 = int(round(x0f * w))
            cx1 = int(round(x1f * w))
            val = _measure_on_track(px, cy, cx0, cx1, h)
            if val is not None:
                return val

        y_min, y_max = int(h * 0.80), int(h * 0.94)
        x_min, x_max = int(w * 0.25), int(w * 0.80)
        best: tuple[float, float, int, int, int] | None = None
        for y in range(y_min, y_max):
            red_xs: list[int] = []
            all_xs: list[int] = []
            for x in range(x_min, x_max):
                r, g, b = px[x, y]
                if _is_red_bar_pixel(r, g, b):
                    red_xs.append(x)
                    all_xs.append(x)
                elif _is_track_pixel(r, g, b):
                    all_xs.append(x)
            if not red_xs or len(all_xs) < 120:
                continue
            runs: list[tuple[int, int]] = []
            s = e = all_xs[0]
            for x in all_xs[1:]:
                if x <= e + 16:
                    e = x
                else:
                    runs.append((s, e))
                    s = e = x
            runs.append((s, e))
            tx0, tx1 = max(runs, key=lambda pair: pair[1] - pair[0])
            span = tx1 - tx0
            if span < 120:
                continue
            in_red = [x for x in red_xs if tx0 - 2 <= x <= tx1 + 2]
            if not in_red:
                continue
            rx0, rx1 = in_red[0], in_red[-1]
            if (rx0 - tx0) > 20:
                continue
            pct = max(0.0, min(100.0, ((rx1 - tx0) / max(1, span)) * 100.0))
            score = len(in_red) * 3.0 + span
            if best is None or score > best[0]:
                best = (score, pct, y, tx0, tx1)
        if best is None:
            return None
        _, pct, by, bx0, bx1 = best
        span = bx1 - bx0
        # Cache clean track detections (supports wide Shorts players up to 55% of screen).
        # Never downgrade from a wider track to a narrower partial detection.
        if 150 <= span <= int(w * 0.55):
            new_frac = span / max(1, w)
            if _CACHED_TRACK is None or new_frac > (_CACHED_TRACK[2] - _CACHED_TRACK[1]):
                _CACHED_TRACK = (by / max(1, h), bx0 / max(1, w), bx1 / max(1, w))
        return round(pct, 2)
    except Exception:
        return None


def _compute_remaining_from_progress(
    p_start: float | None,
    p_now: float | None,
    elapsed_sec: float,
    ai_rem: float,
    ai_conf: str,
) -> tuple[float, str, str]:
    """Compute remaining seconds from measured progress bar velocity when available.

    Returns ``(remaining_seconds, confidence, source_note)``.
    """
    if p_start is not None and p_now is not None and elapsed_sec >= 1.0:
        try:
            s = float(p_start)
            n = float(p_now)
        except (TypeError, ValueError):
            return ai_rem, ai_conf, ""
        if 0.0 <= s <= 100.0 and 0.0 <= n <= 100.0:
            delta = n - s
            # Require a meaningful >= 5% move before extrapolating from AI-eyeballed bar numbers.
            if delta >= 5.0:
                rate = delta / elapsed_sec  # % per second
                total_est = 100.0 / rate
                rem = max(0.0, min(180.0, (100.0 - n) / rate))
                conf = "high" if delta >= 10.0 else "medium"
                return round(rem, 1), conf, f"bar {s:.0f}%→{n:.0f}% in {elapsed_sec:.1f}s (~{total_est:.0f}s total)"
            if n >= 95.0:
                return 0.0, "high", f"bar at {n:.0f}%"
    return ai_rem, ai_conf, ""


def _parse_ad_json(raw: str) -> tuple[bool, str]:
    txt = str(raw or "").strip()
    m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            return bool(obj.get("is_ad", False)), str(obj.get("reason") or "")[:80]
        except Exception:
            pass
    low = txt.lower()
    is_ad = any(k in low for k in ('"is_ad": true', '"is_ad":true'))
    return is_ad, txt[:80]


def _parse_ai_json(raw: str) -> dict:
    txt = str(raw or "").strip()
    m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            visible = bool(obj.get("video_visible", True))
            is_ad = bool(obj.get("is_ad", False))
            p_start = obj.get("progress_start_pct")
            p_now = obj.get("progress_now_pct")
            p_start = float(p_start) if p_start is not None else None
            p_now = float(p_now) if p_now is not None else None
            if "remaining_seconds" in obj and obj.get("remaining_seconds") is not None:
                rem = float(obj.get("remaining_seconds"))
            elif obj.get("scroll_now"):
                rem = float(obj.get("wait_seconds", 0) or 0)
            else:
                rem = float(obj.get("wait_seconds", 12) or 12)
            rem = max(0.0, min(180.0, rem))
            conf = str(obj.get("confidence") or "medium").strip().lower()
            if conf not in {"high", "medium", "low"}:
                conf = "medium"
            return {
                "video_visible": visible,
                "is_ad": is_ad,
                "progress_start_pct": p_start,
                "progress_now_pct": p_now,
                "remaining_seconds": round(rem, 1),
                "confidence": conf,
                "reason": str(obj.get("reason") or "")[:120],
            }
        except Exception:
            pass
    low = txt.lower()
    if any(k in low for k in ("no video", "no short", "no reel", "not visible")):
        return {
            "video_visible": False,
            "is_ad": False,
            "progress_start_pct": None,
            "progress_now_pct": None,
            "remaining_seconds": 4.0,
            "confidence": "low",
            "reason": txt[:80] or "No video visible",
        }
    if any(k in low for k in ("ended", "replay", "finished", '"scroll_now": true', '"scroll_now":true')):
        return {
            "video_visible": True,
            "is_ad": False,
            "progress_start_pct": None,
            "progress_now_pct": None,
            "remaining_seconds": 0.0,
            "confidence": "high",
            "reason": txt[:80] or "Ended",
        }
    return {
        "video_visible": True,
        "is_ad": False,
        "progress_start_pct": None,
        "progress_now_pct": None,
        "remaining_seconds": 12.0,
        "confidence": "low",
        "reason": txt[:80] or "Predicted",
    }


def _resolve_gemini_key(context: ToolContext) -> str:
    env_k = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_k:
        return env_k
    cm = getattr(context, "config_manager", None)
    cfg = getattr(cm, "config", None) if cm is not None else None
    if cfg is not None and getattr(cfg, "gemini", None) is not None:
        return str(cfg.gemini.api_key or "").strip()
    gem = getattr(context, "gemini", None)
    if gem is not None and getattr(gem, "cfg", None) is not None:
        return str(getattr(gem.cfg, "api_key", "") or "").strip()
    return ""


def _jpeg_diff_pct(prev_bytes: bytes, curr_bytes: bytes) -> float:
    try:
        with Image.open(io.BytesIO(prev_bytes)) as im_a, Image.open(io.BytesIO(curr_bytes)) as im_b:
            ga = im_a.convert("L").resize((48, 27))
            gb = im_b.convert("L").resize((48, 27))
            a = list(ga.get_flattened_data() if hasattr(ga, "get_flattened_data") else ga.getdata())
            b = list(gb.get_flattened_data() if hasattr(gb, "get_flattened_data") else gb.getdata())
        if not a or len(a) != len(b):
            return 0.0
        return round((sum(abs(x - y) for x, y in zip(a, b)) / (len(a) * 255.0)) * 100.0, 1)
    except Exception:
        return 0.0


async def _sleep_cancelable(seconds: float) -> bool:
    end = time.monotonic() + max(0.0, float(seconds))
    while time.monotonic() < end:
        if _STOP_EVENT.is_set():
            return True
        await asyncio.sleep(min(0.25, max(0.05, end - time.monotonic())))
    return _STOP_EVENT.is_set()


def _crop_top_chrome(jpeg_bytes: bytes, top_frac: float = 0.10) -> bytes:
    """Crop out the top strip (Hero Dynamic Notch & browser tab bar) before ad checks."""
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as im:
            w, h = im.size
            y0 = max(0, min(h - 10, int(h * top_frac)))
            cropped = im.crop((0, y0, w, h)).convert("RGB")
            buf = io.BytesIO()
            cropped.save(buf, format="JPEG", quality=74)
            return buf.getvalue()
    except Exception:
        return jpeg_bytes


async def _check_is_ad(client, jpeg_bytes: bytes) -> tuple[bool, str]:
    from google.genai import types

    clean_bytes = await asyncio.to_thread(_crop_top_chrome, jpeg_bytes, 0.10)
    parts = [types.Part(text=_AD_CHECK_PROMPT), types.Part.from_bytes(data=clean_bytes, mime_type="image/jpeg")]
    for model in _GEMINI_VISION_MODELS:
        try:
            resp = await client.aio.models.generate_content(
                model=model,
                contents=[types.Content(role="user", parts=parts)],
                config=types.GenerateContentConfig(temperature=0),
            )
            return _parse_ad_json(getattr(resp, "text", "") or "")
        except Exception:
            continue
    return False, ""


async def _ask_gemini(client, jpeg_bytes: bytes, prev_jpeg: bytes | None, note: str) -> dict:
    from google.genai import types

    prompt = _PROMPT + (f"\n{note}" if note else "")
    parts = [types.Part(text=prompt)]
    if prev_jpeg is not None:
        parts.append(types.Part.from_bytes(data=prev_jpeg, mime_type="image/jpeg"))
    parts.append(types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"))

    last_err: Exception | None = None
    for model in _GEMINI_VISION_MODELS:
        try:
            resp = await client.aio.models.generate_content(
                model=model,
                contents=[types.Content(role="user", parts=parts)],
                config=types.GenerateContentConfig(temperature=0),
            )
            return _parse_ai_json(getattr(resp, "text", "") or "")
        except Exception as exc:
            last_err = exc
    raise last_err or RuntimeError("Gemini vision check failed.")


async def _shorts_loop(context: ToolContext) -> None:
    global _ACTIVE
    from google import genai
    from tools.system_actions import _focus_window

    gemini_key = _resolve_gemini_key(context)
    client = genai.Client(api_key=gemini_key, http_options={"timeout": 10000})
    browser_hwnd = await asyncio.to_thread(_find_video_browser_hwnd, getattr(context, "target_hwnd", None))
    if browser_hwnd:
        await asyncio.to_thread(_focus_window, browser_hwnd)
        await asyncio.sleep(0.35)

    prev_jpeg: bytes | None = None
    prev_ts: float = 0.0
    prev_bar: float | None = None
    anchor_ts: float = 0.0
    anchor_bar: float | None = None
    last_ad_jpeg: bytes | None = None
    last_scroll_jpeg: bytes | None = None
    stuck_ad_streak = 0
    stuck_scroll_streak = 0
    video_checks = 0
    last_cleanup = time.monotonic()
    overlay_cb = getattr(context, "overlay_control", None)

    def _status(msg: str) -> None:
        if callable(overlay_cb):
            try:
                overlay_cb("status", {"text": msg})
            except Exception:
                pass

    def _emit_live(note: str = "", next_text: str = "", notch_text: str = "") -> None:
        if callable(overlay_cb):
            try:
                sc = int(_STATS.get("scrolls", 0))
                ck = int(_STATS.get("checks", 0))
                ads = int(_STATS.get("ads_skipped", 0))
                last = note or str(_STATS.get("last_decision") or "watching…")
                lines = [
                    "**Shorts/Reels Mode (Live)**",
                    f"- Scrolls: **{sc}** (ads skipped: **{ads}**)",
                    f"- Checks: **{ck}**",
                ]
                if next_text:
                    lines.append(f"- Next scroll: **{next_text}**")
                lines.append(f"- Status: {last}")
                payload = {
                    "scrolls": sc,
                    "checks": ck,
                    "text": "\n".join(lines),
                }
                if notch_text:
                    payload["notch"] = notch_text
                overlay_cb("shorts_live", payload)
            except Exception:
                pass

    async def _countdown(seconds: float, label: str, reason: str, predicted_at: str) -> bool:
        """Live 1s countdown in chat & Notch; returns True if stop was requested."""
        end = time.monotonic() + max(0.0, float(seconds))
        last_shown = -1
        while time.monotonic() < end:
            if _STOP_EVENT.is_set():
                return True
            left = max(1, int(round(end - time.monotonic())))
            if left != last_shown:
                last_shown = left
                sc = int(_STATS.get("scrolls", 0))
                _emit_live(
                    note=reason,
                    next_text=f"in {left}s ({predicted_at})" if label == "scroll" else f"re-check in {left}s (est. end {predicted_at})",
                    notch_text=f"SHORTS · {sc} · {left}s",
                )
            await asyncio.sleep(min(0.25, max(0.05, end - time.monotonic())))
        return _STOP_EVENT.is_set()

    try:
        while not _STOP_EVENT.is_set():
            if (time.monotonic() - last_cleanup) >= 6 * 3600:
                deleted = await asyncio.to_thread(cleanup_old_shorts_screenshots, 7)
                _STATS["deleted_old"] = _STATS.get("deleted_old", 0) + deleted
                last_cleanup = time.monotonic()

            try:
                cap_ts = time.monotonic()
                jpeg, _ = await asyncio.to_thread(_capture_and_save_jpeg)
            except Exception as exc:
                log.warning("Shorts mode capture failed: %s", exc)
                if await _sleep_cancelable(_DEFAULT_INTERVAL):
                    break
                continue

            # For a brand-new video: run an immediate ad check on Frame 1 so sponsored
            # posts are skipped right at the start, then finish the 3s calibration window.
            elapsed = 0.0
            if prev_jpeg is None or prev_ts <= 0:
                ad_start = time.monotonic()
                is_ad, ad_reason = await _check_is_ad(client, jpeg)
                ad_elapsed = time.monotonic() - ad_start
                if is_ad and not _STOP_EVENT.is_set():
                    same_ad = (
                        last_ad_jpeg is not None
                        and (await asyncio.to_thread(_jpeg_diff_pct, last_ad_jpeg, jpeg)) < 7.0
                    )
                    stuck_ad_streak = stuck_ad_streak + 1 if same_ad else 0
                    last_ad_jpeg = jpeg
                    _status(f"SHORTS · {int(_STATS.get('scrolls', 0))}")
                    ok = await asyncio.to_thread(
                        _focus_and_scroll_next_sync,
                        browser_hwnd,
                        force_wheel=(stuck_ad_streak >= 1),
                    )
                    if ok:
                        _STATS["ads_skipped"] = int(_STATS.get("ads_skipped", 0)) + 1
                        _STATS["scrolls"] += 1
                    sc = int(_STATS["scrolls"])
                    ads = int(_STATS["ads_skipped"])
                    _STATS["last_decision"] = (
                        f"Skipped ad #{ads}{' (wheel fallback)' if stuck_ad_streak >= 1 else ''} — {ad_reason or 'sponsored'}"
                    )
                    log.info("Shorts AD SKIP #%d%s: %s", ads, " [wheel]" if stuck_ad_streak >= 1 else "", ad_reason)
                    prev_jpeg = None
                    prev_ts = 0.0
                    prev_bar = None
                    video_checks = 0
                    _emit_live(
                        note=_STATS["last_decision"],
                        next_text="checking next…",
                        notch_text=f"SHORTS · {sc}",
                    )
                    if await _sleep_cancelable(1.4):
                        break
                    continue

                last_ad_jpeg = None
                stuck_ad_streak = 0
                # Verify the previous scroll actually moved to a new video; retry with wheel if stuck.
                if last_scroll_jpeg is not None:
                    scroll_diff = await asyncio.to_thread(_jpeg_diff_pct, last_scroll_jpeg, jpeg)
                    if scroll_diff < 5.0 and stuck_scroll_streak < 2:
                        stuck_scroll_streak += 1
                        log.info("Shorts scroll did not advance (diff=%.1f%%) — retrying with wheel (#%d)", scroll_diff, stuck_scroll_streak)
                        await asyncio.to_thread(_focus_and_scroll_next_sync, browser_hwnd, force_wheel=True)
                        if await _sleep_cancelable(1.2):
                            break
                        continue
                    last_scroll_jpeg = None
                    stuck_scroll_streak = 0

                prev_jpeg = jpeg
                prev_ts = cap_ts
                prev_bar = await asyncio.to_thread(_measure_red_bar_pct, jpeg)
                sc = int(_STATS.get("scrolls", 0))
                _emit_live(
                    note=f"Measuring video speed ({_CALIBRATION_SECONDS:.0f}s)…",
                    next_text="calibrating…",
                    notch_text=f"SHORTS · {sc} · cal",
                )
                rem_cal = max(0.5, _CALIBRATION_SECONDS - ad_elapsed)
                # Fast early peek: if this is a very short video (5-8s), don't wait the full 3s.
                if rem_cal > 1.8:
                    if await _sleep_cancelable(1.5):
                        break
                    try:
                        peek_jpeg, _ = await asyncio.to_thread(_capture_and_save_jpeg)
                        peek_bar = await asyncio.to_thread(_measure_red_bar_pct, peek_jpeg)
                        if peek_bar is not None and (peek_bar >= 65.0 or (prev_bar is not None and peek_bar - prev_bar >= 18.0)):
                            continue
                    except Exception:
                        pass
                    if await _sleep_cancelable(rem_cal - 1.5):
                        break
                else:
                    if await _sleep_cancelable(rem_cal):
                        break
                continue

            elapsed = max(0.5, cap_ts - prev_ts)
            curr_bar = await asyncio.to_thread(_measure_red_bar_pct, jpeg)

            # Fast, exact path: measure YouTube Shorts progress bar in Python pixels
            # (zero AI hallucination, ~4ms latency).
            if prev_bar is None and curr_bar is not None and video_checks == 0:
                # Frame 1 was likely at 0% (no red pixels yet). Take one quick pixel sample
                # instead of falling back to Gemini guessing!
                prev_jpeg = jpeg
                prev_ts = cap_ts
                prev_bar = curr_bar
                video_checks = 1
                if await _sleep_cancelable(_CALIBRATION_SECONDS):
                    break
                continue

            # Instant advance when the progress bar is already at the very end (>= 94%).
            if curr_bar is not None and curr_bar >= 94.0:
                log.info("Shorts NEAR-END detected (%.1f%%) — scrolling now", curr_bar)
                _status("SHORTS · Next!")
                last_scroll_jpeg = jpeg
                ok = await asyncio.to_thread(_focus_and_scroll_next_sync, browser_hwnd)
                if ok:
                    _STATS["scrolls"] += 1
                prev_jpeg = None
                prev_ts = 0.0
                prev_bar = None
                video_checks = 0
                sc = int(_STATS["scrolls"])
                _emit_live(
                    note=f"Reached end ({curr_bar:.0f}%) — scrolled to next (#{sc})",
                    next_text="predicting next…",
                    notch_text=f"SHORTS · {sc} scroll{'s' if sc != 1 else ''}",
                )
                if await _sleep_cancelable(1.2):
                    break
                continue

            # If the video already finished and looped back to the beginning, scroll right away.
            if prev_bar is not None and curr_bar is not None and prev_bar >= 70.0 and curr_bar <= 15.0:
                log.info("Shorts LOOP detected (%.1f%% -> %.1f%%) — scrolling now", prev_bar, curr_bar)
                _status("SHORTS · Next!")
                ok = await asyncio.to_thread(_focus_and_scroll_next_sync, browser_hwnd)
                if ok:
                    _STATS["scrolls"] += 1
                prev_jpeg = None
                prev_ts = 0.0
                prev_bar = None
                video_checks = 0
                sc = int(_STATS["scrolls"])
                _emit_live(
                    note=f"Loop detected — scrolled to next (#{sc})",
                    next_text="predicting next…",
                    notch_text=f"SHORTS · {sc} scroll{'s' if sc != 1 else ''}",
                )
                if await _sleep_cancelable(1.2):
                    break
                continue

            if prev_bar is not None and curr_bar is not None and (curr_bar - prev_bar) >= 1.5:
                # Track cumulative anchored slope across the whole video for ~4x lower timing noise.
                if anchor_bar is None or anchor_ts <= 0 or curr_bar < anchor_bar:
                    anchor_bar = prev_bar
                    anchor_ts = prev_ts
                anchor_elapsed = max(0.5, cap_ts - anchor_ts)
                anchor_delta = curr_bar - anchor_bar
                if anchor_delta >= 3.0 and anchor_elapsed >= 2.0:
                    rate = anchor_delta / anchor_elapsed
                    base_label = f"bar {anchor_bar:.1f}%→{curr_bar:.1f}% over {anchor_elapsed:.1f}s"
                else:
                    rate = (curr_bar - prev_bar) / elapsed
                    base_label = f"bar {prev_bar:.1f}%→{curr_bar:.1f}%"

                # Reject impossible noisy spikes so we never scroll early on a 30s+ Short.
                if _MIN_BAR_RATE <= rate <= _MAX_BAR_RATE:
                    total_est = 100.0 / rate
                    raw_rem = max(0.0, min(180.0, ((100.0 - curr_bar) / rate) + _SCROLL_BUFFER_SECONDS))
                    proc_overhead = max(0.0, time.monotonic() - cap_ts)
                    rem = max(0.0, raw_rem - proc_overhead)
                    prev_jpeg = jpeg
                    prev_ts = cap_ts
                    detail = f"{base_label} (total ~{total_est:.0f}s)"
                    prev_bar = curr_bar
                    video_checks += 1
                    _STATS["checks"] += 1
                    predicted_at = time.strftime("%H:%M:%S", time.localtime(time.time() + rem))
                    _STATS["last_decision"] = f"exact {rem:.1f}s left — {detail}"
                    log.info(
                        "Shorts #%d PIXEL: rem=%.1fs (curr=%.1f%%, rate=%.2f%%/s, total=%.0fs, span=%.2fs)",
                        _STATS["checks"], rem, curr_bar, rate, total_est, anchor_elapsed,
                    )
                    # Mid-flight zero-cost re-check for longer videos (>12s left) to lock exact end.
                    if rem > 12.0 and video_checks < 5:
                        recheck_wait = max(3.0, min(10.0, rem - 5.0))
                        if await _countdown(recheck_wait, "refine", _STATS["last_decision"], predicted_at):
                            break
                        continue
                    if rem >= 0.8:
                        if await _countdown(rem, "scroll", _STATS["last_decision"], predicted_at):
                            break
                    if _STOP_EVENT.is_set():
                        break
                    _status("SHORTS · Next!")
                    last_scroll_jpeg = jpeg
                    ok = await asyncio.to_thread(_focus_and_scroll_next_sync, browser_hwnd)
                    if ok:
                        _STATS["scrolls"] += 1
                    prev_jpeg = None
                    prev_ts = 0.0
                    prev_bar = None
                    anchor_ts = 0.0
                    anchor_bar = None
                    video_checks = 0
                    sc = int(_STATS["scrolls"])
                    _emit_live(
                        note=f"Scrolled to next video (#{sc}) at exact end" if ok else "Scroll failed — retrying…",
                        next_text="predicting next…",
                        notch_text=f"SHORTS · {sc} scroll{'s' if sc != 1 else ''}",
                    )
                    if await _sleep_cancelable(1.2):
                        break
                    continue

            diff = await asyncio.to_thread(_jpeg_diff_pct, prev_jpeg, jpeg)
            # Zero-cost paused/buffering detection: don't burn Gemini calls on a frozen video.
            if diff < 0.8 and (prev_bar is None or curr_bar is None or abs(curr_bar - prev_bar) < 0.5):
                _STATS["last_decision"] = "Video appears paused/buffering — waiting…"
                _emit_live(note=_STATS["last_decision"], next_text="waiting for play…", notch_text="SHORTS · paused")
                prev_jpeg = jpeg
                prev_ts = cap_ts
                prev_bar = curr_bar
                if await _sleep_cancelable(2.5):
                    break
                continue
            note = (
                f"Image 1 was taken EXACTLY {elapsed:.2f} seconds before Image 2. "
                f"Pixel change between them: ~{diff:.1f}%."
            )

            _status("SHORTS · Predicting…")
            ai_start = time.monotonic()
            try:
                decision = await _ask_gemini(client, jpeg, prev_jpeg, note)
            except Exception as exc:
                log.warning("Shorts mode AI check failed: %s", exc)
                _STATS["last_decision"] = f"Error: {exc}"
                _emit_live(note=f"Error: {exc}")
                if await _sleep_cancelable(_DEFAULT_INTERVAL):
                    break
                continue
            ai_elapsed = time.monotonic() - ai_start

            prev_jpeg = jpeg
            prev_ts = cap_ts
            prev_bar = curr_bar
            video_checks += 1
            _STATS["checks"] += 1

            visible = bool(decision.get("video_visible", True))
            is_ad = bool(decision.get("is_ad", False))
            ai_rem = max(0.0, float(decision.get("remaining_seconds", 12.0)))
            ai_conf = str(decision.get("confidence") or "medium")
            reason = str(decision.get("reason") or "")

            if is_ad and visible:
                ok = await asyncio.to_thread(_focus_and_scroll_next_sync, browser_hwnd, force_wheel=True)
                if ok:
                    _STATS["ads_skipped"] = int(_STATS.get("ads_skipped", 0)) + 1
                    _STATS["scrolls"] += 1
                sc = int(_STATS["scrolls"])
                ads = int(_STATS["ads_skipped"])
                _STATS["last_decision"] = f"Skipped ad #{ads} — {reason or 'sponsored'}"
                log.info("Shorts AD SKIP #%d (frame 2): %s", ads, reason)
                _status(f"SHORTS · {sc}")
                prev_jpeg = None
                prev_ts = 0.0
                prev_bar = None
                video_checks = 0
                _emit_live(
                    note=_STATS["last_decision"],
                    next_text="checking next…",
                    notch_text=f"SHORTS · {sc}",
                )
                if await _sleep_cancelable(1.4):
                    break
                continue

            if not visible:
                _STATS["last_decision"] = f"No Short/Reel visible — {reason}"
                _emit_live(note=_STATS["last_decision"], next_text="retrying in 4s", notch_text="SHORTS · waiting")
                prev_jpeg = None
                prev_ts = 0.0
                prev_bar = None
                video_checks = 0
                if await _sleep_cancelable(_DEFAULT_INTERVAL):
                    break
                continue

            rem, conf, bar_note = _compute_remaining_from_progress(
                decision.get("progress_start_pct"),
                decision.get("progress_now_pct"),
                elapsed,
                ai_rem,
                ai_conf,
            )
            detail = f"{bar_note}" if bar_note else reason
            actual_wait = max(0.0, rem - ai_elapsed + _SCROLL_BUFFER_SECONDS)
            predicted_at = time.strftime("%H:%M:%S", time.localtime(time.time() + actual_wait))
            _STATS["last_decision"] = f"predicted {rem:.0f}s left ({conf}) — {detail}"
            log.info(
                "Shorts #%d: wait=%.1fs (raw=%.1fs, ai=%.1fs, %s, %s) — %s",
                _STATS["checks"], actual_wait, rem, ai_elapsed, conf, bar_note or "no-bar", reason,
            )

            # For AI fallback predictions > 18s, NEVER sleep 100s+ blindly: re-check in 6s so
            # the exact Python pixel tracker locks onto the real progress bar!
            if actual_wait > 18.0 and (conf != "high" or actual_wait > 60.0):
                refine_wait = 6.0
                if await _countdown(refine_wait, "refine", _STATS["last_decision"], predicted_at):
                    break
                continue

            # Otherwise count down directly to the predicted finish time and scroll!
            if actual_wait >= 0.8:
                if await _countdown(actual_wait, "scroll", _STATS["last_decision"], predicted_at):
                    break
            if _STOP_EVENT.is_set():
                break

            _status("SHORTS · Next!")
            ok = await asyncio.to_thread(_focus_and_scroll_next_sync, browser_hwnd)
            if ok:
                _STATS["scrolls"] += 1
            prev_jpeg = None
            prev_ts = 0.0
            prev_bar = None
            video_checks = 0
            sc = int(_STATS["scrolls"])
            _emit_live(
                note=f"Scrolled to next video (#{sc}) at predicted end" if ok else "Scroll failed — retrying…",
                next_text="predicting next…",
                notch_text=f"SHORTS · {sc} scroll{'s' if sc != 1 else ''}",
            )
            if await _sleep_cancelable(1.2):
                break
    finally:
        with _STATE_LOCK:
            _ACTIVE = False
        if callable(overlay_cb):
            try:
                overlay_cb("shorts_done", {})
            except Exception:
                pass
        _status("Hero")
        log.info("Shorts/Reels mode stopped (checks=%d, scrolls=%d)", _STATS["checks"], _STATS["scrolls"])


async def shorts_mode(context: ToolContext, action: str = "start") -> dict:
    """Start, stop, or check Shorts / Reels auto-scroll mode."""
    global _ACTIVE, _TASK, _CACHED_TRACK
    act = (action or "start").strip().lower()

    if act in {"stop", "exit", "off", "disable"}:
        was_on = stop_shorts_mode_sync()
        if _TASK is not None and not _TASK.done():
            _TASK.cancel()
        return {
            "action": "stop",
            "active": False,
            "verified": True,
            "final_reply": (
                f"Exited Shorts/Reels mode ({_STATS['checks']} checks, {_STATS['scrolls']} scrolls)."
                if was_on
                else "Shorts/Reels mode is already off."
            ),
        }

    if act == "status":
        on = is_shorts_mode_active()
        return {
            "action": "status",
            "active": on,
            "stats": dict(_STATS),
            "verified": True,
            "final_reply": (
                f"Shorts/Reels mode is {'ON' if on else 'OFF'} "
                f"({_STATS['checks']} checks, {_STATS['scrolls']} scrolls). Last: {_STATS['last_decision'] or 'none'}"
            ),
        }

    if not _resolve_gemini_key(context):
        return {"error": "Shorts/Reels mode needs a Gemini API key set in Settings."}

    deleted = await asyncio.to_thread(cleanup_old_shorts_screenshots, 7)
    with _STATE_LOCK:
        if _ACTIVE:
            return {
                "action": "start",
                "active": True,
                "verified": True,
                "final_reply": "Shorts/Reels mode is already running. Say 'exit the mode' to stop.",
            }
        _STOP_EVENT.clear()
        _ACTIVE = True
        _CACHED_TRACK = None
        _STATS.update({"checks": 0, "scrolls": 0, "ads_skipped": 0, "last_decision": "", "deleted_old": deleted})

    _TASK = asyncio.create_task(_shorts_loop(context))
    return {
        "action": "start",
        "active": True,
        "verified": True,
        "final_reply": (
            "Shorts/Reels mode ON — predicting each video's finish time with Gemini and auto-scrolling right when it ends. "
            "Screenshots auto-delete after 7 days. Say 'exit the mode' or run any other command to stop."
        ),
    }
