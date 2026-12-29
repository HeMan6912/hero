"""Fast, direct Win32 ctypes input & safety engine for Hero (Windows).

Ported from Opensky's app/native.js & app/controls/map.js — 100% Python stdlib,
zero external installs, zero user confirmation prompts:
- Direct SendInput for clicks, wheel scrolls, and keyboard events
- 1x1 ClipCursor pin during clicks to prevent hand-drift misclicks
- SM_SWAPBUTTON handling for left-handed mouse button configs
- Extended scan codes for arrows, Home/End, PageUp/PageDown, Delete, Win
- Browser-aware Shift+Enter for newlines in Chrome/Firefox/Edge windows
- IME safety for Japanese/Traditional Chinese input methods
- Process integrity level check (reports admin/elevated targets clearly)
- DWM extended visible frame bounds helper
- Opensky-style secret/token redaction (clean_control_name)
- Background UIA pre-warm so the first tap has no cold-start delay
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import re
import threading
import time
from contextlib import contextmanager

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Win32 Constants & Structs
# ---------------------------------------------------------------------------

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_SWAPBUTTON = 23
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25
DWMWA_EXTENDED_FRAME_BOUNDS = 9

WM_IME_CONTROL = 0x0283
IMC_GETOPENSTATUS = 5
IMC_SETOPENSTATUS = 6

_EXTENDED_VKS = frozenset({
    33, 34, 35, 36,   # PgUp, PgDn, End, Home
    37, 38, 39, 40,   # Left, Up, Right, Down
    45, 46,           # Insert, Delete
    91, 92,           # LWin, RWin
})

_MOD_VKS = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "meta": 0x5B,
}

_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wt.DWORD),
        ("u", _INPUT_UNION),
    ]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hwndActive", wt.HWND),
        ("hwndFocus", wt.HWND),
        ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND),
        ("hwndMoveSize", wt.HWND),
        ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32
_advapi32 = ctypes.windll.advapi32
_dwmapi = ctypes.windll.dwmapi
_imm32 = ctypes.windll.imm32

_OWN_INTEGRITY: int | None = None


def _is_mocked(fn) -> bool:
    mod = getattr(type(fn), "__module__", "") or ""
    return "mock" in mod.lower()


# ---------------------------------------------------------------------------
# 1. Process Integrity / Admin-Window Detection (no prompts, clear error)
# ---------------------------------------------------------------------------

def get_process_integrity(pid: int) -> int | None:
    """Return Windows Mandatory Integrity Level RID for ``pid`` (e.g. 0x2000 Medium, 0x3000 High)."""
    if not pid or pid <= 0:
        return None
    hproc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not hproc:
        return None
    htok = wt.HANDLE()
    try:
        if not _advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htok)):
            return None
        buf = (ctypes.c_ubyte * 96)()
        ret_len = wt.DWORD(0)
        if not _advapi32.GetTokenInformation(
            htok, TOKEN_INTEGRITY_LEVEL, buf, ctypes.sizeof(buf), ctypes.byref(ret_len)
        ):
            return None
        end = int(ret_len.value)
        if 12 <= end <= 96:
            return int.from_bytes(bytes(buf[end - 4 : end]), "little")
        return None
    except Exception:
        return None
    finally:
        if htok.value:
            _kernel32.CloseHandle(htok)
        _kernel32.CloseHandle(hproc)


def get_own_integrity() -> int | None:
    global _OWN_INTEGRITY
    if _OWN_INTEGRITY is None:
        _OWN_INTEGRITY = get_process_integrity(os.getpid())
    return _OWN_INTEGRITY


def check_elevation_access(hwnd: int) -> None:
    """Raise RuntimeError if ``hwnd`` belongs to a higher-integrity (Admin/UAC) process."""
    if not hwnd:
        return
    own = get_own_integrity()
    if own is None:
        return
    pid = wt.DWORD(0)
    _user32.GetWindowThreadProcessId(wt.HWND(int(hwnd)), ctypes.byref(pid))
    if not pid.value or pid.value == os.getpid():
        return
    target = get_process_integrity(int(pid.value))
    if target is not None and target > own:
        raise RuntimeError(
            "Target window is running as Administrator — Windows blocks input from non-elevated apps."
        )


def is_swapped_buttons() -> bool:
    """True when Windows mouse buttons are swapped (left-handed setting)."""
    try:
        return bool(_user32.GetSystemMetrics(SM_SWAPBUTTON))
    except Exception:
        return False


def get_visible_frame(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return (x, y, width, height) of the visible window frame using DWM (ignores invisible resize borders)."""
    if not hwnd:
        return None
    rect = wt.RECT()
    try:
        hr = _dwmapi.DwmGetWindowAttribute(
            wt.HWND(int(hwnd)),
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    except Exception:
        pass
    try:
        if _user32.GetWindowRect(wt.HWND(int(hwnd)), ctypes.byref(rect)):
            if rect.right > rect.left and rect.bottom > rect.top:
                return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    except Exception:
        pass
    return None


def _focused_hwnd() -> int:
    try:
        info = _GUITHREADINFO()
        info.cbSize = ctypes.sizeof(info)
        if _user32.GetGUIThreadInfo(0, ctypes.byref(info)):
            return int(info.hwndFocus or info.hwndActive or 0)
    except Exception:
        pass
    return int(_user32.GetForegroundWindow() or 0)


def is_browser_focused() -> bool:
    """True when the keyboard focus is inside a Chromium or Firefox window."""
    hwnd = _focused_hwnd()
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(128)
    _user32.GetClassNameW(wt.HWND(hwnd), buf, 128)
    return bool(re.match(r"^(?:Chrome_|Mozilla)", buf.value or ""))


# ---------------------------------------------------------------------------
# 2. Direct Win32 SendInput (Cursor Pin + Click + Wheel + Key + Unicode)
# ---------------------------------------------------------------------------

def _to_abs_virtual(x: int, y: int) -> tuple[int, int]:
    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    ax = int(round(((x - vx) * 65535.0) / max(1, vw - 1)))
    ay = int(round(((y - vy) * 65535.0) / max(1, vh - 1)))
    return (max(0, min(65535, ax)), max(0, min(65535, ay)))


def _send_inputs(items: list[_INPUT]) -> int:
    arr = (_INPUT * len(items))(*items)
    sent = _user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))
    return int(sent)


def _mouse_input(dx: int, dy: int, flags: int, data: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.u.mi = _MOUSEINPUT(dx=dx, dy=dy, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _key_input(vk: int, down: bool, unicode_char: int | None = None) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    if unicode_char is not None:
        flags = KEYEVENTF_UNICODE | (0 if down else KEYEVENTF_KEYUP)
        inp.u.ki = _KEYBDINPUT(wVk=0, wScan=int(unicode_char) & 0xFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
    else:
        scan = int(_user32.MapVirtualKeyW(int(vk), 0)) & 0xFF
        flags = (KEYEVENTF_EXTENDEDKEY if int(vk) in _EXTENDED_VKS else 0) | (0 if down else KEYEVENTF_KEYUP)
        inp.u.ki = _KEYBDINPUT(wVk=int(vk), wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


@contextmanager
def pin_cursor(x: int, y: int):
    """Confine cursor to a 1x1 pixel rect during click so hand drift cannot misclick."""
    rect = wt.RECT(int(x), int(y), int(x) + 1, int(y) + 1)
    pinned = False
    try:
        pinned = bool(_user32.ClipCursor(ctypes.byref(rect)))
        yield pinned
    finally:
        if pinned:
            try:
                _user32.ClipCursor(None)
            except Exception:
                pass


_DPI_READY = False


def ensure_dpi_aware() -> None:
    """Ensure physical-pixel Win32 coordinates match mss screenshots on scaled displays."""
    global _DPI_READY
    if _DPI_READY:
        return
    _DPI_READY = True
    try:
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def send_click(
    x: int,
    y: int,
    button: str = "left",
    count: int = 1,
    modifiers: list[str] | tuple[str, ...] = (),
    hwnd: int = 0,
    pin: bool = True,
) -> None:
    """Send a fast, DPI-accurate native Win32 mouse click with cursor settle & pin."""
    ensure_dpi_aware()
    if hwnd:
        check_elevation_access(hwnd)

    btn = (button or "left").strip().lower()
    swapped = is_swapped_buttons()
    if btn == "right":
        down_flag, up_flag = (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP) if swapped else (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
    elif btn == "middle":
        down_flag, up_flag = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        down_flag, up_flag = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if swapped else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)

    n_clicks = max(1, min(3, int(count)))
    mod_vks = [_MOD_VKS[m.lower()] for m in modifiers if m and m.lower() in _MOD_VKS]

    def _fire_pinned() -> None:
        _user32.SetCursorPos(int(x), int(y))
        # Give Chrome / Explorer / context menus time to register cursor arrival
        time.sleep(0.02)
        if mod_vks:
            _send_inputs([_key_input(vk, True) for vk in mod_vks])
            time.sleep(0.01)
        try:
            for i in range(n_clicks):
                if _send_inputs([_mouse_input(0, 0, down_flag)]) != 1:
                    raise RuntimeError("Windows blocked mouse input (check if the target window is elevated).")
                time.sleep(0.025)
                if _send_inputs([_mouse_input(0, 0, up_flag)]) != 1:
                    raise RuntimeError("Windows blocked mouse input (check if the target window is elevated).")
                if i + 1 < n_clicks:
                    time.sleep(0.04)
        finally:
            if mod_vks:
                _send_inputs([_key_input(vk, False) for vk in reversed(mod_vks)])

    if pin:
        with pin_cursor(x, y):
            _fire_pinned()
    else:
        _fire_pinned()


def send_scroll(dy: int, dx: int = 0) -> None:
    """Send direct Win32 mouse wheel scroll (positive dy = up, negative dy = down)."""
    events: list[_INPUT] = []
    if dy:
        events.append(_mouse_input(0, 0, MOUSEEVENTF_WHEEL, data=int(dy) & 0xFFFFFFFF))
    if dx:
        events.append(_mouse_input(0, 0, MOUSEEVENTF_HWHEEL, data=int(dx) & 0xFFFFFFFF))
    if events:
        _send_inputs(events)


def send_key(vk: int, down: bool = True) -> None:
    """Send a single Win32 virtual key press or release with extended scan code support."""
    _send_inputs([_key_input(int(vk), bool(down))])


def press_chord(*vks: int) -> None:
    """Press and safely release a key chord (e.g. Shift+Enter)."""
    events = [_key_input(int(vk), True) for vk in vks]
    events.extend(_key_input(int(vk), False) for vk in reversed(vks))
    _send_inputs(events)


@contextmanager
def _literal_ime():
    """Temporarily turn off JP/TW IME open status so Enter confirms text rather than candidate."""
    restore = None
    try:
        hwnd = _focused_hwnd()
        if hwnd:
            tid = _user32.GetWindowThreadProcessId(wt.HWND(hwnd), None)
            hkl = _user32.GetKeyboardLayout(tid)
            lang = int(hkl) & 0xFFFF
            if lang in (0x0411, 0x0404):
                ime_wnd = _imm32.ImmGetDefaultIMEWnd(wt.HWND(hwnd))
                if ime_wnd:
                    res = wt.DWORD(0)
                    _user32.SendMessageTimeoutW(
                        wt.HWND(ime_wnd), WM_IME_CONTROL, IMC_GETOPENSTATUS, 0, 2, 100, ctypes.byref(res)
                    )
                    if res.value:
                        _user32.SendMessageTimeoutW(
                            wt.HWND(ime_wnd), WM_IME_CONTROL, IMC_SETOPENSTATUS, 0, 2, 100, ctypes.byref(res)
                        )
                        restore = ime_wnd
    except Exception:
        pass
    try:
        yield
    finally:
        if restore:
            try:
                res = wt.DWORD(0)
                _user32.SendMessageTimeoutW(
                    wt.HWND(restore), WM_IME_CONTROL, IMC_SETOPENSTATUS, 1, 2, 100, ctypes.byref(res)
                )
            except Exception:
                pass


def type_text_native(text: str) -> None:
    """Type Unicode text via SendInput, turning newlines into Shift+Enter inside browsers."""
    if not text:
        return
    in_browser = is_browser_focused()
    with _literal_ime():
        batch: list[_INPUT] = []
        for ch in text:
            if ch == "\n" and in_browser:
                if batch:
                    _send_inputs(batch)
                    batch.clear()
                press_chord(0x10, 0x0D)  # Shift + Enter
            else:
                code = ord(ch)
                batch.append(_key_input(0, True, unicode_char=code))
                batch.append(_key_input(0, False, unicode_char=code))
        if batch:
            _send_inputs(batch)


# ---------------------------------------------------------------------------
# 3. Opensky-Style Secret / Token Redaction (before sending UI names to AI)
# ---------------------------------------------------------------------------

_CTRL_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SECRET_PREFIX_RE = re.compile(r"\b(?:sk-|gh[pousr]_|xox[baprs]-|bearer\b|otp\b)", re.IGNORECASE)
_SENSITIVE_VALUE_RE = re.compile(
    r"(?:@|://|www\.|\b(?:password|passcode|secret|token|api[ _-]?key|verification code)\b|[\w-]{26}|(?:\d[ -]?){6})",
    re.IGNORECASE,
)


def clean_control_name(name: str) -> str:
    """Return a sanitized UI control name, or empty string if it looks like a secret/OTP/URL/email."""
    if not isinstance(name, str):
        return ""
    s = name.strip()
    if not s or len(s) > 96:
        return ""
    if _CTRL_CONTROL_RE.search(s):
        return ""
    if _SECRET_PREFIX_RE.search(s) or _SENSITIVE_VALUE_RE.search(s):
        return ""
    return re.sub(r"\s+", " ", s)


# ---------------------------------------------------------------------------
# 4. Background UIA Pre-Warm (eliminates first-tap cold-load penalty)
# ---------------------------------------------------------------------------

_PREWARM_STARTED = False


def prewarm_uia_async() -> None:
    """Warm up Hero's native UIA helper in the background once at startup."""
    global _PREWARM_STARTED
    if _PREWARM_STARTED:
        return
    _PREWARM_STARTED = True

    def _run() -> None:
        t0 = time.monotonic()
        try:
            from tools.system_actions import _ensure_system_helper

            _ensure_system_helper()
            log.info("UIA helper pre-warmed in %.0f ms", (time.monotonic() - t0) * 1000)
        except Exception as exc:
            log.debug("UIA pre-warm skipped: %s", exc)

    threading.Thread(target=_run, name="hero-uia-prewarm", daemon=True).start()
