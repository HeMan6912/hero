"""Capture the Hero HUD window to a PNG (live screen grab via mss)."""

from __future__ import annotations

import os
import sys
import time

import ctypes
import mss
import win32gui

try:  # match the app's per-monitor DPI awareness so window rects are physical px
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("TEMP", "."), "hero-ui.png")
HOTKEY = "ctrl+space"


def find_hud():
    found = []

    def _enum(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and "Hero" in win32gui.GetWindowText(hwnd):
            found.append(hwnd)

    win32gui.EnumWindows(_enum, None)
    return found[0] if found else None


hwnd = find_hud()
if hwnd is None:
    import keyboard

    keyboard.press(HOTKEY)
    time.sleep(2.0)
    hwnd = find_hud()

if hwnd is None:
    print("HUD window not visible")
    sys.exit(2)

left, top, right, bottom = win32gui.GetWindowRect(hwnd)
print("rect:", (left, top, right, bottom))
with mss.mss() as sct:
    shot = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
    mss.tools.to_png(shot.rgb, shot.size, output=OUT)
print("saved", OUT, shot.size)
