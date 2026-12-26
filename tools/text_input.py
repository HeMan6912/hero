"""Confirmed, clipboard-free literal Unicode input to one external window."""
from __future__ import annotations

import asyncio
import ctypes
import ntpath
import re
import threading
import unicodedata
from dataclasses import dataclass

import psutil
import win32gui
import win32process

from core.events import ToolCall
from tools.system_actions import _eligible_window, _focus_window, _target_window
from tools.tool_registry import ToolContext, safety_guards_enabled

# Fixed-width Windows types are essential: ULONG_PTR alone is pointer-sized.
WORD = ctypes.c_uint16
DWORD = ctypes.c_uint32
LONG = ctypes.c_int32
ULONG_PTR = ctypes.c_size_t
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
_MAX_CHARACTERS = 4000
_BATCH_CHARACTERS = 8
_INPUT_LOCK = threading.Lock()


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", LONG), ("dy", LONG), ("mouseData", DWORD),
                ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD),
                ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", DWORD), ("data", _INPUTUNION)]


_TERMINAL_PROCESSES = frozenset({
    "cmd", "command", "commandprompt", "powershell", "powershell_ise", "pwsh",
    "windowsterminal", "windowsterminalpreview", "wt", "terminal", "conhost",
    "openconsole", "mintty", "bash", "wsl", "wslhost", "putty", "puttytel",
    "wezterm", "wezterm-gui", "wezterm-mux-server", "alacritty", "kitty",
    "conemu", "conemu64", "conemuc", "conemuc64", "console", "console2",
    "consolez", "hyper", "tabby", "terminus", "terminator", "xterm", "rxvt",
    "urxvt", "ttermpro", "ttermpro64", "teraterm", "mobaxterm", "securecrt",
    "sh", "zsh", "dash", "fish", "ksh", "csh", "tcsh", "nu", "nushell",
    "busybox", "ssh", "telnet", "ubuntu", "debian", "kali", "git-bash",
})
_TERMINAL_CLASSES = frozenset({"consolewindowclass", "cascadia_hosting_window_class",
                               "virtualconsoleclass", "mintty"})
_MODIFIERS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Control, Alt, Windows.


@dataclass(frozen=True)
class _Target:
    hwnd: int
    pid: int
    process: str
    created: float
    title: str


def _validate_text(text: str) -> str | None:
    if not isinstance(text, str) or not text:
        return "Literal text must be a nonempty string."
    if len(text) > _MAX_CHARACTERS:
        return "Literal text must contain at most 4000 characters."
    # Also reject Unicode line/paragraph separators and invisible format controls.
    if any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in text):
        return "Control characters, newlines, tabs and UTF-16 surrogates are not allowed."
    try:
        text.encode("utf-16-le", errors="strict")
    except UnicodeError:
        return "Literal text contains invalid UTF-16 surrogates."
    return None


def _inspect_window(hwnd: int, *, allow_terminals: bool = False) -> tuple[_Target | None, str | None]:
    try:
        if not hwnd or not _eligible_window(hwnd):
            return None, "The target is not an eligible external window. No input was sent."
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError("Missing process identity")
        process = psutil.Process(pid)
        name = process.name()
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Missing process name")
        if not allow_terminals:
            stem = ntpath.splitext(ntpath.basename(name.strip()))[0].casefold()
            if stem in _TERMINAL_PROCESSES or stem.startswith(("conemu", "mobaxterm")):
                return None, "Typing into terminal or shell host processes is not allowed. No input was sent."
            if win32gui.GetClassName(hwnd).casefold() in _TERMINAL_CLASSES:
                return None, "Typing into terminal windows is not allowed. No input was sent."
        title = win32gui.GetWindowText(hwnd)
        if not isinstance(title, str) or not title.strip() or title.strip().casefold() in {"hero", "hero hud", "hud"}:
            return None, "The target is not an eligible external window. No input was sent."
        created = process.create_time()
        if not isinstance(created, (int, float)) or created <= 0:
            raise ValueError("Missing process lifetime")
        return _Target(hwnd, pid, name.casefold(), created, title), None
    except Exception:
        return None, "Could not identify the target window and process safely. No input was sent."


def _resolve_target(context: ToolContext, target: str) -> tuple[_Target | None, str | None]:
    try:
        hwnd, error = _target_window(context, target)
        if error or not hwnd:
            return None, error or "No eligible target window was found. No input was sent."
        return _inspect_window(hwnd, allow_terminals=not safety_guards_enabled(context))
    except Exception:
        return None, "Could not resolve an external target window safely. No input was sent."


def _unicode_inputs(text: str):
    encoded = text.encode("utf-16-le", errors="strict")
    events = (INPUT * len(encoded))()  # Two input events per UTF-16 code unit.
    for index in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[index:index + 2], "little")
        for offset, flags in ((0, KEYEVENTF_UNICODE), (1, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)):
            events[index + offset].type = INPUT_KEYBOARD
            events[index + offset].ki = KEYBDINPUT(0, unit, flags, 0, 0)
    return events


def _native_api():
    # Load and configure only in the worker, after approval. No clipboard API.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = (ctypes.c_uint32, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = ctypes.c_uint32
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_int16
    return user32


def _result(text: str, *, error: str | None = None, sent: int = 0,
            target_verified: bool = False, uncertain: bool = False, **details) -> dict:
    total = len(text.encode("utf-16-le")) if text else 0
    completed = 0
    boundary = 0
    for char in text:
        boundary += 4 if ord(char) > 0xFFFF else 2
        if boundary > sent:
            break
        completed += 1
    counts = (f"Windows accepted {sent}/{total} input events "
              f"({completed} complete character sequences); the app's effect is not verified.")
    if uncertain:
        counts += " Additional events from the failed native call may have been sent; their count is unknown."
    reply = f"{error} {counts}" if error else f"Unicode input sent for {len(text)} characters; the app's effect is not verified. No Enter or Tab was pressed."
    win_title = str(details.get("window") or "").strip()
    user_reply = error if error else (f"Typed that into {win_title}." if win_title else "Done, I typed that in.")
    result = {"verified": False, "target_verified": target_verified,
              "requested_characters": len(text), "characters_sent": completed,
              "input_events_requested": total, "input_events_sent": sent,
              "utf16_units_sent": sent // 2, "input_count_uncertain": uncertain,
              "status": "partial" if error and (sent or uncertain) else "stopped" if error else "input_sent",
              "final_reply": reply, "user_reply": user_reply, **details}
    if error:
        result["error"] = error
    return result


def _send_text(approved: _Target, text: str, stop: threading.Event, allow_terminals: bool = False) -> dict:
    sent = 0
    target_verified = False
    if not _INPUT_LOCK.acquire(blocking=False):
        return _result(text, error="Another literal-input request is running. No input was sent.")
    try:
        current, error = _inspect_window(approved.hwnd, allow_terminals=allow_terminals)
        if error or current != approved or stop.is_set():
            return _result(text, error="The approved target changed or is unavailable. No input was sent.")
        user32 = _native_api()
        if not _focus_window(approved.hwnd):
            return _result(text, error="Could not focus the approved target. No input was sent.")
        for start in range(0, len(text), _BATCH_CHARACTERS):
            # Do not split a Unicode scalar (its surrogate pairs stay in one batch).
            events = _unicode_inputs(text[start:start + _BATCH_CHARACTERS])
            current, error = _inspect_window(approved.hwnd, allow_terminals=allow_terminals)
            if stop.is_set() or error or current != approved:
                return _result(text, error="Stopped: the approved target changed or became unavailable. No retry was attempted.", sent=sent)
            if any(user32.GetAsyncKeyState(key) & 0x8000 for key in _MODIFIERS):
                return _result(text, error="Stopped: a modifier key is held. No retry was attempted.", sent=sent)
            # Last native check before every SendInput call; never refocus mid-stream.
            if win32gui.GetForegroundWindow() != approved.hwnd:
                return _result(text, error="Stopped: foreground focus changed. No retry was attempted.", sent=sent)
            target_verified = True
            try:
                accepted = user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
            except Exception:
                return _result(text, error="Native SendInput failed. No retry or fallback was attempted.",
                               sent=sent, target_verified=True, uncertain=True)
            if not isinstance(accepted, int) or not 0 <= accepted <= len(events):
                return _result(text, error="Native SendInput returned an invalid count. No retry was attempted.",
                               sent=sent, target_verified=True, uncertain=True)
            sent += accepted
            if accepted != len(events):
                return _result(text, error="Stopped: Windows accepted only part of a batch (possibly blocked by UIPI). No retry or fallback was attempted.",
                               sent=sent, target_verified=True, native_error=ctypes.get_last_error())
        current, error = _inspect_window(approved.hwnd, allow_terminals=allow_terminals)
        if stop.is_set() or error or current != approved or win32gui.GetForegroundWindow() != approved.hwnd:
            return _result(text, error="Input sending finished, but the approved target is no longer focused. The saved target was not updated.", sent=sent)
        return _result(text, sent=sent, target_verified=True, window=approved.title)
    except Exception:
        return _result(text, error="Native window/input checks failed. No retry or fallback was attempted.",
                       sent=sent, target_verified=target_verified)
    finally:
        _INPUT_LOCK.release()


async def type_text(context: ToolContext, text: str, target: str = "") -> dict:
    """Send only reviewed literal Unicode packets; never verify application state."""
    error = _validate_text(text)
    if error:
        return _result("", error=error)
    if not isinstance(target, str):
        return _result(text, error="The window target must be a string. No input was sent.")
    approved, error = await asyncio.to_thread(_resolve_target, context, target)
    if error or approved is None:
        return _result(text, error=error or "No safe target window was identified.")
    features = getattr(context, "features", None)
    if bool(getattr(features, "confirm_before_typing", False)):
        preview = repr(text[:80]) + (" (preview truncated)" if len(text) > 80 else "")
        message = (f"Hero wants to send {len(text)} characters to window {approved.title!r} "
                   f"({approved.process}).\n\nPreview: {preview}\n\n"
                   "This is literal typing and may replace selected text. No Enter or Tab is pressed; "
                   "no submission keys are sent. The clipboard is not touched. Allow? (Default: No)")
        try:
            allowed = await context.ask_confirmation("Confirm literal text input", message)
        except Exception:
            return _result(text, error="Confirmation failed. No input was sent.")
        # Fail closed for missing confirmation and anything other than explicit True.
        if allowed is not True:
            return _result(text, error="Literal typing cancelled. No input was sent.", declined=True)
    allow_terminals = not safety_guards_enabled(context)
    stop = threading.Event()
    try:
        send_args = (approved, text, stop, True) if allow_terminals else (approved, text, stop)
        result = await asyncio.to_thread(_send_text, *send_args)
    finally:
        # A cancelled async caller must not leave a worker sending later batches.
        stop.set()
    if "error" not in result and result.get("target_verified"):
        context.target_hwnd = approved.hwnd
        if context.set_target:
            try:
                context.set_target(approved.hwnd)
            except Exception:
                result["target_saved"] = False
                result["final_reply"] += " The target callback could not be updated."
    return result


def match_type_text(text: str, image_paths: list[str] | None = None) -> ToolCall | None:
    """Match only whole-message `type "literal"` or `type "literal" in "title"`.

    Backslashes are literal, not escapes. No unquoted prose, chains, or attached
    content is routed; the async handler still requires explicit confirmation.
    """
    if image_paths or not isinstance(text, str):
        return None
    match = re.fullmatch(r'(?i:type) "([^"\r\n]*)"(?: (?i:in) "([^"\r\n]+)")?', text.strip(" "))
    if not match or _validate_text(match[1]) or (match[2] is not None and not match[2].strip()):
        return None
    return ToolCall(name="type_text", args={"text": match[1], "target": match[2] or ""})
