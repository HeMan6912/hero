"""Native Windows actions with explicit intent, target focus and state readback."""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import winreg
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import psutil
import pyautogui
import win32api
import win32con
import win32gui
import win32process

from tools.tool_registry import ToolContext, safety_guards_enabled

log = logging.getLogger(__name__)
pyautogui.FAILSAFE = True
APP_ALIASES = {
    "calculator": "calc", "calc": "calc", "notepad": "notepad",
    "vscode": "code", "vs code": "code", "code": "code", "visual studio code": "code",
    "chrome": "chrome", "google chrome": "chrome", "chrome browser": "chrome", "google chrome browser": "chrome",
    "edge": "msedge", "microsoft edge": "msedge", "msedge": "msedge",
    "firefox": "firefox", "explorer": "explorer", "file explorer": "explorer",
    "terminal": "wt", "windows terminal": "wt", "cmd": "cmd", "command prompt": "cmd", "cmd prompt": "cmd",
    "powershell": "powershell", "task manager": "taskmgr", "taskmgr": "taskmgr",
    "paint": "mspaint", "mspaint": "mspaint", "windows paint": "mspaint", "settings": "ms-settings:", "spotify": "spotify",
    "word": "winword", "excel": "excel", "outlook": "outlook",
    "photos": "ms-photos:", "windows photos": "ms-photos:", "camera": "microsoft.windows.camera:", "whatsapp": "whatsapp:",
    "brave": "brave", "brave browser": "brave",
    "antigravity": "Antigravity IDE", "antigravity ide": "Antigravity IDE",
    "antigravity id": "Antigravity IDE", "anti-gravity": "Antigravity IDE",
    "anti-gravity ide": "Antigravity IDE", "anti-gravity id": "Antigravity IDE",
    "comet": "comet", "comet browser": "comet",
    "phone link": "ms-phone:", "phone": "ms-phone:",
    "store": "ms-windows-store:", "microsoft store": "ms-windows-store:",
    "clock": "ms-clock:", "alarms": "ms-clock:", "timer app": "ms-clock:",
    "snipping tool": "ms-screenclip:", "maps": "bingmaps:", "xbox": "xbox:",
    "mail": "outlookmail:", "calendar": "outlookcal:",
}
MUTATING_COMMAND = re.compile(
    r"(?i)(?:^|[&|;]\s*|\s)("
    r"rm|rmdir|rd|del|erase|format|mkfs|diskpart|remove-item|"
    r"clear-content|set-content|reg\s+delete|shutdown|restart-computer|"
    r"stop-process|taskkill|vssadmin\s+delete|cipher\s+/w"
    r")(?:\s|$)"
)
_OUTPUT_LIMIT = 8000
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_HELPER_LOCK = threading.Lock()

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.LockWorkStation.argtypes = []
_user32.LockWorkStation.restype = wintypes.BOOL
_user32.IsZoomed.argtypes = [wintypes.HWND]
_user32.IsZoomed.restype = wintypes.BOOL

_dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
_dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
_dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

_powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
_powrprof.SetSuspendState.argtypes = [wintypes.BOOL, wintypes.BOOL, wintypes.BOOL]
_powrprof.SetSuspendState.restype = wintypes.BOOL

SYSTEM_ACTIONS = [
    "bluetooth_on", "bluetooth_off", "bluetooth_status", "toggle_bluetooth",
    "wifi_on", "wifi_off", "wifi_status", "toggle_wifi",
    "set_volume", "volume_up", "volume_down", "volume_status", "mute", "unmute",
    "toggle_mute", "set_brightness", "brightness_status", "brightness_up",
    "brightness_down", "media_play_pause", "media_next", "media_previous",
    "lock", "shutdown", "restart", "sleep", "hibernate",
]
WINDOW_ACTIONS = [
    "minimize", "maximize", "restore", "focus", "close", "snap_left", "snap_right", "split_screen",
    "minimize_all", "close_all", "show_desktop", "switch_to_previous", "list_windows",
    "next_tab", "previous_tab", "new_tab", "close_tab", "reopen_tab", "go_to_tab",
]
SHORTCUTS = {
    "copy": ("ctrl", "c"), "paste": ("ctrl", "v"), "cut": ("ctrl", "x"),
    "select_all": ("ctrl", "a"), "undo": ("ctrl", "z"), "redo": ("ctrl", "y"),
    "save": ("ctrl", "s"), "find": ("ctrl", "f"), "refresh": ("f5",),
    "zoom_in": ("ctrl", "+"), "zoom_out": ("ctrl", "-"),
    "reset_zoom": ("ctrl", "0"), "escape": ("esc",),
    "new_file": ("ctrl", "n"), "new_window": ("ctrl", "shift", "n"),
    "toggle_terminal": ("ctrl", "`"), "history": ("ctrl", "h"),
    "downloads": ("ctrl", "j"), "bookmark": ("ctrl", "d"),
}
SETTINGS_PAGES = {
    # Home & System
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "system": "ms-settings:system",
    "system settings": "ms-settings:system",
    "about": "ms-settings:about",
    "about settings": "ms-settings:about",
    "about pc": "ms-settings:about",
    "pc specs": "ms-settings:about",
    "display": "ms-settings:display",
    "display settings": "ms-settings:display",
    "brightness settings": "ms-settings:display",
    "night light": "ms-settings:nightlight",
    "night light settings": "ms-settings:nightlight",
    "night-light settings": "ms-settings:nightlight",
    "sound": "ms-settings:sound",
    "sound settings": "ms-settings:sound",
    "volume settings": "ms-settings:sound",
    "audio settings": "ms-settings:sound",
    "volume mixer": "ms-settings:apps-volume",
    "app volume": "ms-settings:apps-volume",
    "notifications": "ms-settings:notifications",
    "notification settings": "ms-settings:notifications",
    "focus": "ms-settings:quiethours",
    "focus settings": "ms-settings:quiethours",
    "focus assist": "ms-settings:quiethours",
    "do not disturb": "ms-settings:quiethours",
    "power": "ms-settings:powersleep",
    "power settings": "ms-settings:powersleep",
    "power and battery": "ms-settings:powersleep",
    "power & battery": "ms-settings:powersleep",
    "sleep settings": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver",
    "battery settings": "ms-settings:batterysaver",
    "battery saver": "ms-settings:batterysaver",
    "storage": "ms-settings:storage",
    "storage settings": "ms-settings:storage",
    "disk space": "ms-settings:storage",
    "nearby sharing": "ms-settings:crossdevice",
    "multitasking": "ms-settings:multitasking",
    "multitasking settings": "ms-settings:multitasking",
    "activation": "ms-settings:activation",
    "activation settings": "ms-settings:activation",
    "troubleshoot": "ms-settings:troubleshoot",
    "troubleshooter": "ms-settings:troubleshoot",
    "troubleshoot settings": "ms-settings:troubleshoot",
    "recovery": "ms-settings:recovery",
    "recovery settings": "ms-settings:recovery",
    "reset pc": "ms-settings:recovery",
    "projecting": "ms-settings:project",
    "cast settings": "ms-settings:project",
    "remote desktop settings": "ms-settings:remotedesktop",
    "clipboard settings": "ms-settings:clipboard",
    # Bluetooth & Devices
    "bluetooth": "ms-settings:bluetooth",
    "bluetooth settings": "ms-settings:bluetooth",
    "bluetooth devices": "ms-settings:bluetooth",
    "devices": "ms-settings:connecteddevices",
    "devices settings": "ms-settings:connecteddevices",
    "printers": "ms-settings:printers",
    "printer settings": "ms-settings:printers",
    "printers and scanners": "ms-settings:printers",
    "scanners": "ms-settings:printers",
    "mouse settings": "ms-settings:mousetouchpad",
    "touchpad": "ms-settings:devices-touchpad",
    "touchpad settings": "ms-settings:devices-touchpad",
    "keyboard settings": "ms-settings:typing",
    "typing settings": "ms-settings:typing",
    "pen settings": "ms-settings:pen",
    "autoplay": "ms-settings:autoplay",
    "autoplay settings": "ms-settings:autoplay",
    "usb settings": "ms-settings:usb",
    "camera settings": "ms-settings:camera",
    "phone link settings": "ms-settings:mobile-devices",
    # Network & Internet
    "network": "ms-settings:network-status",
    "network settings": "ms-settings:network-status",
    "internet settings": "ms-settings:network-status",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "wifi settings": "ms-settings:network-wifi",
    "wi-fi settings": "ms-settings:network-wifi",
    "ethernet": "ms-settings:network-ethernet",
    "ethernet settings": "ms-settings:network-ethernet",
    "vpn": "ms-settings:network-vpn",
    "vpn settings": "ms-settings:network-vpn",
    "hotspot": "ms-settings:network-mobilehotspot",
    "mobile hotspot": "ms-settings:network-mobilehotspot",
    "hotspot settings": "ms-settings:network-mobilehotspot",
    "airplane mode": "ms-settings:network-airplanemode",
    "airplane mode settings": "ms-settings:network-airplanemode",
    "proxy": "ms-settings:network-proxy",
    "proxy settings": "ms-settings:network-proxy",
    "data usage": "ms-settings:datausage",
    "dial-up": "ms-settings:network-dialup",
    "advanced network settings": "ms-settings:network-advancedsettings",
    # Personalization
    "personalization": "ms-settings:personalization",
    "personalize": "ms-settings:personalization",
    "personalization settings": "ms-settings:personalization",
    "wallpaper": "ms-settings:personalization-background",
    "wallpaper settings": "ms-settings:personalization-background",
    "background": "ms-settings:personalization-background",
    "background settings": "ms-settings:personalization-background",
    "colors": "ms-settings:colors",
    "color settings": "ms-settings:colors",
    "dark mode": "ms-settings:colors",
    "dark mode settings": "ms-settings:colors",
    "light mode": "ms-settings:colors",
    "themes": "ms-settings:themes",
    "theme settings": "ms-settings:themes",
    "lock screen": "ms-settings:lockscreen",
    "lock screen settings": "ms-settings:lockscreen",
    "start menu settings": "ms-settings:personalization-start",
    "taskbar": "ms-settings:taskbar",
    "taskbar settings": "ms-settings:taskbar",
    "fonts": "ms-settings:fonts",
    "font settings": "ms-settings:fonts",
    "dynamic lighting": "ms-settings:personalization-lighting",
    # Apps
    "apps": "ms-settings:appsfeatures",
    "apps settings": "ms-settings:appsfeatures",
    "installed apps": "ms-settings:appsfeatures",
    "apps and features": "ms-settings:appsfeatures",
    "apps & features": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps",
    "default apps settings": "ms-settings:defaultapps",
    "startup": "ms-settings:startupapps",
    "startup apps": "ms-settings:startupapps",
    "startup settings": "ms-settings:startupapps",
    "offline maps": "ms-settings:maps",
    "optional features": "ms-settings:optionalfeatures",
    "video playback": "ms-settings:videoplayback",
    "apps for websites": "ms-settings:appsforwebsites",
    # Accounts
    "accounts": "ms-settings:yourinfo",
    "account settings": "ms-settings:yourinfo",
    "accounts settings": "ms-settings:yourinfo",
    "your info": "ms-settings:yourinfo",
    "email accounts": "ms-settings:emailandaccounts",
    "email & accounts": "ms-settings:emailandaccounts",
    "sign-in options": "ms-settings:signinoptions",
    "sign in options": "ms-settings:signinoptions",
    "pin settings": "ms-settings:signinoptions",
    "fingerprint settings": "ms-settings:signinoptions",
    "windows hello": "ms-settings:signinoptions",
    "family settings": "ms-settings:otherusers",
    "other users": "ms-settings:otherusers",
    "backup": "ms-settings:backup",
    "windows backup": "ms-settings:backup",
    "work or school": "ms-settings:workplace",
    # Time & Language
    "date and time": "ms-settings:dateandtime",
    "date & time": "ms-settings:dateandtime",
    "time settings": "ms-settings:dateandtime",
    "time and language": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage",
    "language settings": "ms-settings:regionlanguage",
    "region settings": "ms-settings:regionlanguage",
    "region": "ms-settings:regionlanguage",
    "speech settings": "ms-settings:speech",
    # Gaming
    "gaming": "ms-settings:gaming",
    "gaming settings": "ms-settings:gaming",
    "game bar": "ms-settings:gaming-gamebar",
    "game mode": "ms-settings:gaming-gamemode",
    "game captures": "ms-settings:gaming-gamedvr",
    # Accessibility
    "accessibility": "ms-settings:easeofaccess",
    "accessibility settings": "ms-settings:easeofaccess",
    "ease of access": "ms-settings:easeofaccess",
    "narrator settings": "ms-settings:easeofaccess-narrator",
    "magnifier settings": "ms-settings:easeofaccess-magnifier",
    "captions": "ms-settings:easeofaccess-closedcaptioning",
    "live captions": "ms-settings:easeofaccess-closedcaptioning",
    "high contrast": "ms-settings:easeofaccess-highcontrast",
    "color filters": "ms-settings:easeofaccess-colorfilter",
    "voice access": "ms-settings:easeofaccess-speechrecognition",
    # Privacy & Security
    "privacy": "ms-settings:privacy",
    "privacy settings": "ms-settings:privacy",
    "security": "ms-settings:windowsdefender",
    "security settings": "ms-settings:windowsdefender",
    "windows security": "windowsdefender:",
    "windows defender": "windowsdefender:",
    "defender": "windowsdefender:",
    "antivirus": "windowsdefender:",
    "virus protection": "windowsdefender:",
    "location privacy": "ms-settings:privacy-location",
    "location settings": "ms-settings:privacy-location",
    "camera privacy": "ms-settings:privacy-webcam",
    "microphone privacy": "ms-settings:privacy-microphone",
    "developer": "ms-settings:developers",
    "developer settings": "ms-settings:developers",
    "for developers": "ms-settings:developers",
    "find my device": "ms-settings:findmydevice",
    "device encryption": "ms-settings:deviceencryption",
    "bitlocker": "ms-settings:deviceencryption",
    # Windows Update
    "windows update": "ms-settings:windowsupdate",
    "update settings": "ms-settings:windowsupdate",
    "updates": "ms-settings:windowsupdate",
    "update history": "ms-settings:windowsupdate-history",
    "advanced update": "ms-settings:windowsupdate-options",
    "windows insider": "ms-settings:windowsinsider",
    "delivery optimization": "ms-settings:delivery-optimization",
}

SYSTEM_CONTROLS = {
    "control panel": "control.exe",
    "device manager": "devmgmt.msc",
    "disk management": "diskmgmt.msc",
    "partitions": "diskmgmt.msc",
    "services": "services.msc",
    "windows services": "services.msc",
    "registry editor": "regedit.exe",
    "regedit": "regedit.exe",
    "task scheduler": "taskschd.msc",
    "event viewer": "eventvwr.msc",
    "group policy": "gpedit.msc",
    "gpedit": "gpedit.msc",
    "local security policy": "secpol.msc",
    "secpol": "secpol.msc",
    "computer management": "compmgmt.msc",
    "windows firewall": "wf.msc",
    "defender firewall": "wf.msc",
    "firewall": "wf.msc",
    "firewall settings": "wf.msc",
    "certificate manager": "certmgr.msc",
    "certificates": "certmgr.msc",
    "tpm": "tpm.msc",
    "tpm management": "tpm.msc",
    "shared folders": "fsmgmt.msc",
    "resource monitor": "resmon.exe",
    "resmon": "resmon.exe",
    "performance monitor": "perfmon.exe",
    "perfmon": "perfmon.exe",
    "system information": "msinfo32.exe",
    "msinfo32": "msinfo32.exe",
    "system configuration": "msconfig.exe",
    "msconfig": "msconfig.exe",
    "directx": "dxdiag.exe",
    "dxdiag": "dxdiag.exe",
    "disk cleanup": "cleanmgr.exe",
    "programs and features": "appwiz.cpl",
    "uninstall": "appwiz.cpl",
    "uninstall apps": "appwiz.cpl",
    "add or remove programs": "appwiz.cpl",
    "network connections": "ncpa.cpl",
    "network adapters": "ncpa.cpl",
    "adapter settings": "ncpa.cpl",
    "sound control panel": "mmsys.cpl",
    "audio devices": "mmsys.cpl",
    "playback devices": "mmsys.cpl",
    "recording devices": "mmsys.cpl",
    "power options": "powercfg.cpl",
    "power plan": "powercfg.cpl",
    "edit power plan": "powercfg.cpl",
    "system properties": "sysdm.cpl",
    "environment variables": "rundll32.exe sysdm.cpl,EditEnvironmentVariables",
    "mouse properties": "main.cpl",
    "internet options": "inetcpl.cpl",
    "date and time control": "timedate.cpl",
    "region control": "intl.cpl",
    "credential manager": "control.exe /name Microsoft.CredentialManager",
    "color management": "colorcpl.exe",
    "user accounts control": "netplwiz.exe",
    "netplwiz": "netplwiz.exe",
    "component services": "dcomcnfg.exe",
    "character map": "charmap.exe",
    "on-screen keyboard": "osk.exe",
    "osk": "osk.exe",
    "magnifier": "magnify.exe",
    "remote desktop": "mstsc.exe",
    "mstsc": "mstsc.exe",
    "windows tools": "control.exe admintools",
    "administrative tools": "control.exe admintools",
    "memory diagnostic": "mdsched.exe",
    "snipping tool": "ms-screenclip:",
    "microsoft store": "ms-windows-store:",
    "store": "ms-windows-store:",
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "xbox": "xbox:",
    "startup folder": "shell:Startup",
    "apps folder": "shell:AppsFolder",
    "installed apps folder": "shell:AppsFolder",
    "printers folder": "shell:PrintersFolder",
    "network connections folder": "shell:ConnectionsFolder",
}

_ALLOWED_URI_SCHEMES = (
    "ms-settings:", "windowsdefender:", "ms-windows-store:",
    "ms-clock:", "ms-screenclip:", "xbox:", "bingmaps:",
    "outlookmail:", "outlookcal:", "shell:",
)
_START_APPS_CACHE: dict[str, str] | None = None
_START_APPS_LOCK = threading.Lock()


def _failure(message: str, **details) -> dict:
    return {"error": message, "verified": False, "final_reply": message, **details}


def _start_menu_dirs() -> list[Path]:
    dirs = []
    for env in ("APPDATA", "PROGRAMDATA"):
        base = os.environ.get(env)
        if base:
            candidate = Path(base) / "Microsoft/Windows/Start Menu/Programs"
            if candidate.is_dir():
                dirs.append(candidate)
    for desktop in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if desktop.is_dir():
            dirs.append(desktop)
    return dirs


def _normalize_control_key(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.strip().lower())
    cleaned = re.sub(r"^(?:open|show|go to|launch|start)\s+", "", cleaned).strip()
    cleaned = re.sub(r"\s+(?:in|on)\s+settings$", "", cleaned).strip()
    cleaned = re.sub(r"\s+(?:page|menu|panel|tab|section)$", "", cleaned).strip()
    return cleaned


def _resolve_settings_or_control(raw_name: str) -> tuple[str | None, bool]:
    """Resolve a Windows Settings URI, Control Panel applet, or system utility.

    Returns (destination_or_command, is_synthesized_settings_uri).
    """
    low = re.sub(r"\s+", " ", raw_name.strip().lower())
    if not low:
        return None, False
    if low.startswith(_ALLOWED_URI_SCHEMES):
        return low, False
    if low in SETTINGS_PAGES:
        return SETTINGS_PAGES[low], False
    if low in SYSTEM_CONTROLS:
        return SYSTEM_CONTROLS[low], False

    norm = _normalize_control_key(low)
    for candidate in (
        norm,
        re.sub(r"\s+(?:settings?|options?|controls?)$", "", norm).strip(),
        f"{re.sub(r'\s+(?:settings?|options?)$', '', norm).strip()} settings".strip(),
    ):
        if candidate in SETTINGS_PAGES:
            return SETTINGS_PAGES[candidate], False
        if candidate in SYSTEM_CONTROLS:
            return SYSTEM_CONTROLS[candidate], False

    # Token-based fallback only for non-path queries (avoid matching filenames/paths).
    if "/" not in low and "\\" not in low and "." not in low:
        base = re.sub(r"\s+(?:settings?|options?|controls?)$", "", norm).strip()
        words = set(base.split())
        if words:
            best_score = 0.0
            best_dest = None
            for mapping in (SETTINGS_PAGES, SYSTEM_CONTROLS):
                for key, dest in mapping.items():
                    k_words = set(key.split())
                    if words == k_words or (words <= k_words and len(words) >= 1 and ("setting" in low or len(words) == len(k_words))):
                        score = len(words) / len(k_words)
                        if score > best_score:
                            best_score = score
                            best_dest = dest
            if best_dest is not None:
                return best_dest, False
        if ("setting" in low or "in settings" in low) and base:
            slug = re.sub(r"[^a-z0-9-]+", "-", base).strip("-")
            if slug:
                return f"ms-settings:{slug}", True
    return None, False


def _launch_target_spec(spec: str) -> None:
    if spec.startswith(("control.exe ", "rundll32.exe ")):
        subprocess.Popen(shlex.split(spec, posix=False), creationflags=_NO_WINDOW)
        return
    os.startfile(spec)


def _get_start_apps() -> dict[str, str]:
    """Lazily discover UWP / Microsoft Store & Start Menu AppIDs via Get-StartApps."""
    global _START_APPS_CACHE
    with _START_APPS_LOCK:
        if _START_APPS_CACHE is not None:
            return _START_APPS_CACHE
        mapping: dict[str, str] = {}
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-StartApps | ForEach-Object { \"$($_.Name)`t$($_.AppID)\" }",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=_NO_WINDOW,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if "\t" not in line:
                        continue
                    name, app_id = line.split("\t", 1)
                    k = re.sub(r"\s+", " ", name.strip().lower())
                    v = app_id.strip()
                    if k and v and k not in mapping:
                        mapping[k] = v
        except Exception:
            pass
        _START_APPS_CACHE = mapping
        return mapping


def _resolve_app(app_name: str) -> str | None:
    cleaned = app_name.strip().lower()
    cleaned = re.sub(r"\s+(?:app|application)$", "", cleaned).strip()
    target = APP_ALIASES.get(cleaned, cleaned)
    if target.startswith(_ALLOWED_URI_SCHEMES) or target.endswith(":"):
        return target
    control_dest, _ = _resolve_settings_or_control(cleaned)
    if control_dest and (
        cleaned in SETTINGS_PAGES
        or cleaned in SYSTEM_CONTROLS
        or not control_dest.startswith("ms-settings:")
        or "setting" in cleaned
    ):
        return control_dest
    if target.lower().endswith((".lnk", ".exe", ".html")) and Path(target).is_file():
        return target
    if "comet" in cleaned:
        for p in (
            Path(os.environ.get("LOCALAPPDATA", "")) / "Perplexity/Comet/Application/comet.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Comet/comet.exe",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Perplexity/Comet/Application/comet.exe",
        ):
            if p.exists():
                return str(p)
    # Specific known installation paths
    if "antigravity" in cleaned or "anti-gravity" in cleaned:
        for p in (Path(r"E:\Antigravity IDE\Antigravity IDE.exe"),
                  Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Antigravity IDE/_/Antigravity IDE.exe"):
            if p.exists():
                return str(p)
    for suffix in ("", ".exe", ".cmd", ".bat"):
        found = shutil.which(target + suffix)
        if found:
            return found
    key_name = target if target.endswith(".exe") else target + ".exe"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{key_name}") as key:
                value, _ = winreg.QueryValueEx(key, None)
                expanded = os.path.expandvars(str(value)).strip('"')
                if expanded and Path(expanded).exists():
                    return expanded
        except OSError:
            continue
    best = None
    stem = Path(target).stem.lower()
    clean_target = re.sub(r"[-_\s]+", "", stem)
    for directory in _start_menu_dirs():
        try:
            entries = list(directory.rglob("*.lnk")) + list(directory.rglob("*.exe"))
        except OSError:
            continue
        for entry in entries:
            name = entry.stem.lower()
            clean_name = re.sub(r"[-_\s]+", "", name)
            if clean_name == clean_target:
                return str(entry)
            score = 0 if name == stem else 1 if name.startswith(stem) else 2 if (stem in name or clean_target in clean_name) else 3
            if score < 3 and (best is None or score < best[0]):
                best = (score, str(entry))
    if best is not None:
        return best[1]

    # Fallback: resolve installed Windows Store / UWP / Start Menu apps via shell:AppsFolder.
    start_apps = _get_start_apps()
    if start_apps:
        if cleaned in start_apps:
            return f"shell:AppsFolder\\{start_apps[cleaned]}"
        for app_title, app_id in start_apps.items():
            if app_title.startswith(cleaned) or clean_target == re.sub(r"[-_\s]+", "", app_title):
                return f"shell:AppsFolder\\{app_id}"
        for app_title, app_id in start_apps.items():
            if cleaned in app_title or clean_target in re.sub(r"[-_\s]+", "", app_title):
                return f"shell:AppsFolder\\{app_id}"
    return None


async def launch_application(context: ToolContext, app_name: str) -> dict:
    path = await asyncio.to_thread(_resolve_app, app_name)
    if path is None:
        return _failure(f"Could not find an application matching '{app_name}'.")
    try:
        await asyncio.to_thread(_launch_target_spec, path)
    except OSError as exc:
        return _failure(f"Could not launch '{app_name}': {exc}")
    return {"launched": app_name, "resolved_path": path, "status": "requested",
            "verified": False, "final_reply": f"Launch requested for {app_name}; window readiness is not verified."}


def _collect_diagnostics() -> dict:
    cpu = psutil.cpu_percent(interval=0.4)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(Path.home().anchor or "C:\\")
    battery = psutil.sensors_battery()
    connections = None
    try:
        connections = sum(c.status == "ESTABLISHED" for c in psutil.net_connections(kind="inet"))
    except (psutil.AccessDenied, PermissionError):
        pass
    processes = []
    try:
        for proc in sorted(psutil.process_iter(["name", "memory_info"]),
                           key=lambda p: p.info["memory_info"].rss if p.info.get("memory_info") else 0,
                           reverse=True)[:5]:
            if proc.info.get("memory_info"):
                processes.append({"name": proc.info.get("name") or "?",
                                  "ram_mb": round(proc.info["memory_info"].rss / 1048576, 1)})
    except (psutil.Error, OSError):
        pass
    return {
        "cpu_percent": cpu, "cpu_cores": psutil.cpu_count(logical=True),
        "ram_total_gb": round(memory.total / 1073741824, 2),
        "ram_used_gb": round(memory.used / 1073741824, 2),
        "ram_available_gb": round(memory.available / 1073741824, 2), "ram_percent": memory.percent,
        "battery_percent": round(battery.percent, 1) if battery else None,
        "battery_plugged_in": battery.power_plugged if battery else None,
        "disk_total_gb": round(disk.total / 1073741824, 2),
        "disk_free_gb": round(disk.free / 1073741824, 2), "disk_percent": disk.percent,
        "established_connections": connections, "top_processes_by_ram": processes,
    }


def _diagnostics_reply(data: dict) -> str:
    parts = [
        f"CPU {data['cpu_percent']:.0f}%",
        f"RAM {data['ram_used_gb']:.1f}/{data['ram_total_gb']:.1f} GB ({data['ram_percent']:.0f}% used)",
        f"disk {data['disk_free_gb']:.0f} GB free ({data['disk_percent']:.0f}% used)",
    ]
    if data.get("battery_percent") is not None:
        power = "charging" if data.get("battery_plugged_in") else "on battery"
        parts.append(f"battery {data['battery_percent']:.0f}% ({power})")
    return "PC status: " + ", ".join(parts) + "."


async def get_pc_diagnostics(context: ToolContext) -> dict:
    data = await asyncio.to_thread(_collect_diagnostics)
    return {**data, "verified": True, "final_reply": _diagnostics_reply(data)}


def _ensure_system_helper() -> Path:
    from core.config_manager import ConfigManager
    with _HELPER_LOCK:
        windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
        compiler = windows / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not compiler.exists():
            compiler = windows / "Microsoft.NET/Framework/v4.0.30319/csc.exe"
        source = Path(__file__).with_name("system_helper.cs")
        exe = ConfigManager.data_dir() / "bin/system-helper.exe"
        if exe.exists() and exe.stat().st_mtime >= source.stat().st_mtime:
            return exe
        refs = [windows / "Microsoft.NET/assembly/GAC_MSIL/System.Runtime/v4.0_4.0.0.0__b03f5f7f11d50a3a/System.Runtime.dll",
                windows / "System32/WinMetadata/Windows.Devices.winmd",
                windows / "System32/WinMetadata/Windows.Foundation.winmd"]
        wpf_dir = windows / "Microsoft.NET/Framework64/v4.0.30319/WPF"
        if not wpf_dir.exists():
            wpf_dir = windows / "Microsoft.NET/Framework/v4.0.30319/WPF"
        uia_refs = [wpf_dir / "UIAutomationClient.dll", wpf_dir / "UIAutomationTypes.dll", wpf_dir / "WindowsBase.dll"]
        if not compiler.exists() or not all(p.exists() for p in refs) or not all(p.exists() for p in uia_refs):
            raise RuntimeError("Windows .NET compiler or Runtime references are missing.")
        refs.extend(uia_refs)
        exe.parent.mkdir(parents=True, exist_ok=True)
        temp = exe.with_suffix(".building.exe")
        compiled = subprocess.run(
            [str(compiler), "/nologo", "/target:exe", "/platform:anycpu", "/optimize+"]
            + [f"/reference:{r}" for r in refs] + [f"/out:{temp}", str(source)],
            capture_output=True, text=True, timeout=60, creationflags=_NO_WINDOW,
        )
        if compiled.returncode:
            raise RuntimeError((compiled.stdout + compiled.stderr)[:1000])
        temp.replace(exe)
        return exe


def uia_list_elements(hwnd: int = 0, limit: int = 50) -> list[dict]:
    """Return visible interactive UI Automation controls for hwnd (0 = foreground)."""
    if hwnd and not win32gui.IsWindow(hwnd):
        return []
    try:
        exe = _ensure_system_helper()
        proc = subprocess.run(
            [str(exe), "uia_list", str(int(hwnd or 0)), str(max(5, min(120, int(limit))))],
            capture_output=True, text=True, timeout=3.0, creationflags=_NO_WINDOW,
        )
    except Exception:
        return []
    items: list[dict] = []
    for line in (proc.stdout or "").splitlines():
        if not line.startswith("uia="):
            continue
        parts = line[4:].split("|", 4)
        if len(parts) != 5:
            continue
        try:
            cx_s, cy_s = parts[1].split(",", 1)
            rx, ry, rw, rh = [int(v) for v in parts[2].split(",", 3)]
            items.append({
                "type": parts[0],
                "cx": int(cx_s), "cy": int(cy_s),
                "rect": (rx, ry, rw, rh),
                "name": parts[3].strip(),
                "id": parts[4].strip(),
            })
        except Exception:
            continue
    return items


def uia_find_element(query: str, hwnd: int = 0, min_score: int = 82) -> dict | None:
    """Locate a desktop UI control deterministically via Windows UI Automation."""
    q = str(query or "").strip()
    if not q:
        return None
    if hwnd and not win32gui.IsWindow(hwnd):
        return None
    try:
        exe = _ensure_system_helper()
        proc = subprocess.run(
            [str(exe), "uia_find", str(int(hwnd or 0)), q],
            capture_output=True, text=True, timeout=3.0, creationflags=_NO_WINDOW,
        )
        data = _parse_helper_output(proc.stdout or "")
        if proc.returncode != 0 or data.get("found") != "1":
            return None
        score = int(data.get("score") or 0)
        if score < min_score:
            return None
        rx, ry, rw, rh = [int(v) for v in data["rect"].split(",", 3)]
        raw_label = data.get("name") or data.get("id") or q
        try:
            from tools.native_win32 import clean_control_name
            safe_label = clean_control_name(raw_label) or q
        except Exception:
            safe_label = raw_label
        return {
            "x": int(data["cx"]),
            "y": int(data["cy"]),
            "rect": (rx, ry, rw, rh),
            "type": data.get("type", ""),
            "label": safe_label,
            "score": score,
            "source": "uia",
        }
    except Exception:
        return None


def _parse_helper_output(output: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.strip().splitlines() if "=" in line)


def _run_helper(*args: str) -> tuple[dict, int]:
    exe = _ensure_system_helper()
    result = subprocess.run([str(exe), *args], capture_output=True, text=True,
                            timeout=25, creationflags=_NO_WINDOW)
    return _parse_helper_output(result.stdout), result.returncode


def _radio_command(kind: str, operation: str) -> dict:
    label = "Bluetooth" if kind == "bluetooth" else "Wi-Fi"
    try:
        data, code = _run_helper("radio", kind, operation)
    except Exception as exc:
        return _failure(f"Could not control {label}: {exc}")
    current = data.get("current", "unknown")
    desired = data.get("desired")
    details = {"radio": kind, "current_state": current, "previous_state": data.get("previous"),
               "desired_state": desired, "access": data.get("access")}
    if code or current not in ("on", "off", "disabled") or (desired and current != desired):
        reason = "The adapter is missing or disabled in Device Manager." if data.get("error") == "not_found" else (
            "Windows denied access; check the radio in Settings." if code == 3 else
            data.get("detail") or "Windows did not confirm the requested state.")
        return _failure(f"Could not set/read {label}. {reason} Current state: {current}.", **details)
    if operation == "status":
        reply = f"{label} is {current}."
    elif data.get("changed") == "false":
        reply = f"{label} is already {current} (verified)."
    else:
        reply = f"{label} is now {current} (verified)."
    return {**details, "verified": True, "changed": data.get("changed") == "true", "final_reply": reply}


def _volume_command(operation: str, value: int | None) -> dict:
    try:
        args = ("volume", operation) + ((str(value),) if value is not None else ())
        data, code = _run_helper(*args)
        current = int(data["current"])
        muted = data["muted"] == "true"
        before = int(data["previous"])
        expected = None
        if operation in ("set", "up", "down"):
            amount = value if value is not None else 10
            expected = max(0, min(100, amount if operation == "set" else before + amount * (1 if operation == "up" else -1)))
        expected_mute = True if operation == "mute" else False if operation == "unmute" else (
            data.get("previous_muted") != "true" if operation == "togglemute" else None)
        if expected is not None and expected > 0:
            expected_mute = False
        if code or (expected is not None and abs(current - expected) > 1) or (expected_mute is not None and muted != expected_mute):
            return _failure(f"Volume change was not confirmed. Current volume: {current}%, {'muted' if muted else 'unmuted'}.")
        return {"volume": current, "muted": muted, "verified": True,
                "final_reply": f"Volume: {current}%, {'muted' if muted else 'unmuted'} (verified)."}
    except Exception as exc:
        return _failure(f"Could not control volume: {exc}")


def _read_brightness() -> int | None:
    script = "$ErrorActionPreference='Stop'; (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness"
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
        return int(result.stdout.strip()) if result.returncode == 0 else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def _brightness_command(action: str, value: int | None) -> dict:
    previous = _read_brightness()
    if previous is None:
        return _failure("Windows did not expose brightness control for this display.")
    if action == "brightness_status":
        return {"brightness": previous, "verified": True, "final_reply": f"Brightness: {previous}%."}
    amount = value if value is not None else 10
    desired = amount if action == "set_brightness" else previous + amount * (1 if action == "brightness_up" else -1)
    desired = max(0, min(100, desired))
    script = ("$ErrorActionPreference='Stop'; "
              "$m=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1; "
              "if (!$m) {throw 'No brightness device'}; "
              f"$r=Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Brightness=[byte]{desired};Timeout=0}}; "
              "if ($r.ReturnValue -ne 0) {throw 'Brightness driver rejected the change'}")
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
        if result.returncode:
            return _failure("Windows rejected the brightness change.")
        current = _read_brightness()
        if current != desired:
            return _failure(f"Brightness change was not confirmed. Current brightness: {current}%.")
        return {"brightness": current, "verified": True, "final_reply": f"Brightness: {current}% (verified)."}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _failure(f"Could not set brightness: {exc}")


async def control_system(
    context: ToolContext, action: str, value: int | None = None, delay_seconds: int | None = None
) -> dict:
    if action not in SYSTEM_ACTIONS:
        return _failure(f"Unsupported system action: {action}.")
    if value is not None and (type(value) is not int or not 0 <= value <= 100):
        return _failure("The value must be an integer from 0 to 100.")
    if delay_seconds is not None and (type(delay_seconds) is not int or not 0 <= delay_seconds <= 3600):
        return _failure("delay_seconds must be an integer from 0 to 3600.")
    if action in ("set_volume", "set_brightness") and value is None:
        return _failure(f"{action} requires a value from 0 to 100.")
    for kind in ("bluetooth", "wifi"):
        if action.startswith(kind + "_") or action == "toggle_" + kind:
            operation = "toggle" if action.startswith("toggle_") else action[len(kind) + 1:]
            return await asyncio.to_thread(_radio_command, kind, operation)
    volume_ops = {"set_volume": "set", "volume_up": "up", "volume_down": "down",
                  "volume_status": "get", "mute": "mute", "unmute": "unmute", "toggle_mute": "togglemute"}
    if action in volume_ops:
        return await asyncio.to_thread(_volume_command, volume_ops[action], value)
    if "brightness" in action:
        return await asyncio.to_thread(_brightness_command, action, value)
    media = {"media_play_pause": "playpause", "media_next": "nexttrack", "media_previous": "prevtrack"}
    if action in media:
        try:
            await asyncio.to_thread(pyautogui.press, media[action])
            return {"action": action, "status": "shortcut_sent", "verified": False,
                    "final_reply": "Media key sent; playback state is not verified."}
        except Exception as exc:
            return _failure(f"Could not send the media key: {exc}")
    if action in {"shutdown", "restart", "sleep", "hibernate"} and safety_guards_enabled(context):
        if not await context.ask_confirmation(f"Confirm {action}", f"Hero wants to {action} this PC. Unsaved work may be affected. Allow?"):
            return _failure("Power action cancelled.", declined=True)
    try:
        if action == "lock":
            if not _user32.LockWorkStation():
                return _failure("Windows rejected the lock request.")
        elif action in ("shutdown", "restart", "hibernate"):
            delay = 15 if delay_seconds is None else int(delay_seconds)
            args = ["shutdown", "/h"] if action == "hibernate" else ["shutdown", "/s" if action == "shutdown" else "/r", "/t", str(delay)]
            result = await asyncio.to_thread(subprocess.run, args, capture_output=True, timeout=10, creationflags=_NO_WINDOW)
            if result.returncode:
                return _failure("Windows rejected the power request.")
        elif action == "sleep":
            def suspend():
                if not _powrprof.SetSuspendState(False, False, False):
                    raise OSError("Windows rejected sleep.")
            await asyncio.to_thread(suspend)
        delay_val = 15 if delay_seconds is None else int(delay_seconds)
        return {"action": action, "status": "requested", "verified": False,
                "final_reply": f"{action.capitalize()} requested from Windows." + (
                    f" Scheduled in {delay_val} seconds; run shutdown /a to cancel." if action in ("shutdown", "restart") else "")}
    except Exception as exc:
        return _failure(f"Could not request {action}: {exc}")


def _eligible_window(hwnd: int) -> bool:
    try:
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return False
        if win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
            return False
        if win32gui.GetWindowText(hwnd).strip() in ("", "Hero", "Program Manager"):
            return False
        if win32gui.GetClassName(hwnd) in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"):
            return False
        cloaked = ctypes.c_int()
        if _dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return False
        return True
    except Exception:
        return False


def _list_windows() -> list[dict]:
    windows = []
    def collect(hwnd, _):
        if _eligible_window(hwnd):
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            try:
                process = psutil.Process(pid).name()
            except psutil.Error:
                process = ""
            windows.append({"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd), "process": process})
    win32gui.EnumWindows(collect, None)
    return windows


def _target_window(context: ToolContext, target: str) -> tuple[int | None, str | None]:
    needle = target.strip().lower()
    if needle in ("", "this", "current", "active", "this window", "current window", "active window"):
        if context.target_hwnd and _eligible_window(context.target_hwnd):
            return context.target_hwnd, None
        return None, "No working window was captured. Focus your app, then summon Hero."
    windows = _list_windows()
    process_needle = Path(APP_ALIASES.get(needle, needle)).stem.lower()
    exact = [w for w in windows if w["title"].lower() == needle]
    matches = exact or [w for w in windows if needle in w["title"].lower() or Path(w["process"]).stem.lower() == process_needle]
    if not matches:
        return None, f"No visible window matched '{target}'."
    if len(matches) > 1:
        if any(w["hwnd"] == context.target_hwnd for w in matches):
            return context.target_hwnd, None
        return None, "More than one window matched. Use a specific title: " + "; ".join(w["title"] for w in matches[:4])
    return matches[0]["hwnd"], None


def _focus_window(hwnd: int) -> bool:
    """Focus without injecting workaround keys; never act on a wrong window."""
    if not _eligible_window(hwnd):
        return False
    attached = []
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        current = win32api.GetCurrentThreadId()
        foreground = win32gui.GetForegroundWindow()
        threads = {win32process.GetWindowThreadProcessId(hwnd)[0]}
        if foreground:
            threads.add(win32process.GetWindowThreadProcessId(foreground)[0])
        for other in threads - {current}:
            try:
                win32process.AttachThreadInput(current, other, True)
                attached.append(other)
            except Exception:
                pass
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
        for _ in range(10):
            if win32gui.GetForegroundWindow() == hwnd:
                return True
            time.sleep(0.03)
    except Exception:
        return False
    finally:
        for other in reversed(attached):
            try:
                win32process.AttachThreadInput(win32api.GetCurrentThreadId(), other, False)
            except Exception:
                pass
    return False


def _apply_window_action(hwnd: int, action: str) -> dict:
    try:
        title = win32gui.GetWindowText(hwnd)
        if action == "focus":
            verified = _focus_window(hwnd)
        elif action == "close":
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            time.sleep(0.15)
            closed = not win32gui.IsWindow(hwnd)
            return {"action": action, "window": title, "verified": closed,
                    "status": "closed" if closed else "requested",
                    "final_reply": f"Closed {title}." if closed else f"Close requested for {title}; it may need confirmation for unsaved work."}
        else:
            modes = {"minimize": win32con.SW_MINIMIZE, "maximize": win32con.SW_MAXIMIZE, "restore": win32con.SW_RESTORE}
            win32gui.ShowWindow(hwnd, modes[action])
            verified = False
            for _ in range(12):
                iconic = bool(win32gui.IsIconic(hwnd))
                zoomed = bool(_user32.IsZoomed(hwnd))
                verified = iconic if action == "minimize" else zoomed if action == "maximize" else not iconic and not zoomed
                if verified:
                    break
                time.sleep(0.04)
        if not verified:
            return _failure(f"Windows did not confirm {action} for {title}.")
        return {"action": action, "window": title, "verified": True,
                "final_reply": f"Window {action} verified: {title}."}
    except Exception as exc:
        return _failure(f"Window action failed: {exc}")


def _send_keys(hwnd: int, keys: tuple[str, ...], action: str) -> dict:
    if not _focus_window(hwnd) or win32gui.GetForegroundWindow() != hwnd:
        return _failure("Could not focus the target window. No shortcut was sent.")
    title = win32gui.GetWindowText(hwnd)
    try:
        pyautogui.hotkey(*keys)
    except Exception as exc:
        return _failure(f"Could not send the shortcut: {exc}")
    return {"action": action, "window": title, "keys": "+".join(keys), "target_verified": True,
            "verified": False, "status": "shortcut_sent",
            "final_reply": f"{action.replace('_', ' ').capitalize()} shortcut sent to {title}; the app's result is not verified."}


def _work_area_for(hwnd: int) -> tuple[int, int, int, int]:
    """Return usable desktop work area (left, top, width, height) excluding taskbar."""
    try:
        mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        info = win32api.GetMonitorInfo(mon)
        wl, wt, wr, wb = info["Work"]
        return int(wl), int(wt), max(320, int(wr - wl)), max(240, int(wb - wt))
    except Exception:
        left, top, right, bottom = 0, 0, int(win32api.GetSystemMetrics(0)), int(win32api.GetSystemMetrics(1))
        return left, top, max(320, right - left), max(240, bottom - top)


def _snap_window_half(hwnd: int, side: str) -> dict | None:
    """Position hwnd cleanly on the exact left or right 50% desktop half without Snap Assist."""
    try:
        title = win32gui.GetWindowText(hwnd)
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        wl, wt, ww, wh = _work_area_for(hwnd)
        half_w = ww // 2
        x = wl if side == "left" else (wl + half_w)
        w = half_w if side == "left" else (ww - half_w)
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOP,
            x,
            wt,
            w,
            wh,
            win32con.SWP_SHOWWINDOW,
        )
        _focus_window(hwnd)
        return {
            "action": f"snap_{side}",
            "window": title,
            "bounds": [x, wt, w, wh],
            "verified": True,
            "final_reply": f"Placed {title} on the {side} half of your screen.",
        }
    except Exception:
        return None


async def control_window(context: ToolContext, action: str, target: str = "", value: int | None = None) -> dict:
    if action not in WINDOW_ACTIONS:
        return _failure(f"Unsupported window action: {action}.")
    if action == "list_windows":
        windows = await asyncio.to_thread(_list_windows)
        shown = windows[:50]
        if windows:
            titles = "; ".join(w["title"] for w in shown[:5])
            extra = len(windows) - min(5, len(shown))
            reply = f"{len(windows)} app window(s) open: {titles}" + (f"; and {extra} more." if extra > 0 else ".")
        else:
            reply = "No eligible app windows are open."
        return {"windows": shown, "count": len(windows), "verified": True, "final_reply": reply}
    if action in ("minimize_all", "show_desktop"):
        windows = await asyncio.to_thread(_list_windows)
        results = [await asyncio.to_thread(_apply_window_action, w["hwnd"], "minimize") for w in windows]
        count = sum(r.get("verified", False) for r in results)
        if any("error" in r for r in results):
            return _failure(f"Minimized {count} windows; some windows could not be minimized.")
        return {"action": action, "count": count, "verified": True, "final_reply": f"Minimized {count} windows (verified)."}
    if action == "close_all":
        windows = await asyncio.to_thread(_list_windows)
        kept: list[str] = []
        raw_t = (target or "").strip().lower()
        if raw_t.startswith("except:"):
            kept = [
                Path(APP_ALIASES.get(k.strip(), k.strip())).stem.lower()
                for k in re.split(r"\s*,\s*|\s+and\s+", raw_t[7:])
                if k.strip()
            ]
        closed = 0
        for w in windows:
            w_proc = Path(w.get("process") or "").stem.lower()
            w_title = (w.get("title") or "").lower()
            if kept and any(k in w_title or k == w_proc for k in kept):
                continue
            try:
                win32gui.PostMessage(w["hwnd"], win32con.WM_CLOSE, 0, 0)
                closed += 1
            except Exception:
                pass
        return {
            "action": "close_all",
            "count": closed,
            "verified": True,
            "final_reply": f"Requested {closed} open app window(s) to close cleanly." if closed else "No open app windows to close.",
        }
    if action == "split_screen":
        windows = await asyncio.to_thread(_list_windows)
        left_h = right_h = None
        if "|" in (target or ""):
            l_q, r_q = [p.strip().lower() for p in target.split("|", 1)]
            l_proc = Path(APP_ALIASES.get(l_q, l_q)).stem.lower()
            r_proc = Path(APP_ALIASES.get(r_q, r_q)).stem.lower()
            for w in windows:
                wp = Path(w.get("process") or "").stem.lower()
                wt = (w.get("title") or "").lower()
                if left_h is None and (l_q in wt or wp == l_proc):
                    left_h = w["hwnd"]
                elif right_h is None and w["hwnd"] != left_h and (r_q in wt or wp == r_proc):
                    right_h = w["hwnd"]
        else:
            visible = [w for w in windows if not win32gui.IsIconic(w["hwnd"])]
            pool = visible if len(visible) >= 2 else windows
            if len(pool) >= 2:
                left_h, right_h = pool[0]["hwnd"], pool[1]["hwnd"]
        if not left_h or not right_h:
            return _failure("Need at least two open app windows to make a two-half split screen.")
        r1 = await asyncio.to_thread(_snap_window_half, left_h, "left")
        r2 = await asyncio.to_thread(_snap_window_half, right_h, "right")
        if r1 and r2:
            return {
                "action": "split_screen",
                "left_window": r1["window"],
                "right_window": r2["window"],
                "verified": True,
                "final_reply": f"Split screen ready: {r1['window']} (left) & {r2['window']} (right).",
            }
        return _failure("Could not arrange the two windows side by side.")
    hwnd, error = await asyncio.to_thread(_target_window, context, target)
    if error:
        return _failure(error)
    if action == "switch_to_previous":
        windows = await asyncio.to_thread(_list_windows)
        others = [w for w in windows if w["hwnd"] != hwnd and not win32gui.IsIconic(w["hwnd"])]
        if not others:
            return _failure("No other working window is available.")
        hwnd = others[0]["hwnd"]
        action = "focus"
    if action in ("minimize", "maximize", "restore", "focus", "close"):
        result = await asyncio.to_thread(_apply_window_action, hwnd, action)
    elif action in ("snap_left", "snap_right"):
        side = "left" if action == "snap_left" else "right"
        snap_res = await asyncio.to_thread(_snap_window_half, hwnd, side)
        if snap_res is not None:
            result = snap_res
        else:
            result = await asyncio.to_thread(_send_keys, hwnd, ("win", side), action)
    else:
        tabs = {"next_tab": ("ctrl", "tab"), "previous_tab": ("ctrl", "shift", "tab"),
                "new_tab": ("ctrl", "t"), "close_tab": ("ctrl", "w"), "reopen_tab": ("ctrl", "shift", "t")}
        if action == "go_to_tab":
            if type(value) is not int or not 1 <= value <= 9:
                return _failure("Tab number must be from 1 to 9 (9 selects the last tab).")
            keys = ("ctrl", str(value))
        else:
            keys = tabs[action]
        result = await asyncio.to_thread(_send_keys, hwnd, keys, action)
    if "error" not in result and action != "close":
        context.target_hwnd = hwnd
        if context.set_target:
            context.set_target(hwnd)
    return result


async def send_shortcut(context: ToolContext, action: str, target: str = "") -> dict:
    if action not in SHORTCUTS:
        return _failure(f"Unsupported shortcut: {action}.")
    hwnd, error = await asyncio.to_thread(_target_window, context, target)
    if error:
        return _failure(error)
    result = await asyncio.to_thread(_send_keys, hwnd, SHORTCUTS[action], action)
    if "error" not in result and context.set_target:
        context.set_target(hwnd)
    return result


async def manage_window_state(context: ToolContext, action: str) -> dict:
    """Compatibility for tools referenced by older stored conversations."""
    if action in ("minimize_all", "show_desktop"):
        return await control_window(context, action)
    return await control_system(context, action)


_KNOWN_SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "ai mode": "https://www.google.com/search?udm=50&aep=11",
    "gemini": "https://gemini.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com",
    "perplexity": "https://www.perplexity.ai",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google chat": "https://chat.google.com",
    "gchat": "https://chat.google.com",
    "google meet": "https://meet.google.com",
    "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com",
    "google calendar": "https://calendar.google.com",
    "whatsapp web": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "linkedin": "https://www.linkedin.com",
    "stackoverflow": "https://stackoverflow.com",
}


def _normalize_web_target(raw: str) -> str:
    cleaned = raw.strip()
    low = cleaned.lower()
    if low in _KNOWN_SITES:
        return _KNOWN_SITES[low]
    parsed = urlparse(cleaned)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return cleaned
    if re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s\\'\"<>]*)?", cleaned):
        return "https://" + cleaned
    return "https://www.google.com/search?q=" + quote_plus(cleaned)


async def open_item(context: ToolContext, target: str, browser: str = "") -> dict:
    target = target.strip()
    name = target.lower()
    browser_name = browser.strip().lower()

    def _pick_dir(*candidates: Path) -> Path:
        for c in candidates:
            if c.exists():
                return c
        return candidates[0]

    folders = {
        "home": Path.home(),
        "downloads": _pick_dir(Path.home() / "Downloads"),
        "documents": _pick_dir(Path.home() / "Documents", Path.home() / "OneDrive" / "Documents"),
        "desktop": _pick_dir(Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"),
        "pictures": _pick_dir(Path.home() / "Pictures", Path.home() / "OneDrive" / "Pictures"),
        "music": _pick_dir(Path.home() / "Music", Path.home() / "OneDrive" / "Music"),
        "musics": _pick_dir(Path.home() / "Music", Path.home() / "OneDrive" / "Music"),
        "my music": _pick_dir(Path.home() / "Music", Path.home() / "OneDrive" / "Music"),
        "videos": _pick_dir(Path.home() / "Videos", Path.home() / "OneDrive" / "Videos"),
        "my photos": _pick_dir(Path.home() / "Pictures", Path.home() / "OneDrive" / "Pictures"),
        "my codes": _pick_dir(Path.home() / "Documents" / "Codes", Path.home() / "Documents"),
        "codes": _pick_dir(Path.home() / "Documents" / "Codes", Path.home() / "Documents"),
        "arduino": _pick_dir(Path.home() / "Documents" / "Arduino", Path.home() / "Documents"),
        "my docs": _pick_dir(Path.home() / "Documents", Path.home() / "OneDrive" / "Documents"),
        "study docs": _pick_dir(Path.home() / "Documents", Path.home() / "OneDrive" / "Documents"),
        "my veos": _pick_dir(Path.home() / "Videos", Path.home() / "OneDrive" / "Videos"),
        "my videos": _pick_dir(Path.home() / "Videos", Path.home() / "OneDrive" / "Videos"),
        "my files": Path.home(),
        "my edits": _pick_dir(Path.home() / "Videos", Path.home() / "Documents"),
        "tours": _pick_dir(Path.home() / "Pictures", Path.home() / "OneDrive" / "Pictures"),
        "tour photos": _pick_dir(Path.home() / "Pictures", Path.home() / "OneDrive" / "Pictures"),
        "movies": _pick_dir(Path.home() / "Videos", Path.home() / "OneDrive" / "Videos"),
        "game codes": _pick_dir(Path.home() / "Documents" / "Games", Path.home() / "Documents"),
        "games": _pick_dir(Path.home() / "Documents" / "Games", Path.home() / "Documents"),
        "screen recordings": _pick_dir(Path.home() / "OneDrive" / "Videos" / "Screen Recordings"),
        "screenshots": _pick_dir(Path.home() / "OneDrive" / "Pictures" / "Screenshots"),
        "camera roll": _pick_dir(Path.home() / "OneDrive" / "Pictures" / "Camera Roll"),
        "captures": _pick_dir(Path.home() / ".hero" / "captures"),
        "hero captures": _pick_dir(Path.home() / ".hero" / "captures"),
    }
    if browser_name:
        browser_exe = await asyncio.to_thread(_resolve_app, browser_name)
        if browser_exe is None:
            return _failure(f"Could not find browser '{browser}'.")
        dest_url = _normalize_web_target(target)
        parsed = urlparse(dest_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            return _failure(f"Unsafe or invalid web URL for {browser}: {target}")
        try:
            await asyncio.to_thread(
                subprocess.Popen,
                [browser_exe, dest_url],
                creationflags=_NO_WINDOW,
            )
        except OSError as exc:
            return _failure(f"Could not open {dest_url} in {browser}: {exc}")
        return {
            "target": dest_url,
            "browser": browser_name,
            "status": "requested",
            "verified": False,
            "final_reply": f"Requested {browser.capitalize()} to open {dest_url}.",
        }

    if name in _KNOWN_SITES:
        return await open_item(context, _KNOWN_SITES[name])
    if name in ("this pc", "recycle bin"):
        destination = "shell:MyComputerFolder" if name == "this pc" else "shell:RecycleBinFolder"
        synthesized_uri = False
    else:
        destination, synthesized_uri = _resolve_settings_or_control(target)
    if destination is None:
        parsed = urlparse(target)
        if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password:
            destination = target
        else:
            path = folders.get(name) or Path(os.path.expandvars(target)).expanduser()
            if not path.exists():
                return _failure(f"File or folder not found: {target}.")
            if path.is_file() and path.suffix.lower() in {".exe", ".com", ".cmd", ".bat", ".ps1", ".vbs", ".js", ".msi", ".lnk", ".scr", ".py", ".reg", ".hta"}:
                return _failure("Use application launch or a confirmed command to execute programs, scripts or registry files.")
            destination = str(path.resolve())
    try:
        await asyncio.to_thread(_launch_target_spec, destination)
    except OSError as exc:
        if synthesized_uri:
            destination = "ms-settings:"
            try:
                await asyncio.to_thread(os.startfile, destination)
            except OSError as fallback_exc:
                return _failure(f"Could not open {target}: {fallback_exc}")
        else:
            return _failure(f"Could not open {target}: {exc}")
    reply = f"Open requested for {target}."
    if destination == "ms-settings:nightlight":
        reply += " Night Light itself was not changed; use the switch in Settings."
    return {"target": destination, "status": "requested", "verified": False, "final_reply": reply}


def _file_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


async def play_music(context: ToolContext, song_name: str = "") -> dict:
    """Find and open a song from user's music collection (Music folder)."""
    search_dirs = [Path.home() / "Music", Path.home() / "OneDrive" / "Music"]
    music_files: list[Path] = []
    for d in search_dirs:
        if d.is_dir():
            try:
                music_files.extend(f for f in d.glob("*.*") if f.suffix.lower() in {".mp3", ".wav", ".m4a", ".flac", ".aac"})
            except OSError:
                continue

    if not music_files:
        return _failure("No music files found in your music folders.")

    query = song_name.strip().lower()
    selected: Path | None = None
    if not query or query in {"music", "song", "random", "any song", "something"}:
        import random
        selected = random.choice(music_files)
    else:
        # Prefer an exact title, then the newest substring match, then the
        # best token overlap (newest first on ties) — never arbitrary order.
        exact = [f for f in music_files if f.stem.lower() == query]
        matches = exact or [f for f in music_files if query in f.stem.lower()]
        if matches:
            selected = max(matches, key=_file_mtime)
        else:
            tokens = query.split()
            scored = []
            for f in music_files:
                score = sum(1 for t in tokens if t in f.name.lower())
                if score > 0:
                    scored.append((score, f))
            if scored:
                scored.sort(key=lambda x: (-x[0], -_file_mtime(x[1])))
                selected = scored[0][1]

    if selected is None:
        return _failure(f"Could not find a song matching '{song_name}' in your music collection.")

    try:
        await asyncio.to_thread(os.startfile, str(selected))
    except Exception as exc:
        return _failure(f"Could not play {selected.name}: {exc}")
    # Opening the file hands it to the default player; Hero cannot hear or
    # read back playback, so this is never reported as verified.
    return {
        "song": selected.name,
        "path": str(selected),
        "status": "open_requested",
        "verified": False,
        "final_reply": f"Opened {selected.stem} in your default music player; playback is not verified.",
    }


async def web_search(context: ToolContext, query: str, engine: str = "google") -> dict:
    bases = {"google": "https://www.google.com/search?q=", "bing": "https://www.bing.com/search?q=",
             "youtube": "https://www.youtube.com/results?search_query="}
    query = query.strip()
    if engine not in bases or not query:
        return _failure("Use google, bing or youtube with a nonempty search query.")
    result = await open_item(context, bases[engine] + quote_plus(query))
    if "error" not in result:
        label = "YouTube" if engine == "youtube" else engine.capitalize()
        result["final_reply"] = f"Search requested on {label} for \"{query}\"; the results page is not verified."
    return result


def _output_preview(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:120]
    return ""


async def execute_safe_command(context: ToolContext, command: str) -> dict:
    command = command.strip()
    if not command:
        return _failure("Empty command.")
    if safety_guards_enabled(context) and context.config.confirm_mutating_commands and MUTATING_COMMAND.search(command):
        approved = await context.ask_confirmation("Confirm potentially destructive command",
                                                f"Hero wants to run:\n\n{command}\n\nThis may modify or delete data. Allow?")
        if not approved:
            return _failure("User declined to run this command.", declined=True)
    def run():
        try:
            completed = subprocess.run(command, shell=True, capture_output=True,
                                       timeout=context.config.command_timeout, cwd=str(Path.home()))
        except subprocess.TimeoutExpired:
            return _failure(f"Command timed out after {context.config.command_timeout:.0f}s and was terminated.", command=command)
        except OSError as exc:
            return _failure(f"Could not start command: {exc}")
        stdout = completed.stdout.decode("utf-8", errors="replace")[:_OUTPUT_LIMIT]
        stderr = completed.stderr.decode("utf-8", errors="replace")[:_OUTPUT_LIMIT]
        result = {"command": command, "exit_code": completed.returncode,
                  "stdout": stdout, "stderr": stderr}
        preview = _output_preview(stdout) or _output_preview(stderr)
        if completed.returncode == 0:
            result["verified"] = True
            result["final_reply"] = "Command completed (exit code 0)." + (f" Output: {preview}" if preview else "")
        else:
            result["error"] = f"Command exited with code {completed.returncode}."
            result["verified"] = False
            result["final_reply"] = result["error"] + (f" Output: {preview}" if preview else "")
        return result
    return await asyncio.to_thread(run)
