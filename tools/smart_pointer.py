"""Opensky-inspired smart mouse pointer mechanics for Hero (Windows).

Ported directly from Opensky's ``app/pointer.js``:
1. ``wait_pointer_free()``: never clicks while the user is holding a mouse button (waits up to 5s).
2. ``borrow_pointer(target, act, rest_ms)``: saves the user's cursor, moves to target,
   waits ``rest_ms`` so the app notices it, re-aligns once if needed, executes ``act`` once,
   and restores the cursor back to where the user's hand would have left it.
3. ``WHEEL_REST_MS = 100``: prevents Chrome/Electron from double-counting a wheel scroll
   when the cursor arrived less than ~45 ms earlier.
4. ``hover_pointer(target)``: moves the real cursor smoothly and leaves it there so menus stay open.
"""

from __future__ import annotations

import ctypes
import math
import time
from typing import Callable, TypeVar

import pyautogui

T = TypeVar("T")

WHEEL_REST_MS = 100  # Chrome/Electron double-scroll guard on Windows
_VK_LBUTTON = 0x01
_VK_RBUTTON = 0x02
_VK_MBUTTON = 0x04


def is_mouse_button_held() -> bool:
    """Return True if any primary mouse button is physically held down."""
    try:
        user32 = ctypes.windll.user32
        return any((user32.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in (_VK_LBUTTON, _VK_RBUTTON, _VK_MBUTTON))
    except Exception:
        return False


def wait_pointer_free(timeout_sec: float = 5.0, poll_sec: float = 0.05) -> bool:
    """Wait until no mouse button is held down (returns False if still held at timeout)."""
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    while time.monotonic() < deadline:
        if not is_mouse_button_held():
            return True
        time.sleep(poll_sec)
    return not is_mouse_button_held()


def _compute_restore_pos(home: tuple[int, int], target: tuple[int, int], now: tuple[int, int]) -> tuple[int, int]:
    """Preserve small hand drift during a pointer loan (mirrors Opensky's pointer.js)."""
    hx, hy = now[0] - target[0], now[1] - target[1]
    if math.hypot(hx, hy) > 200.0 or (now[0] == home[0] and now[1] == home[1]):
        hx, hy = 0, 0
    return (int(round(home[0] + hx)), int(round(home[1] + hy)))


def borrow_pointer(
    x: int,
    y: int,
    act: Callable[[], T],
    *,
    rest_ms: int = 10,
    restore: bool = True,
    wait_free: bool = True,
    driver=None,
) -> T:
    """Borrow the cursor to perform ``act`` at ``(x, y)``, then restore the user's cursor."""
    drv = driver if driver is not None else pyautogui
    if wait_free and not wait_pointer_free(timeout_sec=5.0):
        raise RuntimeError("Paused · You are holding a mouse button.")

    home_p = drv.position()
    home = (int(home_p[0]), int(home_p[1])) if isinstance(home_p, tuple) else (int(home_p.x), int(home_p.y))
    target = (int(x), int(y))

    drv.moveTo(target[0], target[1], duration=0.0)
    try:
        if rest_ms > 0:
            time.sleep(rest_ms / 1000.0)
        if is_mouse_button_held():
            raise RuntimeError("Paused · You took control of the mouse.")
        # Re-align once if the cursor drifted slightly during rest_ms.
        cur_p = drv.position()
        cur = (int(cur_p[0]), int(cur_p[1])) if isinstance(cur_p, tuple) else (int(cur_p.x), int(cur_p.y))
        if cur != target:
            drv.moveTo(target[0], target[1], duration=0.0)
        result = act()
        time.sleep(0.015)
        return result
    finally:
        if restore:
            try:
                now_p = drv.position()
                now = (int(now_p[0]), int(now_p[1])) if isinstance(now_p, tuple) else (int(now_p.x), int(now_p.y))
                rx, ry = _compute_restore_pos(home, target, now)
                drv.moveTo(rx, ry, duration=0.0)
            except Exception:
                # Admin/UAC windows can block restoring the pointer; the action still succeeded.
                pass


def hover_pointer(x: int, y: int, *, wait_free: bool = True, duration: float = 0.08, driver=None) -> None:
    """Move the real cursor to ``(x, y)`` and leave it there so hover menus stay open."""
    drv = driver if driver is not None else pyautogui
    if wait_free and not wait_pointer_free(timeout_sec=5.0):
        raise RuntimeError("Paused · You are holding a mouse button.")
    drv.moveTo(int(x), int(y), duration=duration)
