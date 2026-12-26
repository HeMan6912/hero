"""Skydive & Freefall-style computer-use pilot: Drive, Background (off-cursor), Dry-Run, and Guide modes."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import ctypes
from ctypes import wintypes
import io
import logging
import os
import threading
import time

from PIL import Image
import pyautogui
import win32gui
import win32process
import win32ui

from tools.mouse_actions import _KEYS, _VISUAL_ONLY_RE, _clamp, _foreground_guard, _virtual_screen
from tools.system_actions import uia_find_element, uia_list_elements
from tools.tool_registry import ToolContext, safety_guards_enabled
from tools.vision_tools import capture_full_screen, discard_capture

log = logging.getLogger(__name__)

_ABORT_EVENT = threading.Event()
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_PILOT = False

# Windows virtual-key codes for Background Mode PostMessage input
_VK_MAP = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "esc": 0x1B, "escape": 0x1B,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22, "insert": 0x2D,
}
for _i in range(1, 13):
    _VK_MAP[f"f{_i}"] = 0x6F + _i


def request_skydive_stop() -> None:
    """Signal any running Skydive autopilot session to halt immediately."""
    _ABORT_EVENT.set()


def _jpeg_diff_pct(prev_bytes: bytes, curr_bytes: bytes) -> float:
    """Fast 64x36 grayscale mean absolute pixel diff percentage (0..100)."""
    try:
        with Image.open(io.BytesIO(prev_bytes)) as im_a, Image.open(io.BytesIO(curr_bytes)) as im_b:
            ga = im_a.convert("L").resize((64, 36))
            gb = im_b.convert("L").resize((64, 36))
            a = list(ga.get_flattened_data() if hasattr(ga, "get_flattened_data") else ga.getdata())
            b = list(gb.get_flattened_data() if hasattr(gb, "get_flattened_data") else gb.getdata())
        if not a or len(a) != len(b):
            return 0.0
        total_diff = sum(abs(x - y) for x, y in zip(a, b))
        return round((total_diff / (len(a) * 255.0)) * 100.0, 1)
    except Exception:
        return 0.0


def is_skydive_active() -> bool:
    with _ACTIVE_LOCK:
        return _ACTIVE_PILOT


def _double_esc_pressed(esc_times: list[float]) -> bool:
    """Detect two quick Escape key presses (within 0.7s) without hooking globally."""
    try:
        state = ctypes.windll.user32.GetAsyncKeyState(0x1B)
        if state & 0x0001:
            now = time.monotonic()
            esc_times.append(now)
            if len(esc_times) >= 2 and (esc_times[-1] - esc_times[-2]) <= 0.70:
                return True
            if len(esc_times) > 4:
                del esc_times[:-2]
    except Exception:
        pass
    return False


def _physical_to_logical_rect(px1: int, py1: int, px2: int, py2: int) -> tuple[int, int, int, int]:
    """Map physical virtual-desktop pixels onto Qt logical coordinates when PyQt GUI exists."""
    try:
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None and app.primaryScreen() is not None:
            dpr = max(1.0, float(app.primaryScreen().devicePixelRatio() or 1.0))
            return (int(round(px1 / dpr)), int(round(py1 / dpr)), int(round(px2 / dpr)), int(round(py2 / dpr)))
    except Exception:
        pass
    return (px1, py1, px2, py2)


async def _grab_jpeg_for_vision(context: ToolContext) -> tuple[bytes, int, int, tuple[int, int, int, int]]:
    guard = getattr(context, "capture_guard", None)
    if guard is not None:
        async with guard():
            shot = await asyncio.to_thread(capture_full_screen, 0)
    else:
        shot = await asyncio.to_thread(capture_full_screen, 0)
    vscreen = await asyncio.to_thread(_virtual_screen)
    path = shot.get("path")
    try:
        with Image.open(path) as img:
            raw_w, raw_h = img.size
            scale = min(1.0, 1600 / max(raw_w, raw_h))
            img_w, img_h = max(1, int(round(raw_w * scale))), max(1, int(round(raw_h * scale)))
            resized = img.resize((img_w, img_h), Image.Resampling.LANCZOS) if scale < 1.0 else img
            buf = io.BytesIO()
            resized.convert("RGB").save(buf, format="JPEG", quality=84, optimize=True)
            return buf.getvalue(), img_w, img_h, vscreen
    finally:
        discard_capture(path)


def _resolve_background_hwnd(target: str, fallback_hwnd: int | None) -> tuple[int | None, str]:
    """Find a visible non-Hero window handle to drive in the background without stealing the mouse."""
    own_pid = os.getpid()
    needle = (target or "").strip().lower()
    if needle:
        matches: list[tuple[int, str]] = []

        def _enum_cb(hwnd: int, _extra) -> bool:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                return True
            if pid == own_pid:
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            if needle in title.lower():
                matches.append((hwnd, title))
            return True

        win32gui.EnumWindows(_enum_cb, None)
        if matches:
            return matches[0]
        return None, ""
    if fallback_hwnd and win32gui.IsWindow(fallback_hwnd) and not win32gui.IsIconic(fallback_hwnd):
        return fallback_hwnd, (win32gui.GetWindowText(fallback_hwnd) or "").strip()
    return None, ""


def _capture_window_jpeg_sync(hwnd: int) -> tuple[bytes, int, int, tuple[int, int, int, int]]:
    """Capture a specific window offscreen using PrintWindow (works even behind other windows)."""
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w = max(1, right - left)
    h = max(1, bottom - top)
    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc_dc, w, h)
    save_dc.SelectObject(bmp)
    try:
        # PW_RENDERFULLCONTENT (2) captures Chromium/Electron/Modern Windows cleanly
        ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
        if not ok:
            ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)
        bmp_info = bmp.GetInfo()
        bmp_bits = bmp.GetBitmapBits(True)
        img = Image.frombuffer("RGB", (bmp_info["bmWidth"], bmp_info["bmHeight"]), bmp_bits, "raw", "BGRX", 0, 1)
    finally:
        win32gui.DeleteObject(bmp.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(hwnd, hwnd_dc)

    if not ok:
        raise RuntimeError("Window could not be captured offscreen.")
    scale = min(1.0, 1600 / max(w, h))
    img_w, img_h = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    resized = img.resize((img_w, img_h), Image.Resampling.LANCZOS) if scale < 1.0 else img
    buf = io.BytesIO()
    resized.save(buf, format="JPEG", quality=84, optimize=True)
    return buf.getvalue(), img_w, img_h, (left, top, w, h)


def _post_background_input_sync(
    hwnd: int,
    step: dict,
    *,
    win_rect: tuple[int, int, int, int],
    img_size: tuple[int, int],
) -> bool:
    """Post clicks, scroll, typing, or key presses directly to hwnd WITHOUT moving the physical mouse."""
    left, top, width, height = win_rect
    img_w, img_h = img_size
    act = str(step.get("action") or "").strip().lower()
    raw_x, raw_y = step.get("x"), step.get("y")

    target_hwnd = hwnd
    cx, cy = width // 2, height // 2
    if raw_x is not None and raw_y is not None:
        sx = left + int(round(float(raw_x) * (width / img_w)))
        sy = top + int(round(float(raw_y) * (height / img_h)))
        try:
            cx0, cy0 = win32gui.ScreenToClient(hwnd, (sx, sy))
            child = ctypes.windll.user32.RealChildWindowFromPoint(hwnd, wintypes.POINT(cx0, cy0))
            if child and win32gui.IsWindow(child):
                target_hwnd = child
                cx, cy = win32gui.ScreenToClient(child, (sx, sy))
            else:
                cx, cy = cx0, cy0
        except Exception:
            cx, cy = sx - left, sy - top
    else:
        sx, sy = left + cx, top + cy

    lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
    post = ctypes.windll.user32.PostMessageW

    if act in {"click", "double_click", "right_click", "move"}:
        post(target_hwnd, 0x0200, 0, lparam)  # WM_MOUSEMOVE
        if act == "click":
            post(target_hwnd, 0x0201, 1, lparam)  # WM_LBUTTONDOWN
            time.sleep(0.03)
            post(target_hwnd, 0x0202, 0, lparam)  # WM_LBUTTONUP
        elif act == "double_click":
            for _ in range(2):
                post(target_hwnd, 0x0201, 1, lparam)
                post(target_hwnd, 0x0202, 0, lparam)
            post(target_hwnd, 0x0203, 1, lparam)  # WM_LBUTTONDBLCLK
            post(target_hwnd, 0x0202, 0, lparam)
        elif act == "right_click":
            post(target_hwnd, 0x0204, 2, lparam)  # WM_RBUTTONDOWN
            time.sleep(0.03)
            post(target_hwnd, 0x0205, 0, lparam)  # WM_RBUTTONUP
        return True

    if act == "type":
        if raw_x is not None and raw_y is not None:
            post(target_hwnd, 0x0201, 1, lparam)
            post(target_hwnd, 0x0202, 0, lparam)
            time.sleep(0.04)
        for ch in str(step.get("text") or ""):
            post(target_hwnd, 0x0102, ord(ch), 0)  # WM_CHAR
            time.sleep(0.006)
        return True

    if act == "key":
        vk = _VK_MAP.get(str(step.get("text") or "").strip().lower())
        if vk:
            post(target_hwnd, 0x0100, vk, 0)  # WM_KEYDOWN
            time.sleep(0.02)
            post(target_hwnd, 0x0101, vk, 0)  # WM_KEYUP
        return True

    if act == "scroll":
        direction = str(step.get("text") or "down").strip().lower()
        delta = 120 if direction == "up" else -120
        wparam = ((delta & 0xFFFF) << 16)
        sc_lparam = ((sy & 0xFFFF) << 16) | (sx & 0xFFFF)
        post(target_hwnd, 0x020A, wparam, sc_lparam)  # WM_MOUSEWHEEL
        return True

    if act == "wait":
        time.sleep(0.6)
        return True
    return False


def _overlay_enabled(context: ToolContext) -> bool:
    feats = getattr(context, "features", None)
    if feats is None:
        return True
    return bool(getattr(feats, "skydive_overlay", True))


def _emit_overlay(context: ToolContext, action: str, payload: dict | None = None) -> None:
    fn = getattr(context, "overlay_control", None)
    if callable(fn):
        try:
            fn(action, payload or {})
        except Exception:
            log.debug("Overlay dispatch failed", exc_info=True)


async def _plan_next_step(context: ToolContext, payload: bytes, goal: str, history: list[str], img_size: tuple[int, int]) -> dict:
    planner = getattr(context, "vision_planner", None)
    if callable(planner):
        return await planner(payload, goal, history, image_size=img_size)
    provider = getattr(context, "gemini", None)
    if provider is not None:
        return await provider.plan_screen_step(payload, goal, history, image_size=img_size)
    raise RuntimeError("No vision model available (set Gemini API, OpenAI-compatible endpoint, or Ollama vision).")


async def skydive_overlay(
    context: ToolContext,
    action: str = "highlight",
    target: str = "",
    label: str = "",
    duration_sec: float = 5.0,
) -> dict:
    """Highlight an item on screen with a glowing click-through box, or clear/stop overlays."""
    act = (action or "highlight").strip().lower()
    if act in {"clear", "hide"}:
        _emit_overlay(context, "clear")
        return {"action": "clear", "verified": True, "final_reply": "Cleared screen highlights."}
    if act == "stop":
        request_skydive_stop()
        _emit_overlay(context, "clear")
        return {"action": "stop", "verified": True, "final_reply": "Stopped Skydive and cleared highlights."}

    desc = str(target or "").strip()
    if not desc:
        return {"error": "Tell me what to point out on your screen."}

    provider = getattr(context, "gemini", None)
    ms = int(round(min(20.0, max(1.0, float(duration_sec or 5.0))) * 1000))
    if not _VISUAL_ONLY_RE.search(desc) and (provider is None or context.target_hwnd):
        try:
            uia_hit = await asyncio.to_thread(uia_find_element, desc, int(context.target_hwnd or 0), 85)
        except Exception:
            uia_hit = None
        if uia_hit and uia_hit.get("rect"):
            rx, ry, rw, rh = uia_hit["rect"]
            lx1, ly1, lx2, ly2 = _physical_to_logical_rect(rx, ry, rx + rw, ry + rh)
            tag = str(label or uia_hit.get("label") or desc).strip()
            _emit_overlay(context, "highlight", {"rect": (lx1, ly1, lx2, ly2), "label": tag, "duration_ms": ms})
            return {
                "action": "highlight",
                "target": desc,
                "label": tag,
                "rect": [lx1, ly1, lx2, ly2],
                "verified": True,
                "source": "uia",
                "final_reply": f"Highlighted {tag} on your screen.",
            }

    if provider is None:
        return {"error": "Screen highlight needs a Gemini API key set in Settings (or an accessible UI control name)."}

    try:
        payload, img_w, img_h, (left, top, width, height) = await _grab_jpeg_for_vision(context)
    except Exception:
        return {"error": "Couldn't grab the screen."}

    try:
        found = await provider.locate_region(payload, desc, image_size=(img_w, img_h))
    except Exception:
        return {"error": f"Couldn't spot '{desc}' on your screen."}
    if not found:
        return {"error": f"Didn't see '{desc}' on your screen right now."}

    sx1 = left + int(round(found.get("x1", found["x"] - 28) * (width / img_w)))
    sy1 = top + int(round(found.get("y1", found["y"] - 18) * (height / img_h)))
    sx2 = left + int(round(found.get("x2", found["x"] + 28) * (width / img_w)))
    sy2 = top + int(round(found.get("y2", found["y"] + 18) * (height / img_h)))
    lx1, ly1, lx2, ly2 = _physical_to_logical_rect(sx1, sy1, sx2, sy2)
    tag = str(label or found.get("label") or desc).strip()
    _emit_overlay(context, "highlight", {"rect": (lx1, ly1, lx2, ly2), "label": tag, "duration_ms": ms})
    return {
        "action": "highlight",
        "target": desc,
        "label": tag,
        "rect": [lx1, ly1, lx2, ly2],
        "verified": True,
        "final_reply": f"Highlighted {tag} on your screen.",
    }


def _run_step_input_sync(
    step: dict,
    *,
    vscreen: tuple[int, int, int, int],
    img_size: tuple[int, int],
    fallback_hwnd: int | None,
    allow_terminals: bool,
) -> tuple[int, int] | None:
    """Execute one mouse/keyboard step via pyautogui (Drive Mode). Returns expected cursor pos when moved."""
    left, top, width, height = vscreen
    img_w, img_h = img_size
    act = str(step.get("action") or "").strip().lower()
    raw_x, raw_y = step.get("x"), step.get("y")
    px = _clamp(left + float(raw_x) * (width / img_w), left, left + width - 1) if raw_x is not None else None
    py = _clamp(top + float(raw_y) * (height / img_h), top, top + height - 1) if raw_y is not None else None

    if act in {"click", "double_click", "right_click", "move"} and px is not None and py is not None:
        pyautogui.moveTo(px, py, duration=0.14)
        if act == "click":
            pyautogui.click(px, py)
        elif act == "double_click":
            pyautogui.doubleClick(px, py)
        elif act == "right_click":
            pyautogui.rightClick(px, py)
        return (px, py)

    if act == "type":
        text = str(step.get("text") or "")
        if px is not None and py is not None:
            pyautogui.click(px, py)
            time.sleep(0.08)
        _foreground_guard(fallback=fallback_hwnd, allow_terminals=allow_terminals)
        pyautogui.write(text, interval=0.015)
        return (px, py) if px is not None and py is not None else None

    if act == "key":
        k = str(step.get("text") or "").strip().lower()
        if k in _KEYS:
            _foreground_guard(fallback=fallback_hwnd, allow_terminals=allow_terminals)
            pyautogui.press(k)
        return None

    if act == "hotkey":
        combo = [part.strip().lower() for part in str(step.get("text") or "").split("+") if part.strip()]
        if combo:
            _foreground_guard(fallback=fallback_hwnd, allow_terminals=allow_terminals)
            pyautogui.hotkey(*combo)
        return None

    if act == "scroll":
        direction = str(step.get("text") or "down").strip().lower()
        clicks = 450 if direction == "up" else -450
        if px is not None and py is not None:
            pyautogui.moveTo(px, py, duration=0.08)
        pyautogui.scroll(clicks)
        return (px, py) if px is not None and py is not None else None

    if act == "wait":
        time.sleep(0.8)
    return None


async def skydive_pilot(
    context: ToolContext,
    goal: str,
    max_steps: int = 8,
    mode: str = "drive",
    target: str = "",
) -> dict:
    """Freefall / Skydive desktop autopilot supporting 'drive', 'background', 'dry_run', and 'guide' modes."""
    global _ACTIVE_PILOT
    goal_clean = str(goal or "").strip()
    if not goal_clean:
        return {"error": "Tell me what you want me to do on your screen."}

    run_mode = (mode or "drive").strip().lower().replace("-", "_")
    if run_mode not in {"drive", "background", "dry_run", "guide"}:
        run_mode = "drive"

    if getattr(context, "gemini", None) is None and getattr(context, "vision_planner", None) is None:
        return {"error": "Visual autopilot needs a Gemini key, OpenAI/OpenRouter endpoint, or Ollama vision model."}

    bg_hwnd: int | None = None
    bg_title = ""
    if run_mode == "background":
        bg_hwnd, bg_title = await asyncio.to_thread(_resolve_background_hwnd, target, context.target_hwnd)
        if not bg_hwnd:
            return {"error": f"Couldn't find an open non-minimized window{f' matching {target!r}' if target else ''} for Background Mode."}

    steps_limit = max(1, min(15, int(max_steps or (4 if run_mode in {"dry_run", "guide"} else 8))))
    allow_terminals = not safety_guards_enabled(context)
    with _ACTIVE_LOCK:
        if _ACTIVE_PILOT:
            return {"error": "Skydive is already running another task right now."}
        _ACTIVE_PILOT = True
    _ABORT_EVENT.clear()
    try:
        ctypes.windll.user32.GetAsyncKeyState(0x1B)
    except Exception:
        pass

    esc_times: list[float] = []
    history_steps: list[str] = []
    last_cursor: tuple[int, int] | None = None
    last_step_sig: tuple | None = None
    repeat_count = 0
    prev_payload: bytes | None = None
    last_diff_pct: float | None = None
    overlay_on = _overlay_enabled(context)

    try:
        for step_idx in range(1, steps_limit + 1):
            if _ABORT_EVENT.is_set() or _double_esc_pressed(esc_times):
                return {"stopped": True, "mode": run_mode, "steps": len(history_steps), "final_reply": "Stopped Skydive right away."}

            if run_mode == "drive" and last_cursor is not None:
                try:
                    cx, cy = pyautogui.position()
                    if abs(cx - last_cursor[0]) > 165 or abs(cy - last_cursor[1]) > 165:
                        return {
                            "stopped": True,
                            "mode": run_mode,
                            "steps": len(history_steps),
                            "final_reply": "Paused — looked like you grabbed the mouse.",
                        }
                except Exception:
                    pass

            tag_mode = {"background": "Background", "dry_run": "Dry Run", "guide": "Guide"}.get(run_mode, "Skydive")
            if overlay_on:
                _emit_overlay(context, "banner", {"text": f"{tag_mode} · Step {step_idx}/{steps_limit} · Press Esc twice to stop"})

            try:
                if run_mode == "background" and bg_hwnd is not None:
                    payload, img_w, img_h, vscreen = await asyncio.to_thread(_capture_window_jpeg_sync, bg_hwnd)
                else:
                    payload, img_w, img_h, vscreen = await _grab_jpeg_for_vision(context)
            except Exception:
                return {"error": f"Couldn't capture the {'target window' if run_mode == 'background' else 'screen'}."}

            if _ABORT_EVENT.is_set() or _double_esc_pressed(esc_times):
                return {"stopped": True, "mode": run_mode, "steps": len(history_steps), "final_reply": "Stopped Skydive right away."}

            if prev_payload is not None:
                last_diff_pct = await asyncio.to_thread(_jpeg_diff_pct, prev_payload, payload)
                if history_steps and last_diff_pct >= 1.5 and "verified:" not in history_steps[-1]:
                    history_steps[-1] = f"{history_steps[-1]} [verified screen changed {last_diff_pct:.1f}%]"
                elif history_steps and last_diff_pct < 1.5 and "screen unchanged" not in history_steps[-1]:
                    history_steps[-1] = f"{history_steps[-1]} [screen unchanged {last_diff_pct:.1f}%]"
            prev_payload = payload

            step_goal = goal_clean
            if last_diff_pct is not None:
                if last_diff_pct >= 1.5:
                    step_goal += (
                        f"\n[Screen verification: previous step CHANGED the screen (~{last_diff_pct:.1f}% diff). "
                        "Inspect carefully — if the goal is now fully completed, return status='done'; otherwise take the next step.]"
                    )
                else:
                    step_goal += (
                        f"\n[Screen verification WARNING: previous step caused almost NO change (~{last_diff_pct:.1f}% diff). "
                        "Do NOT blindly repeat the same click. Check whether the page is still loading ('wait'), scroll, or click a different visible control.]"
                    )
            probe_h = int(bg_hwnd or context.target_hwnd or 0)
            if probe_h and win32gui.IsWindow(probe_h):
                try:
                    els = await asyncio.to_thread(uia_list_elements, probe_h, 24)
                    vl, vt, vw, vh = vscreen
                    if els and vw > 0 and vh > 0:
                        hints: list[str] = []
                        for el in els:
                            nm = (el.get("name") or el.get("id") or "").strip()
                            if not nm:
                                continue
                            sx = int(round((int(el["cx"]) - vl) * (img_w / vw)))
                            sy = int(round((int(el["cy"]) - vt) * (img_h / vh)))
                            if 0 <= sx < img_w and 0 <= sy < img_h:
                                hints.append(f"{el['type']} '{nm[:32]}' @({sx},{sy})")
                            if len(hints) >= 14:
                                break
                        if hints:
                            step_goal = f"{goal_clean}\n[Live UI controls on target window: {'; '.join(hints)}]"
                except Exception:
                    pass

            try:
                plan = await _plan_next_step(context, payload, step_goal, history_steps, (img_w, img_h))
            except Exception:
                return {"error": "Couldn't figure out the next step on screen."}

            status = str(plan.get("status") or "stuck").strip().lower()
            reason = str(plan.get("reason") or "").strip()

            if status == "done":
                if run_mode == "dry_run":
                    lines = "\n".join(f"{i}. {s}" for i, s in enumerate(history_steps, 1))
                    reply = f"Dry-run preview (nothing clicked):\n{lines}" if lines else (reason or "Nothing needs clicking.")
                else:
                    reply = reason or "Done on your screen."
                return {
                    "verified": True,
                    "mode": run_mode,
                    "steps": len(history_steps),
                    "history": history_steps,
                    "final_reply": reply,
                }

            if status in {"stuck", "need_user"}:
                if plan.get("x") is not None and plan.get("y") is not None and overlay_on:
                    left, top, width, height = vscreen
                    rx = left + int(round(float(plan["x"]) * (width / img_w)))
                    ry = top + int(round(float(plan["y"]) * (height / img_h)))
                    lx1, ly1, lx2, ly2 = _physical_to_logical_rect(rx - 32, ry - 20, rx + 32, ry + 20)
                    _emit_overlay(context, "highlight", {"rect": (lx1, ly1, lx2, ly2), "label": reason or "Your turn", "duration_ms": 4500})
                return {"error": reason or "Couldn't finish that part — please take over from here."}

            # Draw overlay cursor / preview box
            left, top, width, height = vscreen
            if overlay_on and plan.get("x") is not None and plan.get("y") is not None:
                cx_phys = left + int(round(float(plan["x"]) * (width / img_w)))
                cy_phys = top + int(round(float(plan["y"]) * (height / img_h)))
                px1 = left + int(round(float(plan.get("x1") or (plan["x"] - 28)) * (width / img_w)))
                py1 = top + int(round(float(plan.get("y1") or (plan["y"] - 18)) * (height / img_w)))
                px2 = left + int(round(float(plan.get("x2") or (plan["x"] + 28)) * (width / img_w)))
                py2 = top + int(round(float(plan.get("y2") or (plan["y"] + 18)) * (height / img_h)))
                lx1, ly1, lx2, ly2 = _physical_to_logical_rect(px1, py1, px2, py2)
                lcx, lcy, _, _ = _physical_to_logical_rect(cx_phys, cy_phys, cx_phys, cy_phys)
                prefix = "DRY RUN · " if run_mode == "dry_run" else ("GUIDE · " if run_mode == "guide" else "")
                banner_txt = f"{tag_mode} · Step {step_idx}/{steps_limit}: {reason or plan.get('action')}"
                if run_mode in {"drive", "background"}:
                    _emit_overlay(context, "cursor", {"x": lcx, "y": lcy, "tag": "BG" if run_mode == "background" else "Hero", "banner": banner_txt})
                _emit_overlay(
                    context,
                    "highlight",
                    {
                        "rect": (lx1, ly1, lx2, ly2),
                        "label": f"{prefix}{reason or plan.get('action') or 'Next step'}",
                        "banner": banner_txt,
                        "duration_ms": 4000 if run_mode in {"dry_run", "guide"} else 1400,
                    },
                )
                await asyncio.sleep(0.28)

            # Guide Mode: show first/next step clearly without touching OS input
            if run_mode == "guide":
                step_desc = reason or f"{plan.get('action')} at ({plan.get('x')}, {plan.get('y')})"
                return {
                    "verified": True,
                    "mode": "guide",
                    "steps": 1,
                    "history": [step_desc],
                    "final_reply": f"Guide highlighted on screen: {step_desc}",
                }

            # Dry-Run Mode: simulate planned action in history, never execute real OS input
            if run_mode == "dry_run":
                px_txt = f"({plan.get('x')}, {plan.get('y')})"
                step_desc = f"[DRY RUN] {plan.get('action')}: {reason or plan.get('text') or px_txt}"
                history_steps.append(step_desc)
                await asyncio.sleep(0.2)
                continue

            cur_sig = (
                str(plan.get("action") or "").strip().lower(),
                plan.get("x"),
                plan.get("y"),
                str(plan.get("text") or ""),
            )
            if cur_sig == last_step_sig:
                repeat_count += 1
                if repeat_count >= 3:
                    return {
                        "error": f"Stalled repeating the same step ({cur_sig[0]}) with no screen change — please take over from here.",
                        "steps": len(history_steps),
                    }
            else:
                last_step_sig = cur_sig
                repeat_count = 1

            if _ABORT_EVENT.is_set() or _double_esc_pressed(esc_times):
                return {"stopped": True, "mode": run_mode, "steps": len(history_steps), "final_reply": "Stopped Skydive right away."}

            if run_mode == "background" and bg_hwnd is not None:
                ok = await asyncio.to_thread(
                    _post_background_input_sync,
                    bg_hwnd,
                    plan,
                    win_rect=vscreen,
                    img_size=(img_w, img_h),
                )
                if not ok:
                    return {"error": reason or "Couldn't send that action to the background window."}
            else:
                try:
                    moved = await asyncio.to_thread(
                        _run_step_input_sync,
                        plan,
                        vscreen=vscreen,
                        img_size=(img_w, img_h),
                        fallback_hwnd=context.target_hwnd,
                        allow_terminals=allow_terminals,
                    )
                    if moved is not None:
                        last_cursor = moved
                except Exception:
                    return {"error": reason or "Couldn't click or type on that window."}

            act_name = str(plan.get("action") or "").strip().lower()
            history_steps.append(f"{act_name}: {reason or plan.get('text') or 'ok'}")
            if act_name == "wait":
                await asyncio.sleep(1.4)
            elif act_name in {"click", "double_click", "key", "hotkey"}:
                await asyncio.sleep(0.9)
            else:
                await asyncio.sleep(0.5)

        if run_mode == "dry_run":
            lines = "\n".join(f"{i}. {s}" for i, s in enumerate(history_steps, 1))
            return {
                "verified": True,
                "mode": "dry_run",
                "steps": len(history_steps),
                "history": history_steps,
                "final_reply": f"Dry-run preview (nothing clicked):\n{lines}" if lines else "Dry-run complete.",
            }
        mode_note = f" in background ({bg_title})" if run_mode == "background" and bg_title else " on screen"
        return {
            "verified": True,
            "mode": run_mode,
            "steps": len(history_steps),
            "history": history_steps,
            "final_reply": f"Finished {len(history_steps)} step(s){mode_note}" + (f" ({history_steps[-1]})." if history_steps else "."),
        }
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_PILOT = False
        _ABORT_EVENT.clear()
        if overlay_on and run_mode not in {"dry_run", "guide"}:
            _emit_overlay(context, "clear")
