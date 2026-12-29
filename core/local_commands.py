"""Pure, conservative whole-message routing for common desktop commands.

No native imports, configuration, I/O, or state belong here. Ambiguous prose is
left to the normal conversation path rather than guessed into an action.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from core.events import ToolCall


ACTION_TOOLS = frozenset({
    "control_system", "control_window", "send_shortcut", "open_item",
    "web_search", "launch_application", "manage_window_state",
    "camera_action", "whatsapp_action", "play_music", "read_screen_text",
    "mouse_click", "mouse_drag", "mouse_scroll", "type_keys", "click_object",
    "clear_text", "type_text", "clipboard_action", "optimize_system", "memory_fact",
    "timer_reminder", "get_pc_diagnostics", "get_weather",
    "network_diagnostics", "web_research", "organize_folder", "voice_control",
    "capture_screen", "quick_notes", "read_local_file", "manage_process", "hero_ui", "hero_settings",
    "macro_action", "arduino_tool", "calculator_convert", "project_summary",
    "record_screen", "pick_color", "media_toolkit", "qr_tool",
    "translate_screen_or_text", "manage_files", "send_hotkey", "launch_workspace",
    "save_screen_image", "bluetooth_devices", "wifi_devices", "audio_devices", "schedule_action",
    "inspect_pc", "pc_control", "skydive_pilot", "skydive_overlay", "coding_sessions", "shorts_mode", "handsfree_mode",
    "find_and_act", "quick_media_pdf", "app_shortcuts", "autopilot_routine", "command_pack",
    "check_my_computer", "opensky_label", "repeat_scroll", "workflow_runner", "multiclick_loop", "draw_on_paint", "paint_mode", "macro_recorder", "open_in_context",
})

# Deliberately finite: arbitrary "open ..." must never become an executable.
_APPS = frozenset({
    "calculator", "calc", "notepad", "vscode", "vs code", "code", "visual studio code",
    "chrome", "google chrome", "chrome browser", "google chrome browser",
    "edge", "microsoft edge", "msedge", "firefox",
    "explorer", "file explorer", "terminal", "windows terminal",
    "cmd", "command prompt", "cmd prompt",
    "powershell", "task manager", "taskmgr", "paint", "mspaint", "windows paint",
    "spotify", "word", "excel", "outlook", "camera", "whatsapp",
    "photos", "windows photos", "photos app",
    "brave", "brave browser",
    "antigravity", "antigravity ide", "antigravity id",
    "anti-gravity", "anti-gravity ide", "anti-gravity id",
    "ai", "my ai", "comet", "comet browser",
    "my phone", "phone link", "start my phone", "phone",
    "hpa", "hpa assistant", "minecraft game",
})
_ITEMS = frozenset({
    "desktop", "documents", "downloads", "pictures", "music", "videos",
    "home", "this pc", "recycle bin", "settings", "setting", "windows settings",
    "system", "system settings", "about", "about settings", "about pc", "pc specs",
    "display", "display settings", "brightness settings",
    "night light", "night light settings", "night-light settings",
    "sound", "sound settings", "volume settings", "audio settings", "volume mixer", "app volume",
    "notifications", "notification settings", "focus", "focus settings", "focus assist", "do not disturb",
    "power", "power settings", "power and battery", "sleep settings", "battery", "battery settings", "battery saver",
    "storage", "storage settings", "disk space", "nearby sharing", "multitasking", "multitasking settings",
    "activation", "activation settings", "troubleshoot", "troubleshooter", "troubleshoot settings",
    "recovery", "recovery settings", "reset pc", "projecting", "cast settings", "remote desktop settings", "clipboard settings",
    "bluetooth", "bluetooth settings", "bluetooth devices", "devices", "devices settings",
    "printers", "printer settings", "printers and scanners", "scanners",
    "mouse settings", "touchpad", "touchpad settings", "keyboard settings", "typing settings",
    "pen settings", "autoplay", "autoplay settings", "usb settings", "camera settings", "phone link settings",
    "network", "network settings", "internet settings", "wifi", "wi-fi", "wifi settings", "wi-fi settings",
    "ethernet", "ethernet settings", "vpn", "vpn settings", "hotspot", "mobile hotspot", "hotspot settings",
    "airplane mode", "airplane mode settings", "proxy", "proxy settings", "data usage", "dial-up", "advanced network settings",
    "personalization", "personalize", "personalization settings", "wallpaper", "wallpaper settings",
    "background", "background settings", "colors", "color settings", "dark mode", "dark mode settings", "light mode",
    "themes", "theme settings", "lock screen", "lock screen settings", "start menu settings", "taskbar", "taskbar settings",
    "fonts", "font settings", "dynamic lighting",
    "apps", "apps settings", "installed apps", "apps and features", "default apps", "default apps settings",
    "startup", "startup apps", "startup settings", "offline maps", "optional features", "video playback", "apps for websites",
    "accounts", "account settings", "accounts settings", "your info", "email accounts",
    "sign-in options", "sign in options", "pin settings", "fingerprint settings", "windows hello",
    "family settings", "other users", "backup", "windows backup", "work or school",
    "date and time", "time settings", "time and language", "language", "language settings", "region", "region settings", "speech settings",
    "gaming", "gaming settings", "game bar", "game mode", "game captures",
    "accessibility", "accessibility settings", "ease of access", "narrator settings", "magnifier settings",
    "captions", "live captions", "high contrast", "color filters", "voice access",
    "privacy", "privacy settings", "security", "security settings", "windows security", "windows defender", "defender",
    "antivirus", "virus protection", "location privacy", "location settings", "camera privacy", "microphone privacy",
    "developer", "developer settings", "for developers", "find my device", "device encryption", "bitlocker",
    "windows update", "update settings", "updates", "update history", "advanced update", "windows insider", "delivery optimization",
    # Windows Software Controls, Control Panel Applets & Admin Consoles
    "control panel", "device manager", "disk management", "partitions", "services", "windows services",
    "registry editor", "regedit", "task scheduler", "event viewer", "group policy", "gpedit",
    "local security policy", "secpol", "computer management", "windows firewall", "defender firewall", "firewall", "firewall settings",
    "certificate manager", "certificates", "tpm", "tpm management", "shared folders",
    "resource monitor", "resmon", "performance monitor", "perfmon", "system information", "msinfo32",
    "system configuration", "msconfig", "directx", "dxdiag", "disk cleanup",
    "programs and features", "uninstall", "uninstall apps", "add or remove programs",
    "network connections", "network adapters", "adapter settings",
    "sound control panel", "audio devices", "playback devices", "recording devices",
    "power options", "power plan", "edit power plan", "system properties", "environment variables",
    "mouse properties", "internet options", "date and time control", "region control",
    "credential manager", "color management", "user accounts control", "netplwiz",
    "component services", "character map", "on-screen keyboard", "osk", "magnifier",
    "remote desktop", "mstsc", "windows tools", "administrative tools", "memory diagnostic",
    "snipping tool", "microsoft store", "store", "clock", "alarms", "xbox",
    "startup folder", "apps folder", "installed apps folder", "printers folder", "network connections folder",
    "my photos", "my codes", "codes", "arduino", "my docs", "study docs",
    "my veos", "my videos", "my files", "my edits", "tours", "tour photos",
    "movies", "musics", "my music", "youtube", "game codes", "games",
    "screen recordings", "screenshots", "camera roll", "captures", "hero captures",
    "gemini", "github", "gmail", "chatgpt", "perplexity", "google drive", "drive",
    "google chat", "gchat", "google meet", "google docs", "google sheets", "google calendar",
    "whatsapp web", "google", "reddit",
    "downloads folder", "documents folder", "pictures folder",
})
_CURRENT_WINDOW = frozenset({
    "", "window", "the window", "this window", "current window", "active window",
    "the current window", "the active window", "this", "it",
})
_SHORTCUTS = {
    "copy": "copy", "paste": "paste", "cut": "cut", "select all": "select_all",
    "undo": "undo", "redo": "redo", "save": "save", "find": "find",
    "refresh": "refresh", "zoom in": "zoom_in", "zoom out": "zoom_out",
    "reset zoom": "reset_zoom", "escape": "escape", "esc": "escape",
    "new file": "new_file", "new window": "new_window",
    "terminal": "toggle_terminal", "toggle terminal": "toggle_terminal",
    "history": "history", "downloads": "downloads", "bookmark": "bookmark",
}
_TABS = {
    "switch tabs": "next_tab", "switch tab": "next_tab", "next tab": "next_tab",
    "switch to next tab": "next_tab", "switch to the next tab": "next_tab",
    "previous tab": "previous_tab", "prev tab": "previous_tab",
    "switch to previous tab": "previous_tab", "switch to the previous tab": "previous_tab",
    "new tab": "new_tab", "open new tab": "new_tab", "open a new tab": "new_tab",
    "close tab": "close_tab", "close this tab": "close_tab",
    "close the tab": "close_tab", "reopen tab": "reopen_tab",
    "reopen closed tab": "reopen_tab", "reopen the closed tab": "reopen_tab",
}
# Reject quoted commands, negations, explanations, and chained requests even in
# otherwise free-form search queries. False negatives are safer than execution.
_UNSAFE = re.compile(
    r"[\"'`“”‘’\n\r;|<>]|&&|\b(?:and|then|also|but|not|never|don't|dont|"
    r"do not|without|instead|unless)\b", re.IGNORECASE,
)
_RADIO = r"(bluetooth|blutooth|bluettoth|wi-fi|wi fi|wifi)"

_PHONETIC_TYPOS = {
    r"\bphto\b": "photo",
    r"\bphtos\b": "photos",
    r"\bwhats\s+app\b": "whatsapp",
    r"\bwhat's\s+app\b": "whatsapp",
    r"\bwhatapp\b": "whatsapp",
    r"\bmesaged\b": "messaged",
    r"\bmesage\b": "message",
    r"\bcalclator\b": "calculator",
    r"\bcaculator\b": "calculator",
    r"\bcalulator\b": "calculator",
    r"\bchrom\b": "chrome",
    r"\bcrome\b": "chrome",
    r"\bcamra\b": "camera",
    r"\bcamara\b": "camera",
    r"\bblutooth\b": "bluetooth",
    r"\bbluettoh\b": "bluetooth",
    r"\bbluettoth\b": "bluetooth",
    r"\bspeacker\b": "speaker",
    r"\bblue\s+tooth\b": "bluetooth",
    r"\bnotepd\b": "notepad",
    r"\bnotepadd\b": "notepad",
    r"\banti-gravity\b": "antigravity",
    r"\banti\s+gravity\b": "antigravity",
    r"\bcmd\s+prompt\b": "cmd",
    r"\btas\s+manager\b": "task manager",
    r"\bloc\s+(pc|computer|screen|workstation)\b": r"lock \1",
    r"\bscreen\s+shot\b": "screenshot",
    r"\bscreensot\b": "screenshot",
    r"\bscreensht\b": "screenshot",
    r"\btae\b": "take",
    r"\bwatsapp\b": "whatsapp",
    r"\bcomt\b": "comet",
    r"\byoutbe\b": "youtube",
    r"\bvolum\b": "volume",
    r"\bbrightnes\b": "brightness",
}

_WAKE_WORDS = r"^(?:(?:hey|ok|okay|hi|hello|he)\s+hero|hero)\s*[,:;-]?\s*"
_OPENERS = (
    r"^(?:(?:can|could|would|will)\s+you(?:\s+please)?|"
    r"please(?:,)?(?:\s+(?:can|could)\s+you)?|kindly|just|help\s+me(?:\s+to)?|"
    r"i\s+want\s+to|i\s+need\s+to|i\s+want\s+you\s+to)\s*"
)
_FILLERS = r"(?:,\s*|\s+)(?:please|for\s+me|right\s+now|now)$"


def _clean_command_text(text: str) -> tuple[str, bool, bool]:
    """Clean and normalize command text. Returns (cleaned_cmd, is_url, is_question)."""
    question = text.rstrip().endswith("?")
    command = re.sub(r"\s+", " ", text.strip())

    for pattern, replacement in _PHONETIC_TYPOS.items():
        command = re.sub(pattern, replacement, command, flags=re.IGNORECASE)

    # Normalize coordinate commas and parens: "(500, 300)" -> "500 300"
    command = re.sub(r"\b(\d+)\s*,\s*(\d+)\b", r"\1 \2", command)
    command = re.sub(r"\(\s*(\d+)\s+(\d+)\s*\)", r"\1 \2", command)

    is_url = bool(
        re.match(
            r"(?:please,? )?(?:open |(?:make|create|generate )?qr(?: code)? (?:for )?)https?://",
            command,
            re.IGNORECASE,
        )
    )
    if not is_url:
        command = re.sub(r"[.!?]+$", "", command).strip()

    # Strip trailing conversational fillers
    command = re.sub(_FILLERS, "", command, flags=re.IGNORECASE).strip()

    # Strip wake words repeatedly
    while re.match(_WAKE_WORDS, command, flags=re.IGNORECASE):
        command = re.sub(_WAKE_WORDS, "", command, count=1, flags=re.IGNORECASE).strip()
    command = re.sub(r",?\s+hero$", "", command, flags=re.IGNORECASE).strip()

    # Strip conversational openers
    while re.match(_OPENERS, command, flags=re.IGNORECASE):
        command = re.sub(_OPENERS, "", command, count=1, flags=re.IGNORECASE).strip()

    # Strip trailing conversational fillers again
    command = re.sub(_FILLERS, "", command, flags=re.IGNORECASE).strip()
    command = command.strip(" ,:;-")

    return command, is_url, question


def _call(name: str, **args) -> ToolCall:
    return ToolCall(name=name, args=args)


def _window_target(target: str) -> str | None:
    if target in _CURRENT_WINDOW:
        return ""
    return target if target in _APPS else None


def match_local_command(text: str, image_paths: list[str] | None = None) -> ToolCall | None:
    """Return one exact tool invocation, or None; never execute anything.

    Attached content must go through the normal provider path.
    """
    if image_paths or not isinstance(text, str):
        return None
    raw_strip = text.strip()
    if raw_strip:
        raw_d = raw_strip.casefold().rstrip(".!? ")
        if raw_d in {"do not disturb on", "enable do not disturb", "turn on do not disturb", "dnd on"}:
            return _call("pc_control", action="notifications", target="off")
        if raw_d in {"do not disturb off", "disable do not disturb", "turn off do not disturb", "dnd off"}:
            return _call("pc_control", action="notifications", target="on")
        m_raw_hk = re.fullmatch(
            r"(?:press|hit|tap|push|send|hotkey)\s+(?:the\s+)?((?:win|windows|ctrl|control|alt|shift)(?:\s*(?:\+|plus)\s*[a-z0-9.,;\-=/\[\]]+)+)(?:\s+key)?",
            raw_strip.casefold().rstrip(" "),
        )
        if m_raw_hk:
            combo = re.sub(r"\s*(?:\+|plus)\s*", "+", m_raw_hk[1].strip())
            combo = combo.replace("windows", "win").replace("control", "ctrl").replace("escape", "esc").replace("return", "enter")
            return _call("send_hotkey", keys=combo)
        m_wf_save_pre = re.fullmatch(r"save\s+workflow\s+([a-zA-Z][a-zA-Z0-9_-]*)\s+(\[.+\])", raw_strip, flags=re.IGNORECASE)
        if m_wf_save_pre:
            try:
                import json as _json
                parsed_steps = _json.loads(m_wf_save_pre[2])
                if isinstance(parsed_steps, list) and all(isinstance(s, str) for s in parsed_steps):
                    return ToolCall(name="workflow_runner", args={"action": "save", "name": m_wf_save_pre[1], "steps": parsed_steps})
            except Exception:
                pass
        if raw_strip:
            _lr = raw_strip.casefold().rstrip(" .!?")
            if _lr in {"stop recording", "stop macro", "finish recording", "save recording"}:
                return ToolCall(name="macro_recorder", args={"action": "stop"})
            _open_in_map = {
                "open in terminal": "terminal",
                "open terminal here": "terminal",
                "terminal here": "terminal",
                "open this in terminal": "terminal",
                "open folder in terminal": "terminal",
                "open in windows terminal": "terminal",
                "open in powershell": "powershell",
                "open powershell here": "powershell",
                "powershell here": "powershell",
                "open in cmd": "cmd",
                "open cmd here": "cmd",
                "cmd here": "cmd",
                "open in command prompt": "cmd",
                "open in vscode": "vscode",
                "open in vs code": "vscode",
                "open in code": "vscode",
                "open this in vscode": "vscode",
                "open this in vs code": "vscode",
                "open folder in vscode": "vscode",
                "open folder in vs code": "vscode",
                "open in antigravity": "antigravity",
                "open this in antigravity": "antigravity",
                "open in cursor": "cursor",
                "open this in cursor": "cursor",
                "copy folder path": "copy_path",
                "copy current path": "copy_path",
                "copy current folder path": "copy_path",
            }
            if _lr in _open_in_map:
                return ToolCall(name="open_in_context", args={"app": _open_in_map[_lr]})
            m_rec = re.fullmatch(r"record\s+macro(?:\s+as|\s+named)?(?:\s+([a-zA-Z0-9 _-]+))?", _lr)
            if m_rec:
                return ToolCall(name="macro_recorder", args={"action": "start", "name": (m_rec[1] or "").strip()})
            m_play_m = re.fullmatch(r"(?:play|replay|run)\s+macro(?:\s+([a-zA-Z0-9 _-]+))?", _lr)
            if m_play_m:
                return ToolCall(name="macro_recorder", args={"action": "play", "name": (m_play_m[1] or "").strip()})
            if _lr in {"list macros", "my macros", "show macros", "saved macros"}:
                return ToolCall(name="macro_recorder", args={"action": "list"})
            m_del_m = re.fullmatch(r"delete\s+macro\s+([a-zA-Z0-9 _-]+)", _lr)
            if m_del_m:
                return ToolCall(name="macro_recorder", args={"action": "delete", "name": m_del_m[1].strip()})
            try:
                from tools.paint_mode import match_paint_mode_command
                _pm_args = match_paint_mode_command(raw_strip)
                if _pm_args is not None:
                    return ToolCall(name="paint_mode", args=_pm_args)
            except Exception:
                pass
        m_paint_pre = re.fullmatch(
            r"(?:(?:analyse|analyze)\s+(?:the\s+)?screen[, ]+(?:and\s+)?)?(?:open\s+(?:ms\s*)?paint(?:\s+app)?\s+(?:and|then)\s+)?(?:draw|sketch|paint)\s+(.+?)\s+(?:on|in|inside|using|with)\s+(?:ms\s*)?paint(?:\s+app)?",
            raw_strip,
            flags=re.IGNORECASE,
        ) or re.fullmatch(
            r"open\s+(?:ms\s*)?paint(?:\s+app)?\s+(?:and|then)\s+(?:draw|sketch)\s+(.+)",
            raw_strip,
            flags=re.IGNORECASE,
        )
        if m_paint_pre and m_paint_pre[1].strip():
            return ToolCall(name="draw_on_paint", args={"subject": m_paint_pre[1].strip()})

        # If Paint is already open, route any "draw <shape/thing> [in the center]" straight to draw_on_paint!
        m_paint_open = re.fullmatch(
            r"(?:(?:analyse|analyze)\s+(?:the\s+)?screen[, ]+(?:and\s+)?)?(?:draw|sketch)\s+(.+)",
            raw_strip,
            flags=re.IGNORECASE,
        )
        if m_paint_open and m_paint_open[1].strip():
            try:
                from tools.paint_draw import _find_paint_hwnd
                if _find_paint_hwnd():
                    return ToolCall(name="draw_on_paint", args={"subject": m_paint_open[1].strip()})
            except Exception:
                pass
    if _UNSAFE.search(text):
        return None
    if raw_strip:
        low_math = raw_strip.casefold().rstrip("? ")
        if low_math.rstrip(".! ") in {
            "close hero", "quit hero", "exit hero", "stop hero",
            "close hero app", "quit hero app", "exit hero app",
        }:
            return _call("hero_ui", action="quit")

        # Shorts / Reels auto-scroll mode (alternates Gemini <-> Groq every 5s, weekly cleanup)
        _low_sr = low_math.rstrip(".! ")
        if _low_sr in {
            "shorts mode", "reels mode", "shorts and reels mode", "shorts or reels mode",
            "start shorts mode", "start reels mode", "enable shorts mode", "enable reels mode",
            "turn on shorts mode", "turn on reels mode", "open shorts mode", "open reels mode",
            "go to shorts mode", "go to reels mode", "start shorts and reels mode",
        }:
            return _call("shorts_mode", action="start")
        if _low_sr in {
            "exit shorts mode", "exit reels mode", "stop shorts mode", "stop reels mode",
            "turn off shorts mode", "turn off reels mode", "disable shorts mode", "disable reels mode",
            "exit the mode", "exit mode", "stop the mode", "close shorts mode", "close reels mode",
            "stop auto scroll", "stop auto scrolling", "stop shorts", "stop reels",
        }:
            return _call("shorts_mode", action="stop")
        if _low_sr in {"shorts mode status", "reels mode status", "is shorts mode on", "is reels mode on"}:
            return _call("shorts_mode", action="status")

        # Advanced Voice Mouse / Hands-Free PC Mode
        if _low_sr in {
            "hands free mode", "handsfree mode", "voice mouse mode", "voice mouse",
            "start hands free mode", "start handsfree mode", "start voice mouse",
            "start voice mouse mode", "turn on hands free mode", "turn on handsfree mode",
            "turn on voice mouse", "turn on voice mouse mode", "enable hands free mode",
            "enable voice mouse", "go to hands free mode", "go to voice mouse mode",
            "open hands free mode", "open voice mouse",
        }:
            return _call("handsfree_mode", action="start")
        if _low_sr in {
            "exit hands free mode", "exit handsfree mode", "stop hands free mode",
            "stop handsfree mode", "turn off hands free mode", "turn off handsfree mode",
            "disable hands free mode", "disable voice mouse", "exit voice mouse",
            "exit voice mouse mode", "stop voice mouse", "stop voice mouse mode",
            "turn off voice mouse", "turn off voice mouse mode",
        }:
            return _call("handsfree_mode", action="stop")
        if _low_sr in {"hands free mode status", "voice mouse status", "is hands free mode on"}:
            return _call("handsfree_mode", action="status")

        # App-aware smart shortcuts panel (#5)
        if _low_sr in {
            "app shortcuts", "smart shortcuts", "show shortcuts", "shortcuts for this app",
            "active app shortcuts", "what are the shortcuts", "cheat sheet", "shortcut panel",
        }:
            return _call("app_shortcuts", action="show")
        m_sc_for = re.fullmatch(r"(?:show\s+)?shortcuts\s+for\s+(.+)", _low_sr)
        if m_sc_for:
            return _call("app_shortcuts", action="show", app_name=m_sc_for[1].strip())

        # Autopilot routines quick list (#6)
        if _low_sr in {"my routines", "list routines", "show routines", "autopilot routines"}:
            return _call("autopilot_routine", action="list")

        # Opensky-ported features: check my computer, repeat scroll, floating label, workflows
        if _low_sr in {"check my computer", "check computer", "computer check", "hero check", "system readiness"}:
            return _call("check_my_computer")
        if _low_sr in {"a little more", "a bit more", "scroll a little more", "scroll a bit more", "scroll more", "little more"}:
            return _call("repeat_scroll")
        m_lbl = re.fullmatch(r"label\s+(.+)", raw_strip, flags=re.IGNORECASE)
        if m_lbl and len(m_lbl[1].strip()) <= 80:
            return _call("opensky_label", text=m_lbl[1].strip())
        if _low_sr in {"list workflows", "my workflows", "show workflows", "saved workflows"}:
            return _call("workflow_runner", action="list")
        m_wf_del = re.fullmatch(r"delete\s+workflow\s+([a-zA-Z0-9 _-]+)", _low_sr)
        if m_wf_del:
            return ToolCall(name="workflow_runner", args={"action": "delete", "name": m_wf_del[1].strip()})
        m_wf_run_with = re.fullmatch(r"run\s+workflow\s+([a-zA-Z0-9_-]+)\s+with\s+(.+)", raw_strip, flags=re.IGNORECASE)
        if m_wf_run_with:
            return ToolCall(name="workflow_runner", args={"action": "run", "name": m_wf_run_with[1], "value": m_wf_run_with[2].strip()})
        m_wf_run = re.fullmatch(r"run\s+workflow\s+([a-zA-Z0-9_-]+)", _low_sr)
        if m_wf_run:
            return ToolCall(name="workflow_runner", args={"action": "run", "name": m_wf_run[1]})

        m_mc = re.fullmatch(r"(?:multi[\s-]?click)\s+(.+)", raw_strip, flags=re.IGNORECASE)
        if m_mc and m_mc[1].strip():
            return ToolCall(name="multiclick_loop", args={"targets": m_mc[1].strip()})

        # Also support unambiguous File Explorer / Properties / options / toolbar commands in normal mode.
        try:
            from tools.handsfree_mode import match_normal_explorer_command

            _exp_args = match_normal_explorer_command(_low_sr)
            if _exp_args is not None:
                return _call("handsfree_mode", **_exp_args)
        except Exception:
            pass

        # Toggle Hero's own features: "go to dictate mode", "turn off dictate mode", "turn of dictate mode", "enable live talk"
        m_hero_toggle = re.fullmatch(
            r"(turn\s+off|turn\s+of|turn\s+on|switch\s+off|switch\s+of|switch\s+on|go\s+to|enter|start|exit|leave|stop|disable|enable|toggle|hide|show)\s+(?:the\s+|my\s+)?(?:hero\s+)?(.+?)(?:\s+in\s+hero|\s+feature|\s+setting)?",
            low_math.rstrip(".! "),
        )
        if m_hero_toggle:
            verb = re.sub(r"\s+", " ", m_hero_toggle[1]).strip()
            feat_key = m_hero_toggle[2].strip()
            hero_feat_map = {
                "dictate": "features.dictate_to_app",
                "dictate mode": "features.dictate_to_app",
                "dictation": "features.dictate_to_app",
                "dictation mode": "features.dictate_to_app",
                "dictate to app": "features.dictate_to_app",
                "live talk": "features.live_talk",
                "live talk mode": "features.live_talk",
                "continuous talk": "features.live_talk",
                "continuous talk mode": "features.live_talk",
                "clipboard history": "features.clipboard_history",
                "clipboard ai": "features.clipboard_ai",
                "custom macros": "features.custom_macros",
                "macros": "features.custom_macros",
                "timer pill": "features.timer_header_pill",
                "timer header pill": "features.timer_header_pill",
                "snip explain": "features.snip_explain",
                "doc reader": "features.doc_reader",
                "doc auto extract": "features.doc_auto_extract",
                "arduino helper": "features.arduino_helper",
                "autostart": "features.autostart_windows",
                "autostart windows": "features.autostart_windows",
                "confirm before typing": "features.confirm_before_typing",
                "typing confirmation": "features.confirm_before_typing",
                "idle memory unload": "features.idle_memory_unload",
                "offline math": "features.offline_math",
                "smart alerts": "features.smart_alerts",
                "safety guards": "features.safety_guards",
                "safety guard": "features.safety_guards",
                "mini orb": "features.mini_orb",
                "orb": "features.mini_orb",
                "skydive overlay": "features.skydive_overlay",
                "notch": "features.notch_island",
                "notch bar": "features.notch_island",
                "notch island": "features.notch_island",
                "live apps dot": "features.live_apps_dot",
                "apps dot": "features.live_apps_dot",
                "running apps dot": "features.live_apps_dot",
                "combine ai": "features.combine_ai",
                "combined ai": "features.combine_ai",
                "self training": "features.self_training",
                "self learning": "features.self_training",
                "wake word": "voice.wake_word_enabled",
                "wake": "voice.wake_word_enabled",
                "tts": "voice.tts_enabled",
                "voice reply": "voice.tts_enabled",
                "voice replies": "voice.tts_enabled",
                "speak replies": "voice.tts_enabled",
            }
            setting_path = hero_feat_map.get(feat_key)
            if setting_path and not (verb in {"show", "hide"} and setting_path == "features.notch_island"):
                if verb in {"go to", "enter", "start"} and setting_path != "features.dictate_to_app":
                    pass
                else:
                    if verb in {"turn off", "turn of", "switch off", "switch of", "disable", "hide", "exit", "leave", "stop"}:
                        val = "off"
                    elif verb in {"turn on", "switch on", "enable", "show", "go to", "enter", "start"}:
                        val = "on"
                    else:
                        val = "toggle"
                    return _call("hero_settings", setting=setting_path, value=val)
        _math_units = {
            "mm", "millimeter", "millimeters", "cm", "centimeter", "centimeters",
            "m", "meter", "meters", "km", "kilometer", "kilometers",
            "in", "inch", "inches", "ft", "foot", "feet", "yd", "yard", "yards",
            "mi", "mile", "miles", "mg", "g", "gram", "grams", "kg", "kilogram", "kilograms",
            "oz", "ounce", "ounces", "lb", "lbs", "pound", "pounds",
            "c", "celsius", "f", "fahrenheit", "k", "kelvin",
            "ms", "s", "sec", "secs", "second", "seconds", "min", "mins", "minute", "minutes",
            "h", "hr", "hrs", "hour", "hours", "d", "day", "days",
            "b", "byte", "bytes", "kb", "mb", "gb", "tb", "m/s", "mps", "km/h", "kmh", "kph", "mph",
        }
        if re.fullmatch(r"-?\d+(?:\.\d+)?\s*%\s*of\s*-?\d+(?:\.\d+)?", low_math):
            return _call("calculator_convert", expression=low_math)
        m_unit = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*([a-z/]+)\s+(?:to|in|as)\s+([a-z/]+)", low_math)
        if m_unit and m_unit[2] in _math_units and m_unit[3] in _math_units:
            return _call("calculator_convert", expression=low_math)
        m_calc = re.fullmatch(r"(?:(?:calculate|compute|evaluate|eval)|(?:what is|what's))\s+([0-9+\-*/().%\s^]+)", low_math)
        if m_calc and re.search(r"[+\-*/^%]", m_calc[1]):
            return _call("calculator_convert", expression=m_calc[1].strip())
        m_proj = re.fullmatch(r"(?:project summary|summarize project|inspect project)(?: of| for)? (.+)", raw_strip, flags=re.IGNORECASE)
        if m_proj:
            return _call("project_summary", folder=m_proj[1].strip())
        if re.fullmatch(r"[0-9\s().^*+/-]+", low_math) and re.search(r"\d", low_math) and re.search(r"[+\-*/^]", low_math) and not re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}", low_math):
            return _call("calculator_convert", expression=low_math)
    command, is_url, question = _clean_command_text(text)
    lower = command.casefold()
    is_hotkey = bool(re.fullmatch(r"(?:press|hit|send|hotkey)\s+[a-z0-9]+(?:\+[a-z0-9]+)+", lower))
    if not lower or (not is_url and not is_hotkey and re.search(r"[,!?&+:]|\.\s|\s/\s", command)):
        return None

    delayed_call = _match_delayed_command(lower)
    if delayed_call is not None:
        return delayed_call

    # Bluetooth devices list/scan/connect/disconnect
    if re.fullmatch(r"(?:list|show|scan|check|find|available|nearby|my)?\s*(?:available |nearby |paired )?(?:bluetooth|bt) devices", lower) or lower in {"scan bluetooth", "look for bluetooth devices"}:
        act = "scan" if any(w in lower for w in ("scan", "available", "nearby", "look", "find")) else "list"
        return _call("bluetooth_devices", action=act)
    m_bt_conn = re.fullmatch(
        r"(?:connect|pair) (?:to )?(?:bluetooth|bt)(?: device)?(?: to)? (.+)|connect (?:to )?(.+?) (?:bluetooth|bt)(?: device)?",
        lower,
    )
    if m_bt_conn:
        dev = (m_bt_conn[1] or m_bt_conn[2] or "").strip()
        if dev:
            return _call("bluetooth_devices", action="connect", device_name=dev)
    m_bt_disc = re.fullmatch(r"disconnect (?:from )?(?:bluetooth|bt)(?: device)?(?: from)? (.+)", lower)
    if m_bt_disc:
        return _call("bluetooth_devices", action="disconnect", device_name=m_bt_disc[1].strip())

    # Wi-Fi networks list/scan/connect/disconnect
    if re.fullmatch(r"(?:list|show|scan|check|find|available|nearby)?\s*(?:available |nearby |saved )?(?:wifi|wi-fi|wi fi) networks?", lower) or lower in {"scan wifi", "available wifi", "wifi networks", "list wifi", "available wi-fi"}:
        act = "scan" if any(w in lower for w in ("scan", "available", "nearby", "find")) else "list"
        return _call("wifi_devices", action=act)
    m_wifi_conn = re.fullmatch(r"connect (?:to )?(?:wifi|wi-fi|wi fi)(?: network)?(?: to)? (.+)", lower)
    if m_wifi_conn:
        return _call("wifi_devices", action="connect", network_name=m_wifi_conn[1].strip())
    if lower in {"disconnect wifi", "disconnect from wifi", "disconnect wi-fi", "disconnect from wi-fi"}:
        return _call("wifi_devices", action="disconnect")

    # Audio devices (speaker / microphone switching)
    if lower in {
        "list audio devices", "show audio devices", "available audio devices",
        "list speakers", "list microphones", "list mics", "show speakers", "show mics",
    }:
        return _call("audio_devices", action="list")
    m_aud_single = re.fullmatch(
        r"(?:switch|change|set) (?:the |my )?(speaker|speakers|output|sound|audio|mic|microphone|input)(?: to| as)? (.+)",
        lower,
    )
    if m_aud_single:
        kind = m_aud_single[1]
        dev = re.sub(r"\s+devices?$", "", m_aud_single[2].strip()).strip()
        if kind in {"mic", "microphone"}:
            m_mv = re.fullmatch(r"(?:volume|level)?\s*(?:to\s+)?(\d{1,3})%?", dev)
            if m_mv:
                return _call("pc_control", action="mic_volume", target=m_mv[1])
        if dev:
            act = "switch_both" if kind == "audio" else ("switch_input" if kind in {"mic", "microphone", "input"} else "switch_output")
            return _call("audio_devices", action=act, device_name=dev)

    match = re.fullmatch(rf"(?:turn|switch) (on|off) {_RADIO}|"
                         rf"(?:turn|switch) {_RADIO} (on|off)|"
                         rf"(enable|disable) {_RADIO}|{_RADIO} (on|off)", lower)
    if match:
        parts = [part for part in match.groups() if part]
        radio = "wifi" if any(part in {"wifi", "wi-fi", "wi fi"} for part in parts) else "bluetooth"
        state = "on" if any(part in {"on", "enable"} for part in parts) else "off"
        if question and re.fullmatch(rf"{_RADIO} (on|off)", lower):
            return _call("control_system", action=f"{radio}_status")
        return _call("control_system", action=f"{radio}_{state}")
    match = re.fullmatch(rf"(?:is )?{_RADIO} (?:on|off|status)|"
                         rf"(?:check|show) {_RADIO}(?: status)?|"
                         rf"(?:toggle) {_RADIO}", lower)
    if match:
        radio = "wifi" if any(part in {"wifi", "wi-fi", "wi fi"} for part in match.groups()) else "bluetooth"
        # Bare 'bluetooth on/off' was handled above: a question is a read, not a toggle.
        action = f"toggle_{radio}" if lower.startswith("toggle ") else f"{radio}_status"
        return _call("control_system", action=action)

    if lower in {"mute", "mute audio", "mute sound", "mute volume", "unmute",
                 "unmute audio", "unmute sound", "unmute volume", "toggle mute"}:
        action = "toggle_mute" if lower == "toggle mute" else lower.split()[0]
        return _call("control_system", action=action)
    match = re.fullmatch(r"(?:set )?(?:the )?(volume|brightness)(?: to)? (\d{1,3})%?", lower)
    if match:
        value = int(match[2])
        return _call("control_system", action=f"set_{match[1]}", value=value) if value <= 100 else None
    match = re.fullmatch(r"(volume|brightness) (up|down)(?: (?:by )?(\d{1,3})%?)?|"
                         r"(increase|decrease|raise|lower) (?:the )?(volume|brightness)"
                         r"(?: (?:by )?(\d{1,3})%?)?", lower)
    if match:
        if match[1]:
            kind, direction, amount = match[1], match[2], match[3]
        else:
            kind = match[5]
            direction = "up" if match[4] in {"increase", "raise"} else "down"
            amount = match[6]
        args = {"action": f"{kind}_{direction}"}
        if amount is not None:
            if not 1 <= int(amount) <= 100:
                return None
            args["value"] = int(amount)
        return _call("control_system", **args)
    match = re.fullmatch(r"(?:(?:show|check) )?(volume|brightness)(?: status)?|"
                         r"(?:what is|what's) (?:the )?(volume|brightness)", lower)
    if match:
        return _call("control_system", action=f"{match[1] or match[2]}_status")

    system_actions = {
        "play pause": "media_play_pause", "play/pause": "media_play_pause",
        "next track": "media_next", "next song": "media_next",
        "previous track": "media_previous", "previous song": "media_previous",
        "lock": "lock", "lock pc": "lock", "lock computer": "lock",
        "lock my pc": "lock", "lock my computer": "lock",
        "shutdown": "shutdown", "shut down": "shutdown", "shut down pc": "shutdown",
        "shut down computer": "shutdown", "shut down windows": "shutdown", "shutdown windows": "shutdown",
        "shutdown pc": "shutdown", "shutdown my pc": "shutdown",
        "restart": "restart", "restart pc": "restart", "restart windows": "restart",
        "restart computer": "restart", "sleep": "sleep", "sleep pc": "sleep",
        "hibernate": "hibernate", "hibernate pc": "hibernate",
    }
    if lower in system_actions:
        # The handler, not this matcher, owns destructive-action confirmation.
        return _call("control_system", action=system_actions[lower])
    m_pwr_delay = re.fullmatch(
        r"(shut\s*down|shutdown|restart)(?: (?:windows|pc|computer|my pc))?(?: in)? (\d+)\s*(?:s|sec|secs|second|seconds)",
        lower,
    )
    if m_pwr_delay:
        pwr_act = "restart" if m_pwr_delay[1] == "restart" else "shutdown"
        secs = max(0, min(3600, int(m_pwr_delay[2])))
        return _call("control_system", action=pwr_act, delay_seconds=secs)
    m_restart_app = re.fullmatch(r"restart (?!pc$|computer$|windows$)(.+)", lower)
    if m_restart_app:
        return _call("manage_process", action="restart", target=m_restart_app[1].strip())
    m_quit_app = re.fullmatch(r"(?:quit|exit|close|stop) (hero|hero app|hero assistant)", lower)
    if m_quit_app:
        return _call("hero_ui", action="quit")
    m_quit_other = re.fullmatch(r"(?:quit|exit app|kill app) (.+)", lower)
    if m_quit_other:
        return _call("manage_process", action="kill", target=m_quit_other[1].strip())

    desktop_actions = {
        "minimize all": "minimize_all", "minimize all windows": "minimize_all",
        "minimize all apps": "minimize_all", "minimize all open apps": "minimize_all",
        "minimize everything": "minimize_all",
        "minimise all": "minimize_all", "minimise all windows": "minimize_all",
        "minimise all apps": "minimize_all", "minimise all open apps": "minimize_all",
        "minimise everything": "minimize_all",
        "hide all apps": "minimize_all", "hide all windows": "minimize_all",
        "close all": "close_all", "close all apps": "close_all", "close all open apps": "close_all",
        "close all windows": "close_all", "close all open windows": "close_all",
        "close every app": "close_all", "close everything": "close_all",
        "show desktop": "show_desktop", "show the desktop": "show_desktop",
        "switch to previous window": "switch_to_previous",
        "switch to the previous window": "switch_to_previous",
        "previous window": "switch_to_previous", "list windows": "list_windows",
        "split screen": "split_screen", "split screen mode": "split_screen",
        "two half screen": "split_screen", "make two half screen": "split_screen",
        "make a two half screen": "split_screen", "half screen": "split_screen",
        "half and half screen": "split_screen", "tile two windows": "split_screen",
        "side by side": "split_screen", "side by side windows": "split_screen",
    }
    if lower in desktop_actions:
        return _call("control_window", action=desktop_actions[lower])
    m_close_except = re.fullmatch(r"close (?:all|everything|all apps|all windows)(?: except| but| keeping)\s+(.+)", lower)
    if m_close_except:
        return _call("control_window", action="close_all", target="except:" + m_close_except[1].strip())
    match = re.fullmatch(r"(minimize|minimise|maximize|maximixe|restore|focus|close)(?: (.+))?", lower)
    if match:
        target = _window_target(match[2] or "")
        if target is not None:
            act_w = "minimize" if match[1] == "minimise" else ("maximize" if match[1] == "maximixe" else match[1])
            return _call("control_window", action=act_w, target=target)
    match = re.fullmatch(r"snap(?: (.+?))? (?:to (?:the )?)?(left|right)", lower)
    if match:
        target = _window_target(match[1] or "")
        if target is not None:
            return _call("control_window", action=f"snap_{match[2]}", target=target)

    m_weather = re.fullmatch(
        r"(?:what is |what's |whats |check |show )?(?:the )?weather(?: forecast)? (?:in|at|for) (.+)",
        lower,
    )
    if m_weather:
        return _call("get_weather", location=m_weather[1].strip())
    if lower in {"weather", "weather forecast", "check weather", "weather today", "today's weather", "todays weather", "current weather"}:
        return _call("get_weather", location="")

    if lower in {"ai mode", "open ai mode", "google ai mode", "launch ai mode", "start ai mode"}:
        return _call("open_item", target="https://www.google.com/search?udm=50&aep=11")

    m_comet = re.fullmatch(r"open (.+?) in comet(?: browser)?", command, flags=re.IGNORECASE)
    if m_comet:
        web_target = m_comet[1].strip()
        if web_target:
            return _call("open_item", target=web_target, browser="comet")

    if lower in {
        "take screenshot", "take a screenshot", "capture screen",
        "capture screenshot", "screenshot", "take full screenshot",
    }:
        return _call("capture_screen", target="full_screen")
    if lower in {
        "take active window screenshot", "capture active window",
        "screenshot active window", "take window screenshot",
    }:
        return _call("capture_screen", target="active_window")

    if lower in {
        "open history", "show history", "open chat history", "show chat history",
        "open hero history", "show hero history", "chat history", "my history",
        "open my history", "show my history",
    }:
        return _call("hero_ui", action="history")
    if lower in {
        "open hero settings", "show hero settings", "hero settings",
        "open app settings", "app settings",
    }:
        return _call("hero_ui", action="settings")
    if lower in {
        "explain screen", "explain this screen", "solve screen", "solve this screen",
        "snip and explain", "snip explain", "explain on screen", "solve on screen",
        "explain this on screen", "solve this on screen",
    }:
        return _call("hero_ui", action="explain_screen")
    if lower in {
        "clipboard history", "show clipboard history", "open clipboard history",
        "recent copies", "my clipboard history",
    }:
        return _call("clipboard_action", action="history")
    if lower in {"clear clipboard history", "delete clipboard history", "wipe clipboard history"}:
        return _call("clipboard_action", action="clear_history")
    match = re.fullmatch(
        r"(?:restore|copy|paste|pick|use) clipboard (?:item |entry |number |#)?(\d{1,2})",
        lower,
    )
    if match:
        return _call("clipboard_action", action="restore", text=match[1])
    if lower in {"list macros", "show macros", "my macros", "custom macros", "list custom macros"}:
        return _call("macro_action", action="list")
    match = re.fullmatch(r"(?:create|add|save|make) macro (.+?) (?:as|to|=) (.+)", lower)
    if match:
        return _call("macro_action", action="add", trigger=match[1].strip(), command=match[2].strip())
    match = re.fullmatch(r"(?:delete|remove) macro (.+)", lower)
    if match:
        return _call("macro_action", action="delete", trigger=match[1].strip())
    if lower in {
        "check arduino", "arduino ports", "list com ports", "show com ports",
        "serial ports", "list serial ports", "check com ports",
    }:
        return _call("arduino_tool", action="ports")
    if lower in {"check arduino cli", "arduino cli", "arduino-cli"}:
        return _call("arduino_tool", action="cli")
    match = re.fullmatch(r"read (?:arduino|serial)(?: on)? (com\d{1,3})(?: at (\d+)(?: baud)?)?", lower)
    if match:
        baud = int(match[2]) if match[2] else 9600
        return _call("arduino_tool", action="read", port=match[1].upper(), baud=baud)
    if lower in {"export chat", "save chat", "export conversation", "save conversation", "export this chat"}:
        return _call("hero_ui", action="export_chat")
    match = re.fullmatch(r"(?:focus|pomodoro)(?: mode)?(?: for)? (\d+(?:\.\d+)?)\s*(?:m|min|mins|minute|minutes)", lower)
    if match:
        return _call("timer_reminder", action="set", minutes=float(match[1]), label="Focus")
    if lower in {"focus mode", "start focus", "start focus mode", "start pomodoro", "pomodoro"}:
        return _call("timer_reminder", action="set", minutes=25.0, label="Focus")

    if lower in {"connect phone", "connect my phone", "start my phone", "open my phone"}:
        return _call("launch_application", app_name="my phone")
    if lower in {"play minecraft game", "play my minecraft game", "open my minecraft game"}:
        return _call("launch_application", app_name="minecraft game")
    if lower in {"play movie", "play movies", "watch movie", "watch movies"}:
        return _call("open_item", target="movies")
    if lower in {"open screenshot", "open my screenshots", "show screenshots"}:
        return _call("open_item", target="screenshots")
    if lower in {"open hero captures", "open captures", "show captures"}:
        return _call("open_item", target="captures")

    if lower in {"check for updates", "check windows updates", "check updates", "windows update"}:
        return _call("open_item", target="windows update")
    if lower in {"uninstall apps", "uninstall programs", "add or remove programs", "manage startup apps"}:
        return _call("open_item", target="startup apps" if "startup" in lower else "installed apps")
    m_settings = re.fullmatch(
        r"(?:open|show|go to) (.+?) (?:in settings|settings?)|(?:open|show|go to) (.+?) page in settings",
        lower,
    )
    if m_settings:
        topic = (m_settings[1] or m_settings[2] or "").strip()
        if topic and topic not in {"hero", "app", "this"}:
            return _call("open_item", target=f"{topic} settings")

    # Optional named-app suffixes remain finite, including for tab/shortcut actions.
    action_text, target = lower, ""
    match = re.fullmatch(r"(.+?) in (.+)", lower)
    if match:
        target = _window_target(match[2])
        if target is None:
            return None
        action_text = match[1]
    if action_text in _TABS:
        return _call("control_window", action=_TABS[action_text], target=target)
    match = re.fullmatch(r"(?:go to|switch to) (?:the )?tab ([1-9])", action_text)
    if match:
        return _call("control_window", action="go_to_tab", target=target, value=int(match[1]))
    if action_text in _SHORTCUTS:
        return _call("send_shortcut", action=_SHORTCUTS[action_text], target=target)

    match = re.fullmatch(r"(?:open|launch|start) (.+)", lower)
    if match:
        raw_name = match[1]
        name = re.sub(r"\s+(?:app|application)$", "", raw_name).strip()
        if (name in _ITEMS or raw_name in _ITEMS) and lower.startswith("open "):
            return _call("open_item", target=name if name in _ITEMS else raw_name)
        if name in _APPS or raw_name in _APPS:
            return _call("launch_application", app_name=name if name in _APPS else raw_name)
        if lower.startswith("open "):
            # Preserve URL casing (paths/query strings may be case-sensitive).
            url = command[5:]
            try:
                parsed = urlsplit(url)
                valid = (parsed.scheme.lower() == "https" and parsed.hostname
                         and not parsed.username and not parsed.password
                         and not re.search(r"\s|[\\,]", url))
                if valid:
                    _ = parsed.port  # Reject malformed/out-of-range ports too.
                    return _call("open_item", target=url)
            except ValueError:
                pass
    match = re.fullmatch(r"play (.+?) on youtube", lower)
    if match:
        return _call("web_search", engine="youtube", query=match[1])

    match = re.fullmatch(r"search (google|youtube|bing) for (.+)", command, flags=re.IGNORECASE)
    if match:
        return _call("web_search", engine=match[1].lower(), query=match[2])

    match = re.fullmatch(r"search (.+?) (?:on|in) (google|youtube|bing)", command, flags=re.IGNORECASE)
    if match:
        return _call("web_search", engine=match[2].lower(), query=match[1])

    if lower in {"play music", "play a song", "play some music", "play song"}:
        return _call("play_music", song_name="")

    match = re.fullmatch(r"play (?:the )?(?:song )?(.+)", lower)
    if match:
        target_song = match[1].strip()
        if target_song == "youtube":
            return _call("open_item", target="youtube")
        if target_song == "spotify":
            return _call("launch_application", app_name="spotify")
        if target_song.endswith(" on youtube"):
            return _call("web_search", engine="youtube", query=target_song[:-11].strip())
        return _call("play_music", song_name=target_song)

    # Mouse & tapping commands
    if lower in {"click", "single click", "tap", "single tap"}:
        return _call("mouse_click", action="click")
    if lower in {"double click", "double tap", "doubleclick", "doubletap"}:
        return _call("mouse_click", action="double_click")
    if lower in {"right click", "rightclick", "context menu"}:
        return _call("mouse_click", action="right_click")
    if lower in {"middle click", "middle tap"}:
        return _call("mouse_click", action="middle_click")

    # Coordinate clicking: "click at 500 300", "click location 500, 300", "click (500, 300)", "click at x=500 y=300"
    m_coord = re.fullmatch(r"(?:single )?(?:click|tap) (?:at |location |pos |position )?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?", lower)
    if m_coord:
        return _call("mouse_click", action="click", x=int(m_coord[1]), y=int(m_coord[2]))

    m_dcoord = re.fullmatch(r"double (?:click|tap) (?:at |location |pos |position )?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?", lower)
    if m_dcoord:
        return _call("mouse_click", action="double_click", x=int(m_dcoord[1]), y=int(m_dcoord[2]))

    m_rcoord = re.fullmatch(r"right (?:click|tap) (?:at |location |pos |position )?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?", lower)
    if m_rcoord:
        return _call("mouse_click", action="right_click", x=int(m_rcoord[1]), y=int(m_rcoord[2]))

    m_hcoord = re.fullmatch(r"(?:hover|move cursor|move mouse|point) (?:to |at |over |on )?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?", lower)
    if m_hcoord:
        return _call("mouse_click", action="hover", x=int(m_hcoord[1]), y=int(m_hcoord[2]))

    # Move mouse anywhere by coordinates: "move mouse to 500 400", "move cursor to 800, 600"
    m_move_xy = re.fullmatch(
        r"(?:move|put|place|jump)\s+(?:the\s+)?(?:mouse|cursor|pointer)\s+(?:to|at)\s+\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?",
        lower,
    )
    if m_move_xy:
        return _call("mouse_click", action="hover", x=int(m_move_xy[1]), y=int(m_move_xy[2]))

    # Move mouse to screen anchors (corners, edges, center)
    m_move_anchor = re.fullmatch(
        r"(?:move|put|place|jump)\s+(?:the\s+)?(?:mouse|cursor|pointer)\s+(?:to\s+)?(?:the\s+)?(top left|top right|bottom left|bottom right|center|middle|left|right|top|bottom)",
        lower,
    )
    if m_move_anchor:
        anchor_map = {
            "top left": (60, 60),
            "top right": (1820, 60),
            "bottom left": (60, 980),
            "bottom right": (1820, 980),
            "center": (960, 540),
            "middle": (960, 540),
            "left": (80, 540),
            "right": (1820, 540),
            "top": (960, 60),
            "bottom": (960, 980),
        }
        ax, ay = anchor_map[m_move_anchor[1]]
        return _call("mouse_click", action="hover", x=ax, y=ay)

    # Touch-style swipes & pinch zoom gestures
    swipe_map = {
        "swipe left": {"start_x": 1200, "start_y": 540, "end_x": 450, "end_y": 540},
        "swipe right": {"start_x": 450, "start_y": 540, "end_x": 1200, "end_y": 540},
        "swipe up": {"start_x": 960, "start_y": 780, "end_x": 960, "end_y": 260},
        "swipe down": {"start_x": 960, "start_y": 260, "end_x": 960, "end_y": 780},
    }
    if lower in swipe_map:
        return _call("mouse_drag", **swipe_map[lower])
    if lower in {"pinch in", "zoom out screen"}:
        return _call("send_hotkey", keys="ctrl+-")
    if lower in {"pinch out", "zoom in screen"}:
        return _call("send_hotkey", keys="ctrl+=")
    m_long_press = re.fullmatch(
        r"(?:long\s+press|hold\s+click|touch\s+and\s+hold)\s+(?:at\s+)?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?",
        lower,
    )
    if m_long_press:
        return _call("mouse_click", action="right_click", x=int(m_long_press[1]), y=int(m_long_press[2]))
    if lower in {"boss key", "hide everything", "clear screen", "hide all windows"}:
        return _call("control_window", action="minimize_all")
    if lower in {"next window", "cycle window", "switch window"}:
        return _call("send_hotkey", keys="alt+tab")

    # Drawing shapes: "draw a circle", "draw a big star on 500 400", "draw square on the position 500 400 size 120"
    m_draw = re.fullmatch(
        r"(?:draw|sketch|paint)\s+(?:an?\s+)?(?:(small|medium|big|large)\s+)?(horizontal line|vertical line|circle|oval|square|rectangle|rect|box|triangle|star|heart|diamond|arrow|line|spiral|zigzag|smiley)(?:\s+(?:here|there|(?:at|on|in)(?:\s+the)?(?:\s+position)?\s+\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?))?(?:\s+(?:of\s+)?size\s+(\d+))?",
        lower,
    )
    if m_draw:
        kw: dict = {"shape": m_draw[2]}
        if m_draw[3] and m_draw[4]:
            kw["start_x"] = int(m_draw[3])
            kw["start_y"] = int(m_draw[4])
        if m_draw[5]:
            kw["size"] = int(m_draw[5])
        elif m_draw[1]:
            kw["size"] = {"small": 80, "medium": 140, "big": 220, "large": 240}.get(m_draw[1], 140)
        return _call("mouse_drag", **kw)

    # Mouse dragging: coordinates, directional, or named visual objects
    m_drag_from_to = re.fullmatch(
        r"drag (?:from )?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)? to \(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?",
        lower,
    )
    if m_drag_from_to:
        return _call("mouse_drag", start_x=int(m_drag_from_to[1]), start_y=int(m_drag_from_to[2]),
                     end_x=int(m_drag_from_to[3]), end_y=int(m_drag_from_to[4]))

    m_drag_to = re.fullmatch(r"drag (?:to |it to )?\(?(?:x\s*[:=]\s*)?(\d+)[,\s]+(?:y\s*[:=]\s*)?(\d+)\)?", lower)
    if m_drag_to:
        return _call("mouse_drag", end_x=int(m_drag_to[1]), end_y=int(m_drag_to[2]))

    m_drag_dir = re.fullmatch(
        r"drag\s+(?:(?:the\s+)?(?!to\b|from\b)(.+?)\s+)?(up|down|left|right)(?:\s+by\s+(\d+)(?:\s*px)?)?",
        lower,
    )
    if m_drag_dir:
        src = (m_drag_dir[1] or "").strip()
        if src in {"it", "this", "that", "here"}:
            src = ""
        dist = int(m_drag_dir[3]) if m_drag_dir[3] else 220
        return _call("mouse_drag", source=src, direction=m_drag_dir[2], distance=dist)

    m_drag_obj = re.fullmatch(
        r"drag\s+(?:and\s+drop\s+)?(?:the\s+)?(.+?)\s+(?:to|into|onto)\s+(?:the\s+)?(.+)",
        lower,
    )
    if m_drag_obj:
        s_txt = m_drag_obj[1].strip()
        t_txt = m_drag_obj[2].strip()
        if s_txt and t_txt and not s_txt.replace(" ", "").isdigit():
            return _call("mouse_drag", source=s_txt, target=t_txt)

    # Scrolling: "scroll up", "scroll down", "scroll down by 10"
    m_scroll = re.fullmatch(r"scroll (up|down)(?: by (\d+))?", lower)
    if m_scroll:
        amt = int(m_scroll[2]) if m_scroll[2] else 5
        return _call("mouse_scroll", direction=m_scroll[1], amount=amt)

    # Clear a text field: select all and delete in one step.
    m_clear_text = re.fullmatch(
        r"(?:(?:clear|erase|remove|delete|delet)\s+(?:the\s+)?(?:text|text\s+field|input|content)"
        r"|clear\s+(?:the\s+)?(?:text|field|input))",
        lower,
    )
    if m_clear_text:
        return _call("clear_text")

    if lower in {"start screen recording", "start recording", "record screen"}:
        return _call("record_screen", action="start")
    if lower in {"stop screen recording", "stop recording"}:
        return _call("record_screen", action="stop")
    if lower in {"recording status", "screen recording status"}:
        return _call("record_screen", action="status")
    m_rec_timed = re.fullmatch(r"record (screen|gif)(?: clip)?(?: for)? (\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)", lower)
    if m_rec_timed:
        fmt = "gif" if m_rec_timed[1] == "gif" else "mp4"
        return _call("record_screen", action="record", duration_seconds=float(m_rec_timed[2]), format=fmt)

    if lower in {"pick color", "color picker", "get color", "what color is this", "hex color"}:
        return _call("pick_color")
    if lower in {"scan qr", "scan qr code", "read qr", "read qr code"}:
        return _call("qr_tool", action="scan")
    m_qr = re.fullmatch(r"(?:make|create|generate) qr(?: code)? (?:for )?(.+)|qr code (?:for )?(.+)", command, flags=re.IGNORECASE)
    if m_qr:
        payload = (m_qr[1] or m_qr[2] or "").strip()
        if payload:
            return _call("qr_tool", action="generate", data=payload)

    if lower in {"empty recycle bin", "clear recycle bin"}:
        return _call("manage_files", action="empty_recycle_bin")
    if lower in {"clean temp files", "clear temp files", "clean temp"}:
        return _call("manage_files", action="clean_temp")
    m_large = re.fullmatch(r"(?:find |show )?largest files(?: in (.+))?", lower)
    if m_large:
        return _call("manage_files", action="largest_files", source=(m_large[1] or "downloads").strip())
    m_zip = re.fullmatch(r"(zip|unzip) (.+)", command, flags=re.IGNORECASE)
    if m_zip:
        return _call("manage_files", action=m_zip[1].lower(), source=m_zip[2].strip())

    m_tr_scr = re.fullmatch(r"translate (?:the )?screen(?: to| into)?(?: ([a-z]+))?", lower)
    if m_tr_scr:
        return _call("translate_screen_or_text", capture=True, target_language=(m_tr_scr[1] or "english").capitalize())
    m_tr_clip = re.fullmatch(r"translate clipboard(?: to| into)?(?: ([a-z]+))?", lower)
    if m_tr_clip:
        return _call("translate_screen_or_text", text="clipboard", target_language=(m_tr_clip[1] or "english").capitalize())

    if lower in {"coding mode", "study mode", "gaming mode", "coding workspace", "study workspace", "gaming workspace", "list workspaces", "workspaces"}:
        ws = "list" if "list" in lower or lower == "workspaces" else lower.split()[0]
        return _call("launch_workspace", workspace=ws)

    # Pressing arbitrary hotkey combos: "press ctrl+shift+t", "press win+v", "hotkey alt+tab"
    # Pressing arbitrary hotkey combos: "press ctrl+shift+t", "press win+v", "press win+.", "press ctrl plus c"
    m_hotkey = re.fullmatch(
        r"(?:press|hit|tap|push|send|hotkey)\s+(?:the\s+)?([a-z0-9.,;\-=/\[\]]+(?:\s*(?:\+|plus)\s*[a-z0-9.,;\-=/\[\]]+)+)(?:\s+key)?",
        lower,
    )
    if m_hotkey:
        combo = re.sub(r"\s*(?:\+|plus)\s*", "+", m_hotkey[1].strip())
        combo = combo.replace("windows", "win").replace("control", "ctrl").replace("escape", "esc").replace("return", "enter")
        return _call("send_hotkey", keys=combo)

    # Spoken modifier combos without '+': "press alt tab", "press win e", "press ctrl c"
    m_mod_space = re.fullmatch(
        r"(?:press|hit|tap|push|send)\s+(?:the\s+)?(win|windows|ctrl|control|alt|shift)\s+([a-z0-9]|tab|enter|esc|escape|space|backspace|delete|del|up|down|left|right|home|end|page\s*up|page\s*down|f(?:1[0-2]|[1-9]))(?:\s+(?:arrow|key))?",
        lower,
    )
    if m_mod_space:
        mod = {"windows": "win", "control": "ctrl"}.get(m_mod_space[1], m_mod_space[1])
        k2 = re.sub(r"\s+", "", m_mod_space[2])
        k2 = {"escape": "esc", "del": "delete", "pageup": "pageup", "pagedown": "pagedown"}.get(k2, k2)
        return _call("send_hotkey", keys=f"{mod}+{k2}")

    # Pressing individual keys: "press win", "press down arrow", "press 1", "press enter", "hit return", "press enter twice"
    m_key = re.fullmatch(
        r"(?:press|hit|tap|push)\s+(?:the\s+)?(win|windows|super|start|ctrl|control|alt|shift|enter|return|tab|space|backspace|esc|escape|delete|del|insert|pgup|pgdn|page\s*up|page\s*down|up\s+arrow|down\s+arrow|left\s+arrow|right\s+arrow|arrow\s+up|arrow\s+down|arrow\s+left|arrow\s+right|up|down|left|right|home|end|f(?:1[0-2]|[1-9])|[a-z0-9])(?:\s+key)?(?:\s+(twice|(\d+)\s+times))?",
        lower,
    )
    if m_key:
        raw_k = re.sub(r"\s+", " ", m_key[1].strip())
        k_alias = {
            "return": "enter", "escape": "esc", "del": "delete",
            "windows": "win", "super": "win", "start": "win",
            "control": "ctrl", "pgup": "pageup", "pgdn": "pagedown",
            "page up": "pageup", "page down": "pagedown",
            "up arrow": "up", "arrow up": "up",
            "down arrow": "down", "arrow down": "down",
            "left arrow": "left", "arrow left": "left",
            "right arrow": "right", "arrow right": "right",
        }
        k_name = k_alias.get(raw_k, raw_k)
        # System/modifier/function/alphanumeric keys go through send_hotkey (supported universally by pyautogui)
        if k_name in {"win", "ctrl", "alt", "shift", "insert", "pageup", "pagedown"} or re.fullmatch(r"f(?:1[0-2]|[1-9])|[a-z0-9]", k_name):
            return _call("send_hotkey", keys=k_name)
        if m_key[2] == "twice":
            return _call("type_keys", key=k_name, presses=2)
        if m_key[3]:
            return _call("type_keys", key=k_name, presses=max(1, min(20, int(m_key[3]))))
        return _call("type_keys", key=k_name)

    # Typing text: "type keys hello world", "type hello world".
    # Literal text goes to the confirmed, clipboard-free Unicode tool; the
    # handler still asks before typing and never presses Enter.
    m_type = re.fullmatch(r"type (?:keys? |text )?(.+)", command)
    if m_type:
        return _call("type_text", text=m_type[1])

    # Visual object clicking, hovering & context-menu option selection
    norm_click_cmd = re.sub(r"\b(double|right|single|middle)-(click|tap)\b", r"\1 \2", lower)
    m_mod_click = re.fullmatch(
        r"(ctrl|shift|alt)[\s+]+click\s+(?:on\s+|at\s+)?(?:the\s+)?(.+?)(?:\s+(?:icon|button|link|item|tab|card|row))?",
        norm_click_cmd,
    )
    if m_mod_click:
        return _call("click_object", object_name=m_mod_click[2].strip(), click_type="click", modifier=m_mod_click[1])

    m_hover_obj = re.fullmatch(
        r"(?:hover\s+(?:on|over|at)?|move\s+(?:cursor|mouse)\s+(?:to|over|on))\s+(?:the\s+)?(.+?)(?:\s+(?:icon|button|link|item|tab|menu|card))?",
        norm_click_cmd,
    )
    if m_hover_obj:
        return _call("click_object", object_name=m_hover_obj[1].strip(), click_type="hover")

    m_obj = re.fullmatch(
        r"(?:(double|right|single|middle)\s+)?(?:click|tap)\s+(?:on\s+|at\s+)?(?:the\s+)?(?:item\s+|word\s+|icon\s+|button\s+|link\s+|tab\s+|option\s+|card\s+|row\s+)?(.+?)(?:\s+(?:icon|button|word|text|menu|option|tab|bar|item|link|card|row|checkbox|toggle|switch|tile|result))?",
        norm_click_cmd,
    )
    if not m_obj:
        m_press = re.fullmatch(
            r"(?:press|hit)\s+(?:on\s+)?(?:the\s+)?(.+?)\s+(?:icon|button|tab|item|link|toggle|switch|checkbox|option|menu|card)",
            norm_click_cmd,
        )
        if m_press:
            m_obj = (None, None, m_press[1])
    if not m_obj:
        m_sel = re.fullmatch(
            r"(?:select|choose|pick)\s+(?:the\s+)?(?:option\s+|menu\s+item\s+|item\s+)?(.+?)(?:\s+(?:option|menu\s+item))?",
            norm_click_cmd,
        )
        if m_sel and m_sel[1].strip() != "all" and len(m_sel[1].split()) <= 6:
            m_obj = (None, None, m_sel[1])
    if not m_obj:
        m_ord = re.fullmatch(
            r"(?:open|select|choose|pick)\s+(?:on\s+)?(?:the\s+)?((?:first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|top|bottom|last|next)\s+.+)",
            norm_click_cmd,
        )
        if m_ord:
            m_obj = (None, None, m_ord[1])
    if m_obj:
        target_obj = (m_obj[2] if isinstance(m_obj, re.Match) else m_obj[2]).strip()
        mod = m_obj[1] if isinstance(m_obj, re.Match) else m_obj[1]
        if target_obj and (mod in {"right"} or (not target_obj.startswith("photo") and target_obj not in {"photo", "phto"})) and not target_obj.replace(" ", "").isdigit():
            c_type = "click"
            if mod in {"double"}:
                c_type = "double_click"
            elif mod in {"right"}:
                c_type = "right_click"
            elif mod in {"middle"}:
                c_type = "middle_click"
            return _call("click_object", object_name=target_obj, click_type=c_type)

    # Clipboard read, RAM optimizer, PC health, memory facts, and countdown timers
    if lower in {
        "read clipboard", "check clipboard", "show clipboard",
        "what is on my clipboard", "what's on my clipboard", "whats on my clipboard",
    }:
        return _call("clipboard_action", action="read")
    if lower in {
        "clean ram", "free ram", "free up ram", "optimize ram",
        "optimize memory", "clean memory", "purge ram",
    }:
        return _call("optimize_system", action="clean_ram")
    if lower in {
        "pc diagnostics", "system diagnostics", "system health",
        "check ram", "ram usage", "check pc health",
        "battery status", "check battery", "cpu usage", "check cpu",
        "disk space", "check disk space", "storage space",
    }:
        return _call("get_pc_diagnostics")
    if lower in {
        "check internet", "internet status", "network diagnostics",
        "check network", "check wifi speed", "ping test", "test internet",
    }:
        return _call("network_diagnostics")
    m_org = re.fullmatch(
        r"(preview )?organize (?:my )?(downloads|desktop)(?: folder)?( preview)?",
        lower,
    )
    if m_org:
        is_preview = bool(m_org[1] or m_org[3])
        return _call("organize_folder", action="preview" if is_preview else "organize", target=m_org[2])
    if lower in {"undo organize", "undo folder organize", "restore organized files"}:
        return _call("organize_folder", action="undo")
    m_rem = re.fullmatch(
        r"remember (?:that )?(?:my )?([a-z0-9 _-]{2,40}) is (.+)",
        command,
        flags=re.IGNORECASE,
    )
    if m_rem:
        key = re.sub(r"\s+", "_", m_rem[1].strip().lower())
        return _call("memory_fact", action="remember", key=key, value=m_rem[2].strip())
    m_fgt = re.fullmatch(r"forget (?:my )?([a-z0-9 _-]{2,40})", lower)
    if m_fgt:
        key = re.sub(r"\s+", "_", m_fgt[1].strip().lower())
        return _call("memory_fact", action="forget", key=key)
    if lower in {
        "what do you remember", "what do you remember about me",
        "list facts", "list remembered facts", "show saved facts",
    }:
        return _call("memory_fact", action="list")
    if lower in {"turn voice on", "enable voice", "voice on", "enable voice readback", "start talking", "talk to me"}:
        return _call("voice_control", action="enable")
    if lower in {"turn voice off", "disable voice", "voice off", "disable voice readback"}:
        return _call("voice_control", action="disable")
    if lower in {"stop talking", "stop speaking", "be quiet", "quiet", "shut up", "shush"}:
        return _call("voice_control", action="stop")
    if lower in {"speak faster", "talk faster", "faster voice"}:
        return _call("voice_control", action="faster")
    if lower in {"speak slower", "talk slower", "slower voice"}:
        return _call("voice_control", action="slower")
    if lower in {"speak normal", "normal voice speed", "reset voice speed"}:
        return _call("voice_control", action="normal")
    if lower in {
        "repeat that", "say that again", "say it again", "repeat last reply", "repeat",
        "repeat the text", "repead the text", "repeat text", "repead text", "repeat last text",
        "repeat the message", "repeat last message", "repeat reply", "repeat the reply",
        "repeat again", "repead that", "repead", "read that again", "read it again", "read the text again",
    }:
        return _call("voice_control", action="repeat")
    if lower in {"voice status", "check voice"}:
        return _call("voice_control", action="status")
    if lower in {"list timers", "show timers", "active timers"}:
        return _call("timer_reminder", action="list")
    if lower in {"cancel timer", "cancel timers", "stop timers", "clear timers"}:
        return _call("timer_reminder", action="cancel")
    m_timer = re.fullmatch(
        r"(?:set (?:a )?)?timer (?:for )?(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes)(?: (?:for|called|named) (.+))?",
        lower,
    )
    if m_timer:
        amt = float(m_timer[1])
        unit = m_timer[2]
        label = (m_timer[3] or "Timer").strip()
        if unit.startswith("s"):
            return _call("timer_reminder", action="set", seconds=max(1, int(round(amt))), label=label)
        return _call("timer_reminder", action="set", minutes=amt, label=label)

    # Quick notes & to-do checklist
    if lower in {
        "show notes", "list notes", "my notes", "show todos", "list todos",
        "show to do list", "show todo list", "my tasks", "list tasks", "show tasks",
    }:
        return _call("quick_notes", action="list")
    if lower in {"clear completed tasks", "clear done tasks", "clear completed todos", "clear done notes"}:
        return _call("quick_notes", action="clear_done")
    m_todo = re.fullmatch(
        r"(?:add (?:a )?(?:todo|to-do|to do|task)(?: to my (?:todo|to-do|to do) list)?|remind me to) (.+)",
        command,
        flags=re.IGNORECASE,
    )
    if m_todo:
        return _call("quick_notes", action="add", text=m_todo[1].strip(), kind="todo")
    m_note = re.fullmatch(r"(?:add (?:a )?note|take a note|note|jot down) (.+)", command, flags=re.IGNORECASE)
    if m_note:
        return _call("quick_notes", action="add", text=m_note[1].strip(), kind="note")
    m_done = re.fullmatch(r"(?:done|complete|finish) (?:todo|to-do|task|note) (.+)|mark (?:todo |task |note )?(.+?) (?:as )?done", lower)
    if m_done:
        item_key = (m_done[1] or m_done[2] or "").strip()
        return _call("quick_notes", action="done", item=item_key)
    m_del_note = re.fullmatch(r"(?:delete|remove) (?:todo|to-do|task|note) (.+)", lower)
    if m_del_note:
        return _call("quick_notes", action="delete", item=m_del_note[1].strip())

    # Process listing / finding / confirmed kill
    if lower in {"top processes", "list processes", "running processes", "show processes", "what apps are using ram"}:
        return _call("manage_process", action="list")
    m_pfind = re.fullmatch(r"find process (.+)", lower)
    if m_pfind:
        return _call("manage_process", action="find", target=m_pfind[1].strip())
    m_pkill = re.fullmatch(r"(?:kill|end|terminate) process (.+)", lower)
    if m_pkill:
        return _call("manage_process", action="kill", target=m_pkill[1].strip())

    # J.A.R.V.I.S. / F.R.I.D.A.Y. full-PC awareness & OS controls
    if lower in {
        "pc briefing", "jarvis briefing", "jarvis status", "friday status", "friday briefing",
        "system briefing", "know my pc", "tell me about my pc", "pc specs", "my pc specs",
        "system specs", "full pc report", "hardware specs", "hardware info",
    }:
        return _call("inspect_pc", scope="overview")
    if lower in {"check gpu", "gpu info", "gpu specs", "graphics card", "graphics info"}:
        return _call("inspect_pc", scope="gpu")
    if lower in {"check drives", "all drives", "list drives", "storage info", "check all drives"}:
        return _call("inspect_pc", scope="storage")
    if lower in {"battery health", "battery report", "check battery health"}:
        return _call("inspect_pc", scope="battery_health")
    if lower in {"listening ports", "open ports", "check ports", "active ports"}:
        return _call("inspect_pc", scope="ports")
    if lower in {"startup apps", "startup programs", "check startup", "list startup apps"}:
        return _call("inspect_pc", scope="startup")
    if lower in {"usb devices", "list usb", "connected usb devices"}:
        return _call("inspect_pc", scope="usb")
    if lower in {"monitor info", "display info", "monitors", "screen resolution"}:
        return _call("inspect_pc", scope="monitors")
    if lower in {"wifi passwords", "saved wifi passwords", "show wifi passwords"}:
        return _call("inspect_pc", scope="wifi_passwords")
    m_soft = re.fullmatch(r"(?:is (.+?) installed|search installed apps (?:for )?(.+)|installed apps(?: matching (.+))?)", lower)
    if m_soft:
        q = (m_soft[1] or m_soft[2] or m_soft[3] or "").strip()
        return _call("inspect_pc", scope="software", query=q)

    if lower in {"dark mode", "enable dark mode", "turn on dark mode", "switch to dark mode"}:
        return _call("pc_control", action="dark_mode")
    if lower in {"light mode", "enable light mode", "turn on light mode", "switch to light mode"}:
        return _call("pc_control", action="light_mode")
    if lower in {"toggle theme", "switch theme", "flip dark mode"}:
        return _call("pc_control", action="toggle_theme")
    if lower in {"screen off", "turn off screen", "turn off monitor", "display off", "sleep display"}:
        return _call("pc_control", action="screen_off")
    if lower in {"flush dns", "clear dns cache", "reset dns"}:
        return _call("pc_control", action="flush_dns")
    m_disp = re.fullmatch(r"(extend|duplicate|clone|mirror|internal|external) (?:screen|display|monitor)s?", lower)
    if m_disp:
        return _call("pc_control", action="display_mode", target=m_disp[1])
    m_kport = re.fullmatch(r"(?:kill|stop|free) port (\d{2,5})", lower)
    if m_kport:
        return _call("pc_control", action="kill_port", target=m_kport[1])
    m_pwr = re.fullmatch(r"(?:set |switch )?power plan(?: to)? (balanced|high performance|power saver|status|list)", lower)
    if m_pwr:
        return _call("pc_control", action="power_plan", target=m_pwr[1])
    if lower in {"update all apps", "upgrade all apps", "winget upgrade all"}:
        return _call("pc_control", action="winget_upgrade", target="all")
    m_wg = re.fullmatch(r"winget (search|install|upgrade|uninstall) (.+)", lower)
    if m_wg:
        return _call("pc_control", action=f"winget_{m_wg[1]}", target=m_wg[2].strip())

    # Skydive desktop autopilot & live screen annotation overlays
    if lower in {"clear highlights", "clear screen highlights", "hide overlay", "clear overlay", "hide highlights"}:
        return _call("skydive_overlay", action="clear")
    if lower in {"stop skydive", "stop autopilot", "stop screen pilot", "cancel skydive"}:
        return _call("skydive_overlay", action="stop")
    m_hl = re.fullmatch(
        r"(?:highlight|point to|point at|circle|show me where) (.+?)(?: is| button| icon)?",
        lower,
    )
    if m_hl and m_hl[1].strip():
        return _call("skydive_overlay", action="highlight", target=m_hl[1].strip())
    m_bg = re.fullmatch(
        r"(?:background skydive|skydive in background|background mode|without moving mouse)\s+(.+?)(?:\s+in\s+([a-z0-9 ._-]{2,40}))?",
        command,
        flags=re.IGNORECASE,
    )
    if m_bg and m_bg[1].strip():
        return _call("skydive_pilot", goal=m_bg[1].strip(), mode="background", target=(m_bg[2] or "").strip())
    m_dry = re.fullmatch(r"(?:dry[- ]run|preview steps(?: for)?)\s+(.+)", command, flags=re.IGNORECASE)
    if m_dry and m_dry[1].strip():
        return _call("skydive_pilot", goal=m_dry[1].strip(), mode="dry_run")
    m_guide = re.fullmatch(r"(?:guide me(?: to)?|show me how to)\s+(.+)", command, flags=re.IGNORECASE)
    if m_guide and m_guide[1].strip():
        return _call("skydive_pilot", goal=m_guide[1].strip(), mode="guide")
    m_sky = re.fullmatch(r"(?:skydive|autopilot|screen pilot|take over and|control screen to) (.+)", command, flags=re.IGNORECASE)
    if m_sky and m_sky[1].strip():
        return _call("skydive_pilot", goal=m_sky[1].strip())

    # Full-PC Windows controls (mic mute/volume, wallpaper, Explorer, notifications, power timeouts, startup, eject, admin)
    if lower in {"mute mic", "mute microphone", "turn off mic", "mic mute"}:
        return _call("pc_control", action="mic_mute")
    if lower in {"unmute mic", "unmute microphone", "turn on mic", "mic unmute"}:
        return _call("pc_control", action="mic_unmute")
    if lower in {"toggle mic", "toggle microphone"}:
        return _call("pc_control", action="mic_toggle")
    if lower in {"mic status", "microphone status", "mic level"}:
        return _call("pc_control", action="mic_status")
    m_micv = re.fullmatch(r"(?:set )?(?:mic|microphone) (?:volume|level)(?: to)? (\d{1,3})%?", lower)
    if m_micv:
        return _call("pc_control", action="mic_volume", target=m_micv[1])
    if lower in {"set latest wallpaper", "change wallpaper to latest"}:
        return _call("pc_control", action="set_wallpaper", target="latest")
    m_wall = re.fullmatch(r"set wallpaper(?: to)? (.+)", command, flags=re.IGNORECASE)
    if m_wall and m_wall[1].strip():
        return _call("pc_control", action="set_wallpaper", target=m_wall[1].strip().strip('"'))
    if lower in {"show hidden files", "enable hidden files"}:
        return _call("pc_control", action="hidden_files", target="on")
    if lower in {"hide hidden files", "disable hidden files"}:
        return _call("pc_control", action="hidden_files", target="off")
    if lower in {"show file extensions", "enable file extensions"}:
        return _call("pc_control", action="file_extensions", target="on")
    if lower in {"hide file extensions", "disable file extensions"}:
        return _call("pc_control", action="file_extensions", target="off")
    if lower in {"show desktop icons", "enable desktop icons"}:
        return _call("pc_control", action="desktop_icons", target="on")
    if lower in {"hide desktop icons", "disable desktop icons"}:
        return _call("pc_control", action="desktop_icons", target="off")
    if lower in {"autohide taskbar", "auto hide taskbar", "taskbar autohide on", "hide taskbar"}:
        return _call("pc_control", action="taskbar_autohide", target="on")
    if lower in {"taskbar autohide off", "always show taskbar", "show taskbar"}:
        return _call("pc_control", action="taskbar_autohide", target="off")
    if lower in {
        "close notification", "close the notification", "dismiss notification", "dismiss the notification",
        "close toast", "dismiss toast", "hide notification", "hide the notification",
        "remove notification", "remove the notification",
    }:
        return _call("pc_control", action="notifications", target="dismiss")
    if lower in {
        "clear notifications", "clear all notifications", "close all notifications",
        "dismiss all notifications", "delete notifications", "delete all notifications",
        "clear the notifications", "close notifications",
    }:
        return _call("pc_control", action="notifications", target="clear")
    if lower in {
        "do not disturb on", "enable do not disturb", "dnd on",
        "turn off notifications", "turn off notification", "turn off the notification",
        "mute notifications", "mute notification", "mute the notification", "mute the notifications",
        "silence notifications", "silence notification", "silent notifications",
        "disable notifications", "disable notification", "stop notifications",
        "hide notifications",
    }:
        return _call("pc_control", action="notifications", target="off")
    if lower in {
        "do not disturb off", "disable do not disturb", "dnd off",
        "turn on notifications", "turn on notification",
        "unmute notifications", "unmute notification", "unmute the notification",
        "enable notifications", "enable notification",
    }:
        return _call("pc_control", action="notifications", target="on")
    if lower in {"battery saver on", "enable battery saver", "turn on battery saver"}:
        return _call("pc_control", action="battery_saver", target="on")
    if lower in {"battery saver off", "disable battery saver", "turn off battery saver"}:
        return _call("pc_control", action="battery_saver", target="off")
    m_stout = re.fullmatch(r"(?:set )?(?:screen|display) timeout(?: to)? (\d+)\s*(?:m|min|mins|minute|minutes)?", lower)
    if m_stout:
        return _call("pc_control", action="screen_timeout", target=m_stout[1])
    m_slout = re.fullmatch(r"(?:set )?sleep timeout(?: to)? (\d+)\s*(?:m|min|mins|minute|minutes)?", lower)
    if m_slout:
        return _call("pc_control", action="sleep_timeout", target=m_slout[1])
    m_mspd = re.fullmatch(r"(?:set )?mouse speed(?: to)? (\d{1,2}|faster|slower|up|down)", lower)
    if m_mspd:
        return _call("pc_control", action="mouse_speed", target=m_mspd[1])
    m_st_on = re.fullmatch(r"enable startup (?:app )?(.+)", lower)
    if m_st_on:
        return _call("pc_control", action="startup_enable", target=m_st_on[1].strip())
    m_st_off = re.fullmatch(r"disable startup (?:app )?(.+)", lower)
    if m_st_off:
        return _call("pc_control", action="startup_disable", target=m_st_off[1].strip())
    m_eject = re.fullmatch(r"eject (?:drive |usb )?([a-z]):?", lower)
    if m_eject:
        return _call("pc_control", action="eject_drive", target=m_eject[1].upper())
    if lower in {"run hero as admin", "restart hero as admin", "relaunch hero as admin", "elevate hero"}:
        return _call("pc_control", action="relaunch_as_admin")

    # Bob-the-Notchling coding sessions & Dynamic Notch Island toggles
    if lower in {
        "coding sessions", "show coding sessions", "active coding sessions",
        "ai coding sessions", "list coding sessions", "dev sessions",
    }:
        return _call("coding_sessions", action="list")
    m_cs = re.fullmatch(r"focus (?:coding |ide )?(?:session )?(antigravity|vscode|vs code|cursor|claude|codex|opencode|windsurf)", lower)
    if m_cs:
        return _call("coding_sessions", action="focus", target=m_cs[1])
    if lower in {"show notch", "open notch", "enable notch"}:
        return _call("hero_ui", action="notch_show")
    if lower in {"hide notch", "close notch", "disable notch"}:
        return _call("hero_ui", action="notch_hide")

    m_open_dl = re.fullmatch(
        r"open (?:the )?(?:latest|newest|last) (?:downloaded )?(file|image|photo|picture|download)",
        lower,
    )
    if m_open_dl:
        dest = "image" if m_open_dl[1] in {"image", "photo", "picture"} else ""
        return _call("manage_files", action="open_latest", source="downloads", destination=dest)

    img_dl = _match_screen_image_download(lower)
    if img_dl is not None:
        return img_dl

    try:
        from tools.command_pack_500 import match_command_pack

        pack_call = match_command_pack(raw_strip or lower)
        if pack_call is not None:
            return pack_call
    except Exception:
        pass

    return None


_SCREEN_IMG_WORDS = (
    "image", "photo", "picture", "pic", "wallpaper", "logo", "icon", "thumbnail",
    "screen", "right", "left", "top", "bottom", "middle", "center", "corner",
)


def _match_delayed_command(lower: str) -> ToolCall | None:
    """Match '<command> in <N>sec' or 'after <N>sec <command>' for any valid Hero command."""
    if re.fullmatch(
        r"(?:shut\s*down|shutdown|restart)(?: (?:windows|pc|computer|my pc))?(?: in)? \d+\s*(?:s|sec|secs|second|seconds)",
        lower,
    ):
        return None
    m_post = re.fullmatch(
        r"(.+?)\s+(?:in|after)\s+(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)",
        lower,
    )
    m_pre = None if m_post else re.fullmatch(
        r"(?:after|in|timer)\s+(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\s+(.+)",
        lower,
    )
    if not m_post and not m_pre:
        return None
    inner = (m_post[1] if m_post else m_pre[3]).strip().rstrip(",:;-")
    num_str = m_post[2] if m_post else m_pre[1]
    unit = m_post[3] if m_post else m_pre[2]
    if not inner or inner.startswith(("set timer", "start timer", "timer", "focus", "record", "weather")):
        return None
    if re.search(r"(?:^|\b)(?:shut\s*down|shutdown|restart)(?: (?:windows|pc|computer|my pc))?\s*$", inner):
        return None
    if re.search(r"\b(?:repeatedly|repetedlly|repetedly|repeately|again\s+and\s+again|continuously)\b", inner):
        return None
    mult = 3600.0 if unit.startswith("h") else (60.0 if unit.startswith("m") else 1.0)
    delay = float(num_str) * mult
    if not 0.0 < delay <= 86400.0:
        return None
    # Guard against 'weather in ...', 'next tab in chrome', etc. -> only match if inner is a real action!
    if match_local_sequence(inner) is not None or match_local_command(inner) is not None:
        return _call("schedule_action", command=inner, delay_seconds=delay)
    return None


def _match_screen_image_download(lower: str) -> ToolCall | None:
    m = re.fullmatch(
        r"(?:download|save) (?:the )?(.+?)(?:\s+(?:and then|then|and)\s+open (?:it|that|the (?:image|photo|picture|file)))?",
        lower,
    )
    if not m:
        return None
    desc = m[1].strip()
    if not desc or not any(w in desc for w in _SCREEN_IMG_WORDS):
        return None
    open_after = bool(re.search(r"\bopen (?:it|that|the (?:image|photo|picture|file))$", lower))
    return _call("save_screen_image", description=desc, open_after=open_after)


def match_multitask_action(text: str) -> ToolCall | None:
    """Match standalone multi-tasking actions (camera, whatsapp, screen image download)."""
    if not isinstance(text, str):
        return None
    raw_low = text.strip().casefold().rstrip(".!? ")
    if raw_low in {
        "close hero", "quit hero", "exit hero", "stop hero",
        "close hero app", "quit hero app", "exit hero app",
    }:
        return _call("hero_ui", action="quit")
    cleaned, _, _ = _clean_command_text(text)
    lower = cleaned.lower().rstrip(".!?").strip()

    img_dl = _match_screen_image_download(lower)
    if img_dl is not None:
        return img_dl

    m_open_dl = re.fullmatch(
        r"open (?:the )?(?:latest|newest|last) (?:downloaded )?(file|image|photo|picture|download)",
        lower,
    )
    if m_open_dl:
        dest = "image" if m_open_dl[1] in {"image", "photo", "picture"} else ""
        return _call("manage_files", action="open_latest", source="downloads", destination=dest)

    # Camera actions
    if lower in {"open camera", "launch camera", "start camera"}:
        return _call("camera_action", action="open")
    if lower in {"take photo", "take a photo", "take phto", "take a phto", "click photo", "capture photo", "snap photo"}:
        return _call("camera_action", action="take_photo")
    if lower in {"open photo", "open the photo", "show photo", "show the photo", "view photo", "view the photo", "open latest photo"}:
        return _call("camera_action", action="open_latest")
    if lower in {"take and open photo", "capture and open photo"}:
        return _call("camera_action", action="capture_and_view")

    # Screenshot & copy standalone
    if lower in {"take screenshot and copy", "take a screenshot and copy", "screenshot and copy", "capture screen and copy"}:
        return _call("capture_screen", target="full_screen", copy_to_clipboard=True)
    if lower in {"take active window screenshot and copy", "capture active window and copy", "window screenshot and copy"}:
        return _call("capture_screen", target="active_window", copy_to_clipboard=True)

    # WhatsApp actions
    if lower in {"open whatsapp", "launch whatsapp", "start whatsapp", "open whats app"}:
        return _call("whatsapp_action", action="open")

    # Screen reader: snip a region, extract its text and speak it aloud.
    if lower in {
        "read screen", "read the screen", "read screen text", "read the screen text",
        "read text on screen", "read text on the screen", "read this text", "read the text",
        "read it aloud", "read this aloud", "read aloud", "spell it", "spell this",
        "spell it out", "read what is on screen", "read what's on screen",
    }:
        return _call("read_screen_text")

    match = re.fullmatch(r"(?:send|message) (.+?) to (?:a |the )?(?:recent|last) chat(?: i (?:messaged|mesaged))?", lower)
    if match:
        msg = match[1].strip().strip('"\'')
        return _call("whatsapp_action", action="send_recent", message=msg)

    return None


def _has_contradiction(calls: list[ToolCall]) -> bool:
    """Reject contradictory back-to-back opposite actions on the same target."""
    win_ops: dict[str, set[str]] = {}
    sys_ops: set[str] = set()
    for c in calls:
        if c.name == "control_window":
            tgt = c.args.get("target", "")
            win_ops.setdefault(tgt, set()).add(c.args.get("action", ""))
        elif c.name == "control_system":
            sys_ops.add(c.args.get("action", ""))
    for ops in win_ops.values():
        if {"maximize", "minimize"} <= ops or {"snap_left", "snap_right"} <= ops:
            return True
    for a, b in (("mute", "unmute"), ("bluetooth_on", "bluetooth_off"), ("wifi_on", "wifi_off")):
        if a in sys_ops and b in sys_ops:
            return True
    return False


def _match_compound_preset(lower: str, command: str) -> list[ToolCall] | None:
    """Match named multi-action workflows (split screen, screenshot+AI mode, modes)."""
    delayed_call = _match_delayed_command(lower)
    if delayed_call is not None:
        return [delayed_call]

    m_aud_both = re.fullmatch(
        r"(?:switch|change|set) (?:the |my )?(?:mic|microphone|input) (?:and|&) (?:speaker|speakers|output|audio) (?:to |as )?(.+)|"
        r"(?:switch|change|set) (?:the |my )?(?:speaker|speakers|output|audio) (?:and|&) (?:mic|microphone|input) (?:to |as )?(.+)",
        lower,
    )
    if m_aud_both:
        dev = re.sub(r"\s+devices?$", "", (m_aud_both[1] or m_aud_both[2] or "").strip()).strip()
        if dev:
            return [_call("audio_devices", action="switch_both", device_name=dev)]

    single_img_dl = _match_screen_image_download(lower)
    if single_img_dl is not None and single_img_dl.args.get("open_after"):
        return [single_img_dl]

    # Workspace / productivity multi-action presets
    if lower in {"coding mode", "dev mode", "developer mode", "start coding", "setup coding"}:
        return [
            _call("launch_application", app_name="vscode"),
            _call("launch_application", app_name="terminal"),
            _call("optimize_system", action="clean_ram"),
        ]
    if lower in {"focus mode", "quiet mode", "do not disturb mode", "work focus"}:
        return [
            _call("control_system", action="mute"),
            _call("control_window", action="minimize_all"),
        ]
    if lower in {"study mode", "pomodoro mode", "start study session"}:
        return [
            _call("control_system", action="mute"),
            _call("launch_application", app_name="notepad"),
            _call("timer_reminder", action="set", minutes=25.0, label="Study Session"),
        ]
    if lower in {"clean pc", "boost pc", "optimize pc", "speed up pc", "clean and check pc"}:
        return [
            _call("optimize_system", action="clean_ram"),
            _call("get_pc_diagnostics"),
            _call("organize_folder", action="preview", target="downloads"),
        ]
    if lower in {"morning briefing", "daily briefing", "status briefing", "full checkup"}:
        return [
            _call("get_weather", location=""),
            _call("get_pc_diagnostics"),
            _call("network_diagnostics"),
        ]
    if lower in {"good morning", "start my day", "morning routine", "my morning routine"}:
        return [
            _call("get_weather", location=""),
            _call("get_pc_diagnostics"),
            _call("quick_notes", action="list"),
            _call("network_diagnostics"),
        ]
    if lower in {"good night", "end my day", "wrap up", "night routine"}:
        return [
            _call("optimize_system", action="clean_ram"),
            _call("organize_folder", action="preview", target="downloads"),
            _call("quick_notes", action="list"),
        ]

    # Screenshot + search/AI Mode / Comet / copy workflows
    if re.fullmatch(
        r"(?:take (?:a )?)?screenshot (?:and |then )?(?:search (?:that |it )?(?:on|in) |open )?(?:google )?ai mode",
        lower,
    ) or lower in {"screenshot to ai mode", "screenshot ai mode"}:
        return [
            _call("capture_screen", target="full_screen", copy_to_clipboard=True),
            _call("open_item", target="https://www.google.com/search?udm=50&aep=11"),
        ]
    if re.fullmatch(
        r"(?:take (?:a )?)?screenshot (?:and |then )?(?:open |search (?:on|in) )?comet(?: browser)?",
        lower,
    ):
        return [
            _call("capture_screen", target="full_screen", copy_to_clipboard=True),
            _call("launch_application", app_name="comet"),
        ]

    if lower in {"launch combined apps", "open combined apps", "start combined apps", "combined apps"}:
        return [
            _call("launch_application", app_name="chrome"),
            _call("launch_application", app_name="vscode"),
            _call("launch_application", app_name="terminal"),
        ]

    # Move mouse everywhere / corner-to-corner sweep
    if lower in {
        "move mouse everywhere",
        "move cursor everywhere",
        "move pointer everywhere",
        "sweep mouse",
        "move mouse corner to corner",
        "move cursor corner to corner",
    }:
        return [
            _call("mouse_click", action="hover", x=80, y=80),
            _call("schedule_action", command="__wait__", delay_seconds=0.35),
            _call("mouse_click", action="hover", x=1820, y=80),
            _call("schedule_action", command="__wait__", delay_seconds=0.35),
            _call("mouse_click", action="hover", x=1820, y=980),
            _call("schedule_action", command="__wait__", delay_seconds=0.35),
            _call("mouse_click", action="hover", x=80, y=980),
            _call("schedule_action", command="__wait__", delay_seconds=0.35),
            _call("mouse_click", action="hover", x=960, y=540),
        ]

    # Online-inspired Focus Mode workflow (AutoHotkey/Raycast style)
    if lower in {"start focus mode", "focus mode", "deep work mode"}:
        return [
            _call("pc_control", action="notifications", target="off"),
            _call("control_window", action="minimize_all"),
            _call("launch_application", app_name="vscode"),
        ]

    # Multiple keys/shortcuts in a row without repeating "press":
    # "press win, then down arrow, then enter" / "press ctrl+c then alt+tab then ctrl+v"
    if re.match(r"^(?:press|hit|tap|push|hotkey)\s+", lower) and re.search(
        r",|\bthen\b|\band\s+then\b|\bafter\s+that\b|\s*->\s*|\band\b", lower
    ):
        raw_kparts = re.split(
            r",\s*(?:(?:and\s+then|and\s+the|then|after\s+that|and)\s+)?|\s+(?:and\s+then|and\s+the|after\s+that|then|and)\s+|\s*->\s*",
            lower,
        )
        k_calls: list[ToolCall] = []
        ok_keys = True
        for kp in raw_kparts:
            kp_clean = re.sub(r"^(?:step|task)\s*\d+\s*[:.)-]?\s*", "", kp.strip()).strip().rstrip(".!?")
            if not kp_clean:
                continue
            cand = match_local_command(kp_clean)
            if cand is None or cand.name not in {"send_hotkey", "type_keys"}:
                cand = match_local_command("press " + kp_clean)
            if cand is None or cand.name not in {"send_hotkey", "type_keys"}:
                ok_keys = False
                break
            k_calls.append(cand)
        if ok_keys and len(k_calls) >= 2:
            return k_calls

    # General loop tasking:
    # "repeat scroll down 4 times every 2 seconds", "loop next tab 5 times", "do click at 500 400 3 times every 1 second"
    m_loop = re.fullmatch(
        r"(?:repeat|loop|do)\s+(.+?)(?:\s+(\d+)\s+times?)?(?:\s+(?:every|after|each)\s+(\d+)\s*(?:s|sec|secs|second|seconds))?",
        lower,
    )
    if m_loop and (m_loop[2] or m_loop[3]):
        inner_cmd = m_loop[1].strip()
        inner_call = match_local_command(inner_cmd)
        if inner_call is not None:
            loops = max(2, min(12, int(m_loop[2]))) if m_loop[2] else 4
            gap = max(0, min(60, int(m_loop[3]))) if m_loop[3] else 0
            loop_seq: list[ToolCall] = []
            for idx in range(loops):
                loop_seq.append(_call(inner_call.name, **dict(inner_call.args)))
                if gap and idx < loops - 1:
                    loop_seq.append(_call("schedule_action", command="__wait__", delay_seconds=gap))
            return loop_seq

    # Repeated / timed scrolling:
    # "scroll down repeatedly after 5 seconds", "scroll up every 3 seconds", "scroll down 5 times every 2 seconds"
    m_scroll_rep = re.fullmatch(
        r"(?:keep\s+|auto[\s-]+)?scroll(?:ing)?\s+(up|down)(?:\s+(\d+)\s+times?)?(?:\s+(?:repeatedly|repetedlly|repetedly|repeately|again\s+and\s+again|continuously))?(?:\s+(?:every|after|each)\s+(\d+)\s*(?:s|sec|secs|second|seconds))?",
        lower,
    )
    if m_scroll_rep and (
        m_scroll_rep[2]
        or m_scroll_rep[3]
        or any(w in lower for w in ("repeated", "repeted", "repeate", "again and again", "continuously", "auto scroll", "auto-scroll", "keep scrolling"))
    ):
        direction = m_scroll_rep[1]
        repeats = max(2, min(10, int(m_scroll_rep[2]))) if m_scroll_rep[2] else 4
        interval = max(1, min(60, int(m_scroll_rep[3]))) if m_scroll_rep[3] else 2
        if m_scroll_rep[3] and not m_scroll_rep[2] and not any(
            w in lower for w in ("repeated", "repeted", "repeate", "again and again", "continuously", "every", "each", "auto", "keep scrolling")
        ):
            # Plain "scroll down after 5 seconds" stays a single delayed scroll
            return [_call("schedule_action", command=f"scroll {direction}", delay_seconds=interval)]
        seq: list[ToolCall] = []
        for idx in range(repeats):
            seq.append(_call("mouse_scroll", direction=direction, amount=5))
            if idx < repeats - 1:
                seq.append(_call("schedule_action", command="__wait__", delay_seconds=interval))
        return seq

    # Standalone "open two apps in split screen"
    if lower in {
        "open two apps in split screen",
        "launch two apps in split screen",
        "open two apps side by side",
        "launch two apps side by side",
        "open two apps in two half screen",
        "open two apps in half screen",
    }:
        return [
            _call("launch_application", app_name="chrome"),
            _call("control_window", action="snap_left", target="chrome"),
            _call("launch_application", app_name="vscode"),
            _call("control_window", action="snap_right", target="vscode"),
        ]

    # Open two named apps directly in split screen:
    # "open chrome and notepad in split screen", "launch two apps chrome and vscode side by side"
    m_open_split = re.fullmatch(
        r"(?:open|launch|start)\s+(?:two\s+apps\s+)?(.+?)\s+(?:and|with|&|\+)\s+(.+?)\s+(?:in\s+(?:a\s+)?(?:two\s+half\s+screen|half\s+screen|split\s+screen)|side\s+by\s+side)",
        lower,
    )
    if m_open_split:
        app1 = re.sub(r"\s+(?:app|application)$", "", m_open_split[1].strip()).strip()
        app2 = re.sub(r"\s+(?:app|application)$", "", m_open_split[2].strip()).strip()
        if app1 in _APPS and app2 in _APPS and app1 != app2:
            return [
                _call("launch_application", app_name=app1),
                _call("control_window", action="snap_left", target=app1),
                _call("launch_application", app_name=app2),
                _call("control_window", action="snap_right", target=app2),
            ]
        if app1 and app2 and app1 != app2 and len(app1.split()) <= 3 and len(app2.split()) <= 3:
            return [_call("control_window", action="split_screen", target=f"{app1}|{app2}")]

    # Split-screen two apps left/right: "split screen chrome and vscode" / "make a two half screen with chrome and notepad"
    m_split = re.fullmatch(
        r"(?:(?:make\s+(?:a\s+)?)?(?:two\s+half\s+screen|half\s+screen|split\s+screen|tile|side\s+by\s+side))(?:\s+(?:with|for|of))?\s+(.+?)\s+(?:and|with|&|\+)\s+(.+)",
        lower,
    )
    if m_split:
        app1 = re.sub(r"\s+(?:app|application)$", "", m_split[1].strip()).strip()
        app2 = re.sub(r"\s+(?:app|application)$", "", m_split[2].strip()).strip()
        if app1 in _APPS and app2 in _APPS and app1 != app2:
            return [
                _call("launch_application", app_name=app1),
                _call("control_window", action="snap_left", target=app1),
                _call("launch_application", app_name=app2),
                _call("control_window", action="snap_right", target=app2),
            ]
        if app1 and app2 and app1 != app2 and len(app1.split()) <= 3 and len(app2.split()) <= 3:
            return [_call("control_window", action="split_screen", target=f"{app1}|{app2}")]

    # Multiple sites in Comet: "open youtube and github in comet"
    m_comet_multi = re.fullmatch(
        r"open\s+(.+?)\s+(?:and|,)\s+(.+?)\s+in comet(?: browser)?",
        command,
        flags=re.IGNORECASE,
    )
    if m_comet_multi:
        s1, s2 = m_comet_multi[1].strip(), m_comet_multi[2].strip()
        if s1 and s2:
            return [
                _call("open_item", target=s1, browser="comet"),
                _call("open_item", target=s2, browser="comet"),
            ]

    # Open app + direct window/tab/shortcut action: "open chrome and maximize", "open vscode and toggle terminal"
    m_app_act = re.fullmatch(
        r"(?:open|launch|start)\s+(.+?)\s+(?:and\s+then|then|and|,)\s+(maximize|maximixe|minimize|snap left|snap right|snap to left|snap to right|new tab|new window|toggle terminal|terminal)",
        lower,
    )
    if m_app_act:
        app = re.sub(r"\s+(?:app|application)$", "", m_app_act[1].strip()).strip()
        act = m_app_act[2].strip()
        if app in _APPS:
            first = _call("launch_application", app_name=app)
            if act in {"maximize", "maximixe", "minimize"}:
                second = _call("control_window", action="maximize" if act == "maximixe" else act, target=app)
            elif "snap" in act:
                side = "left" if "left" in act else "right"
                second = _call("control_window", action=f"snap_{side}", target=app)
            elif act == "new tab":
                second = _call("control_window", action="new_tab", target=app)
            elif act == "new window":
                second = _call("send_shortcut", action="new_window", target=app)
            else:
                second = _call("send_shortcut", action="toggle_terminal", target=app)
            return [first, second]

    # Verified chat reply: "reply ok thanks to the last message", "reply on my way to recent message in google chat"
    m_reply_msg = re.fullmatch(
        r"reply\s+(?:with\s+)?(.+?)\s+to\s+(?:the\s+|my\s+)?(?:last|latest|recent|unread|new)\s+(?:message|chat|email|msg)(?:\s+in\s+(google\s+chat|gchat|whatsapp(?:\s+web)?|gmail))?",
        command,
        flags=re.IGNORECASE,
    )
    if m_reply_msg:
        reply_txt = m_reply_msg[1].strip().strip("\"'")
        app_hint = re.sub(r"\s+", " ", (m_reply_msg[2] or "").strip().lower())
        if reply_txt:
            goal = (
                f"If the message list is shown, open the most recent message first. "
                f"Click the reply or message input box, type {reply_txt!r}, and press Enter to send it."
            )
            steps: list[ToolCall] = []
            if app_hint:
                target_map = {
                    "google chat": "google chat",
                    "gchat": "google chat",
                    "whatsapp": "whatsapp web",
                    "whatsapp web": "whatsapp web",
                    "gmail": "gmail",
                }
                steps.append(_call("open_item", target=target_map.get(app_hint, app_hint)))
            steps.append(_call("skydive_pilot", goal=goal, max_steps=10 if app_hint else 8, mode="drive"))
            return steps

    # Verified Gmail shortcut: "open the latest email in gmail", "check my latest email"
    m_gmail_latest = re.fullmatch(
        r"(?:open|check|read|show)\s+(?:the\s+|my\s+)?(latest|recent|newest|top|unread|first)\s+(?:email|mail)(?:\s+in\s+gmail)?",
        lower,
    )
    if m_gmail_latest:
        which = m_gmail_latest[1]
        return [
            _call("open_item", target="gmail"),
            _call(
                "skydive_pilot",
                goal=f"Wait for Gmail to finish loading, then click and open the {which} email in the inbox.",
                max_steps=8,
                mode="drive",
            ),
        ]

    # Type text and immediately press Enter:
    # "type hello and press enter", "type something press enter", "type hi and send",
    # "type hello and tap enter", "type hello and submit", "type hello and press enter twice"
    m_type_enter = re.fullmatch(
        r"type\s+(?:keys?\s+|text\s+)?(.+?)\s*(?:,?\s*(?:and\s+then|then|and|,|\.)\s*|\s+)(?:(?:press|hit|tap|push)\s+(?:the\s+)?(?:enter|return)(?:\s+key)?|enter|return|send(?:\s+it)?|submit(?:\s+it)?)(?:\s+(twice|(\d+)\s+times))?",
        command,
        flags=re.IGNORECASE,
    )
    if m_type_enter:
        typed_text = m_type_enter[1].strip()
        if typed_text:
            enter_args: dict[str, Any] = {"key": "enter"}
            if m_type_enter[2] and m_type_enter[2].lower() == "twice":
                enter_args["presses"] = 2
            elif m_type_enter[3]:
                enter_args["presses"] = max(1, min(20, int(m_type_enter[3])))
            return [
                _call("type_text", text=typed_text),
                _call("type_keys", **enter_args),
            ]

    # Shorthand multi-app launch / close:
    # "open chrome, vscode and spotify" / "launch combined apps chrome + vscode + terminal" / "close chrome, notepad and calc"
    m_multi_open = re.fullmatch(r"(?:open|launch|start)\s+(?:combined\s+(?:apps?|programs?)?:?\s*|both\s+)?(.+)", lower)
    if m_multi_open:
        raw_items = [re.sub(r"\s+(?:app|application)$", "", p.strip()).strip()
                     for p in re.split(r"\s*(?:,|&|\+)\s*(?:and\s+)?|\s+and\s+", m_multi_open[1]) if p.strip()]
        if len(raw_items) >= 2 and all(item in _APPS for item in raw_items):
            return [_call("launch_application", app_name=item) for item in raw_items]

    m_multi_close = re.fullmatch(r"(?:close|quit|exit)\s+(?:more\s+(?:apps?|windows?)?:?\s*|multiple\s+(?:apps?|windows?)?:?\s*|combined\s+(?:apps?|windows?)?:?\s*|both\s+|apps?:?\s*)?(.+)", lower)
    if m_multi_close:
        raw_items = [re.sub(r"\s+(?:app|application)$", "", p.strip()).strip()
                     for p in re.split(r"\s*(?:,|&|\+)\s*(?:and\s+)?|\s+and\s+", m_multi_close[1]) if p.strip()]
        if len(raw_items) >= 2 and all(
            item in _APPS or (1 <= len(item.split()) <= 2 and item not in {"it", "this", "that", "all", "window"})
            for item in raw_items
        ):
            return [_call("control_window", action="close", target=item) for item in raw_items]

    return None


_CHAIN_VERBS = (
    r"open|launch|start|take|capture|screenshot|send|message|click|download|"
    r"double[\s-]+click|right[\s-]+click|middle[\s-]+click|double[\s-]+tap|right[\s-]+tap|tap|select|choose|pick|"
    r"ctrl[\s+]+click|shift[\s+]+click|drag|draw|sketch|paint|hover|move|"
    r"close|quit|exit|shut|shutdown|minimize|maximize|snap|restore|"
    r"focus|mute|unmute|set|turn|switch|enable|disable|play|pause|search|"
    r"clean|free|optimize|check|show|list|remember|forget|read|copy|paste|cut|"
    r"save|type|press|hit|scroll|organize|lock|sleep|speak|stop|cancel|go|"
    r"hide|autohide|eject|highlight|point|circle|skydive|autopilot|translate|"
    r"record|flush|update|upgrade|install|uninstall|winget|rename|move|zip|"
    r"unzip|delete|add|complete|mark|kill|end|terminate|run|wait|delay|"
    r"connect|disconnect|scan|inspect|properties|refresh|boost|export|create"
)

_CONTEXT_MENU_FOLLOWUPS = frozenset({
    "save", "save as", "save image as", "save link as", "save video as",
    "download", "copy", "copy link", "copy link address", "copy image",
    "copy image address", "copy path", "copy as path", "cut", "paste",
    "rename", "delete", "properties", "inspect", "inspect element",
    "open in new tab", "open link in new tab", "open image in new tab",
    "open in new window", "reload", "refresh", "back", "forward",
})


def _match_inline_wait(part_low: str) -> ToolCall | None:
    m = re.fullmatch(
        r"(?:wait|pause|delay|sleep)(?: for)?\s+(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes)",
        part_low,
    )
    if not m:
        return None
    sec = float(m[1]) * (60.0 if m[2].startswith("m") else 1.0)
    if not 0.0 < sec <= 300.0:
        return None
    return _call("schedule_action", command="__wait__", delay_seconds=sec)


def _strip_seq_step_prefix(step_text: str) -> str:
    s = re.sub(
        r"^(?:(?:first(?:ly)?|second(?:ly)?|third(?:ly)?|lastly|afterwards|following\s+that|next|then)\s*[,:]?\s+|(?:task|step)\s*\d+\s*[:.)-]\s*)",
        "",
        step_text.strip(),
        flags=re.IGNORECASE,
    )
    return s.strip()


def match_local_sequence(text: str, image_paths: list[str] | None = None) -> list[ToolCall] | None:
    """Decompose compound chained commands into a list of verified ToolCalls.

    Supports named workflow presets, inline waits ('wait 2s'), arrows ('->'),
    numbered/tasked steps ('1. ... 2. ...', 'task 1 ... task 2 ...', 'first ... then ...'),
    multi-app shorthands ('open chrome and vscode'),
    and chained steps separated by commas, 'then', 'and then', 'after that',
    'afterwards', 'following that', 'also', 'next', 'finally', or 'and' before explicit action verbs.
    """
    if image_paths or not isinstance(text, str):
        return None
    if re.search(r"[\"'`“”‘’\n\r;|<]|(?<!-)>|&&|\b(?:not|never|don't|dont|do not|without|instead|unless)\b", text, re.IGNORECASE):
        return None

    cleaned, _, _ = _clean_command_text(text)
    cleaned = re.sub(
        r"^(?:(?:do|perform|run|execute|make)\s+(?:these\s+)?(?:(?:two|three|both|\d+)\s+)?(?:tasks?|steps?|actions?|commands?)\s*(?:one\s+by\s+one|in\s+order|sequentially)?\s*[:,-]?\s*|one\s+by\s+one\s*[:,-]?\s*)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    lower = cleaned.casefold()

    preset = _match_compound_preset(lower, cleaned)
    if preset is None and "," in text and re.match(r"^(?:press|hit|tap|push|hotkey)\s+", text.strip(), re.IGNORECASE):
        raw_t = text.strip().rstrip(".!? ")
        preset = _match_compound_preset(raw_t.casefold(), raw_t)
    if preset is not None:
        return preset

    has_explicit_seq = bool(
        re.search(
            r",|\.\s+|->|\b(?:then|and\s+then|then\s+after|also|after\s+that|afterwards|following\s+that|next|finally|secondly|second)\b|(?:^|\s)(?:step|task)\s*\d+\s*[:.)-]|\b\d+[.):]\s+",
            cleaned,
            re.IGNORECASE,
        )
    )

    # Strip numbered/task list markers ("1. open X 2. close Y" / "task 1: ... task 2: ...")
    normalized = re.sub(r"(?:^|\s+)(?:(?:step|task)\s*)?\d+\s*[.):-]\s*", " |SEQ| ", cleaned, flags=re.IGNORECASE).strip()

    # Split into candidate sequence steps
    parts = re.split(
        rf"\s*\|SEQ\|\s*|,\s*(?:(?:and\s+then|then\s+after|after\s+that|afterwards|following\s+that|then|also|next|finally|secondly|second|and)\s+)?|\s*->\s*|\s+(?:and\s+then|then\s+after|after\s+that|afterwards|following\s+that|then|also|next|finally|secondly)\s+|\s+and\s+second\s+|\.\s+|\s+and\s+(?=(?:{_CHAIN_VERBS})\b)",
        normalized,
        flags=re.IGNORECASE,
    )
    parts = [_strip_seq_step_prefix(p).rstrip(".!?") for p in parts if _strip_seq_step_prefix(p).rstrip(".!?")]
    if len(parts) <= 1:
        return None

    calls: list[ToolCall] = []
    for part in parts:
        if (
            calls
            and calls[-1].name == "save_screen_image"
            and re.fullmatch(r"open (?:it|that|the (?:image|photo|picture|file|download))", part.lower())
        ):
            calls[-1].args["open_after"] = True
            continue
        wait_call = _match_inline_wait(part.casefold())
        if wait_call is not None:
            calls.append(wait_call)
            continue
        prev_right_click = bool(
            calls and (
                (calls[-1].name == "click_object" and calls[-1].args.get("click_type") == "right_click")
                or (calls[-1].name == "mouse_click" and calls[-1].args.get("action") == "right_click")
            )
        )
        part_opt = re.sub(r"^(?:click|select|choose|pick|press)\s+(?:on\s+)?(?:the\s+)?", "", part.strip(), flags=re.IGNORECASE).strip()
        if prev_right_click and part_opt.casefold() in _CONTEXT_MENU_FOLLOWUPS:
            calls.append(_call("click_object", object_name=part_opt, click_type="click"))
            continue
        call = match_multitask_action(part)
        if call is None:
            call = match_local_command(part)
        if call is None:
            return None
        if (
            calls
            and call.name == "control_window"
            and str(call.args.get("target") or "").strip().lower() in {"", "it", "that", "this"}
            and calls[-1].name in {"launch_application", "control_window"}
        ):
            prev_target = calls[-1].args.get("app_name") or calls[-1].args.get("target") or ""
            if prev_target:
                call.args["target"] = prev_target
        calls.append(call)

    if len(calls) <= 1 or _has_contradiction(calls):
        return None

    # Allow any explicit sequenced chain (',' / 'then' / '->' / numbered steps),
    # or 'and' chains with multitask tools, distinct tools, or distinct args/targets.
    has_multitask = any(c.name in {"camera_action", "whatsapp_action", "read_screen_text", "capture_screen", "save_screen_image"} for c in calls)
    distinct_ops = len({(c.name, tuple(sorted((k, str(v)) for k, v in c.args.items()))) for c in calls}) > 1
    if not (has_explicit_seq or has_multitask or distinct_ops):
        return None

    # Collapse 2+ consecutive click_object steps (e.g. "Right click the screen and click refresh")
    # into a single verified-screenshot multiclick_loop (N+1 captures, zero redundant round-trips).
    if len(calls) >= 2 and all(c.name == "click_object" for c in calls):
        steps = [
            f"{str(c.args.get('click_type') or 'click').replace('_', ' ')} {str(c.args.get('object_name') or '').strip()}"
            for c in calls
        ]
        return [ToolCall(name="multiclick_loop", args={"targets": ", ".join(steps)})]

    return calls


def split_hybrid_sequence(text: str, image_paths: list[str] | None = None) -> tuple[list[ToolCall], str] | None:
    """Split hybrid chained tasks into leading deterministic local steps + trailing AI prompt.

    For example, 'open notepad and write a short welcome note' executes
    launch_application('notepad') immediately via the local fast path and passes
    'write a short welcome note' to the AI brain with updated live window context.
    """
    if image_paths or not isinstance(text, str):
        return None
    if re.search(r"[\"'`“”‘’\n\r;|<]|(?<!-)>|&&|\b(?:not|never|don't|dont|do not|without|instead|unless)\b", text, re.IGNORECASE):
        return None

    cleaned, _, _ = _clean_command_text(text)
    if re.fullmatch(
        r"(?:read\s+and\s+)?(?:summarize|summarise)\s+(?:this|the|current|my)\s+(?:tab|page|webpage|web\s+page|window|screen)",
        cleaned,
        flags=re.IGNORECASE,
    ):
        return (
            [_call("capture_screen")],
            "Summarize the content visible in the screenshot of this tab/page clearly in simple everyday words (key points only).",
        )
    cleaned = re.sub(
        r"^(?:(?:do|perform|run|execute|make)\s+(?:these\s+)?(?:(?:two|three|both|\d+)\s+)?(?:tasks?|steps?|actions?|commands?)\s*(?:one\s+by\s+one|in\s+order|sequentially)?\s*[:,-]?\s*|one\s+by\s+one\s*[:,-]?\s*)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    if not re.search(
        r",|\.\s+|->|\b(?:then|and\s+then|then\s+after|also|after\s+that|afterwards|following\s+that|next|finally|secondly|second)\b|(?:^|\s)(?:step|task)\s*\d+\s*[:.)-]|\b\d+[.):]\s+|\s+and\s+",
        cleaned,
        re.IGNORECASE,
    ):
        return None

    normalized = re.sub(r"(?:^|\s+)(?:(?:step|task)\s*)?\d+\s*[.):-]\s*", " |SEQ| ", cleaned, flags=re.IGNORECASE).strip()
    parts = re.split(
        rf"\s*\|SEQ\|\s*|,\s*(?:(?:and\s+then|then\s+after|after\s+that|afterwards|following\s+that|then|also|next|finally|secondly|second|and)\s+)?|\s*->\s*|\s+(?:and\s+then|then\s+after|after\s+that|afterwards|following\s+that|then|also|next|finally|secondly)\s+|\s+and\s+second\s+|\.\s+|\s+and\s+(?=[a-z]+)",
        normalized,
        flags=re.IGNORECASE,
    )
    parts = [_strip_seq_step_prefix(p).rstrip(".!?") for p in parts if _strip_seq_step_prefix(p).rstrip(".!?")]
    if len(parts) <= 1:
        return None

    leading_calls: list[ToolCall] = []
    split_at = 0
    for idx, part in enumerate(parts):
        call = _match_inline_wait(part.casefold()) or match_multitask_action(part) or match_local_command(part)
        if call is None:
            break
        leading_calls.append(call)
        split_at = idx + 1

    if not leading_calls or split_at >= len(parts):
        return None
    remainder = ", then ".join(parts[split_at:]).strip()
    if not remainder:
        return None
    return leading_calls, remainder


def split_trailing_hybrid(text: str, image_paths: list[str] | None = None) -> tuple[str, list[ToolCall]] | None:
    """Split '<AI prompt> then <local action(s)>' on explicit sequential connectors."""
    if image_paths or not isinstance(text, str):
        return None
    if re.search(r"[\"'`“”‘’\n\r;|<]|(?<!-)>|&&|\b(?:not|never|don't|dont|do not|without|instead|unless)\b", text, re.IGNORECASE):
        return None
    cleaned, _, _ = _clean_command_text(text)
    if not re.search(r"(?:,\s*then|\s+and\s+then|\s+then\s+after|\s+after\s+that|\s+afterwards|\s+following\s+that|\s+and\s+also|\s*->|\s+then)\s+", cleaned, re.IGNORECASE):
        return None
    parts = re.split(
        r",?\s*(?:and\s+then|then\s+after|after\s+that|afterwards|following\s+that|and\s+also)\s+|\s*->\s*|,\s*then\s+|\s+then\s+",
        cleaned,
        flags=re.IGNORECASE,
    )
    parts = [_strip_seq_step_prefix(p).rstrip(".!?") for p in parts if _strip_seq_step_prefix(p).rstrip(".!?")]
    if len(parts) <= 1:
        return None
    trailing: list[ToolCall] = []
    split_idx = len(parts)
    for idx in range(len(parts) - 1, 0, -1):
        p = parts[idx]
        c = _match_inline_wait(p.casefold()) or match_multitask_action(p) or match_local_command(p)
        if c is None:
            break
        trailing.insert(0, c)
        split_idx = idx
    if not trailing:
        return None
    ai_prefix = ", ".join(parts[:split_idx]).strip()
    if not ai_prefix or len(ai_prefix.split()) < 2:
        return None
    return ai_prefix, trailing

