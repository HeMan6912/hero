"""500+ real, working Windows / Web / Shortcut / System / Media commands for Hero.

Every entry executes a real action (no stubs):
- ``settings``: opens native Windows 11 ``ms-settings:`` pages.
- ``tool``: launches built-in Windows utilities & Control Panel applets.
- ``url``: opens popular websites directly in your default browser.
- ``hotkey``: sends real keyboard shortcuts via ``pyautogui``.
- ``info``: reports live PC info (IP, battery, uptime, RAM, disk, hostname, Windows version).
- ``meta``: reports exact command count & category breakdown.

Wired as a late fallback inside ``core/local_commands.py`` so it never overrides
existing Hero commands or tests.
"""

from __future__ import annotations

import asyncio
import difflib
import os
import platform
import re
import socket
import subprocess
import time
import webbrowser

import psutil
import pyautogui

from core.events import ToolCall
from tools.tool_registry import ToolContext

# ---------------------------------------------------------------------------
# 1. Windows 11 Settings Pages (ms-settings:)
# ---------------------------------------------------------------------------
_SETTINGS_RAW: dict[str, str] = {
    "system settings": "ms-settings:system",
    "display settings": "ms-settings:display",
    "screen settings": "ms-settings:display",
    "monitor settings": "ms-settings:display",
    "night light settings": "ms-settings:nightlight",
    "blue light settings": "ms-settings:nightlight",
    "hdr settings": "ms-settings:display-advancedgraphics",
    "graphics settings": "ms-settings:display-advancedgraphics",
    "sound settings": "ms-settings:sound",
    "audio settings": "ms-settings:sound",
    "volume settings": "ms-settings:sound",
    "mic settings": "ms-settings:sound-defaultinputproperties",
    "microphone settings": "ms-settings:sound-defaultinputproperties",
    "volume mixer settings": "ms-settings:apps-volume",
    "notifications settings": "ms-settings:notifications",
    "notification settings": "ms-settings:notifications",
    "focus settings": "ms-settings:quiethours",
    "do not disturb settings": "ms-settings:quiethours",
    "power settings": "ms-settings:powersleep",
    "sleep settings": "ms-settings:powersleep",
    "battery settings": "ms-settings:batterysaver",
    "battery saver settings": "ms-settings:batterysaver-settings",
    "storage settings": "ms-settings:storagesense",
    "storage sense": "ms-settings:storagesense",
    "disk settings": "ms-settings:disksandvolumes",
    "nearby sharing settings": "ms-settings:crossdevice",
    "multitasking settings": "ms-settings:multitasking",
    "snap settings": "ms-settings:multitasking",
    "activation settings": "ms-settings:activation",
    "remote desktop settings": "ms-settings:remotedesktop",
    "clipboard settings": "ms-settings:clipboard",
    "about pc": "ms-settings:about",
    "about windows": "ms-settings:about",
    "pc specs": "ms-settings:about",
    "bluetooth settings": "ms-settings:bluetooth",
    "devices settings": "ms-settings:connecteddevices",
    "printers settings": "ms-settings:printers",
    "printer settings": "ms-settings:printers",
    "mouse settings": "ms-settings:mousetouchpad",
    "touchpad settings": "ms-settings:devices-touchpad",
    "keyboard settings": "ms-settings:typing",
    "typing settings": "ms-settings:typing",
    "pen settings": "ms-settings:pen",
    "autoplay settings": "ms-settings:autoplay",
    "usb settings": "ms-settings:usb",
    "network settings": "ms-settings:network-status",
    "internet settings": "ms-settings:network-status",
    "wifi settings": "ms-settings:network-wifi",
    "wi fi settings": "ms-settings:network-wifi",
    "ethernet settings": "ms-settings:network-ethernet",
    "vpn settings": "ms-settings:network-vpn",
    "hotspot settings": "ms-settings:network-mobilehotspot",
    "mobile hotspot settings": "ms-settings:network-mobilehotspot",
    "airplane mode settings": "ms-settings:network-airplanemode",
    "proxy settings": "ms-settings:network-proxy",
    "data usage settings": "ms-settings:datausage",
    "personalization settings": "ms-settings:personalization",
    "wallpaper settings": "ms-settings:personalization-background",
    "background settings": "ms-settings:personalization-background",
    "color settings": "ms-settings:colors",
    "colors settings": "ms-settings:colors",
    "dark mode settings": "ms-settings:colors",
    "lock screen settings": "ms-settings:lockscreen",
    "themes settings": "ms-settings:themes",
    "theme settings": "ms-settings:themes",
    "fonts settings": "ms-settings:fonts",
    "font settings": "ms-settings:fonts",
    "start menu settings": "ms-settings:personalization-start",
    "taskbar settings": "ms-settings:taskbar",
    "apps settings": "ms-settings:appsfeatures",
    "installed apps": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps",
    "default apps settings": "ms-settings:defaultapps",
    "offline maps settings": "ms-settings:maps",
    "startup apps": "ms-settings:startupapps",
    "startup settings": "ms-settings:startupapps",
    "optional features": "ms-settings:optionalfeatures",
    "video playback settings": "ms-settings:videoplayback",
    "accounts settings": "ms-settings:yourinfo",
    "account settings": "ms-settings:yourinfo",
    "email accounts settings": "ms-settings:emailandaccounts",
    "sign in options": "ms-settings:signinoptions",
    "pin settings": "ms-settings:signinoptions",
    "password settings": "ms-settings:signinoptions",
    "family settings": "ms-settings:family-group",
    "sync settings": "ms-settings:sync",
    "date and time settings": "ms-settings:dateandtime",
    "time settings": "ms-settings:dateandtime",
    "region settings": "ms-settings:regionformatting",
    "language settings": "ms-settings:regionlanguage",
    "speech settings": "ms-settings:speech",
    "gaming settings": "ms-settings:gaming-gamebar",
    "game bar settings": "ms-settings:gaming-gamebar",
    "captures settings": "ms-settings:gaming-gamedvr",
    "game mode settings": "ms-settings:gaming-gamemode",
    "accessibility settings": "ms-settings:easeofaccess",
    "text size settings": "ms-settings:easeofaccess-display",
    "mouse pointer settings": "ms-settings:easeofaccess-mousepointer",
    "magnifier settings": "ms-settings:easeofaccess-magnifier",
    "color filters settings": "ms-settings:easeofaccess-colorfilter",
    "contrast themes settings": "ms-settings:easeofaccess-highcontrast",
    "narrator settings": "ms-settings:easeofaccess-narrator",
    "captions settings": "ms-settings:easeofaccess-closedcaptioning",
    "privacy settings": "ms-settings:privacy",
    "location privacy settings": "ms-settings:privacy-location",
    "camera privacy settings": "ms-settings:privacy-webcam",
    "mic privacy settings": "ms-settings:privacy-microphone",
    "voice activation settings": "ms-settings:privacy-speech",
    "diagnostics settings": "ms-settings:privacy-feedback",
    "windows update": "ms-settings:windowsupdate",
    "update settings": "ms-settings:windowsupdate",
    "check for updates": "ms-settings:windowsupdate-action",
    "windows security": "ms-settings:windowsdefender",
    "defender settings": "ms-settings:windowsdefender",
    "backup settings": "ms-settings:backup",
    "troubleshoot settings": "ms-settings:troubleshoot",
    "recovery settings": "ms-settings:recovery",
    "developers settings": "ms-settings:developers",
    "developer mode settings": "ms-settings:developers",
    "energy recommendations": "ms-settings:energyrecommendations",
}

# ---------------------------------------------------------------------------
# 2. Built-in Windows Tools & Control Panel Applets
# ---------------------------------------------------------------------------
_TOOLS_RAW: dict[str, str] = {
    "device manager": "devmgmt.msc",
    "disk management": "diskmgmt.msc",
    "services manager": "services.msc",
    "windows services": "services.msc",
    "event viewer": "eventvwr.msc",
    "system information": "msinfo32.exe",
    "system info app": "msinfo32.exe",
    "resource monitor": "resmon.exe",
    "performance monitor": "perfmon.exe",
    "registry editor": "regedit.exe",
    "regedit": "regedit.exe",
    "computer management": "compmgmt.msc",
    "task scheduler": "taskschd.msc",
    "group policy": "gpedit.msc",
    "local security policy": "secpol.msc",
    "certificates manager": "certmgr.msc",
    "control panel": "control.exe",
    "programs and features": "appwiz.cpl",
    "uninstall programs": "appwiz.cpl",
    "network connections": "ncpa.cpl",
    "sound control panel": "mmsys.cpl",
    "power options panel": "powercfg.cpl",
    "system properties": "sysdm.cpl",
    "environment variables": "rundll32.exe sysdm.cpl,EditEnvironmentVariables",
    "firewall panel": "firewall.cpl",
    "internet options": "inetcpl.cpl",
    "mouse properties": "main.cpl",
    "date time panel": "timedate.cpl",
    "region panel": "intl.cpl",
    "credential manager": "control.exe /name Microsoft.CredentialManager",
    "disk cleanup": "cleanmgr.exe",
    "character map": "charmap.exe",
    "on screen keyboard": "osk.exe",
    "steps recorder": "psr.exe",
    "magnifier app": "magnify.exe",
    "narrator app": "narrator.exe",
    "snipping tool": "snippingtool.exe",
    "paint app": "mspaint.exe",
    "microsoft paint": "mspaint.exe",
    "wordpad": "write.exe",
    "winver": "winver.exe",
    "directx diagnostic": "dxdiag.exe",
    "dxdiag": "dxdiag.exe",
    "memory diagnostic": "mdsched.exe",
    "defragment drives": "dfrgui.exe",
    "optimize drives": "dfrgui.exe",
    "command prompt": "cmd.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "windows terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "remote desktop": "mstsc.exe",
    "mstsc": "mstsc.exe",
    "quick assist": "quickassist.exe",
    "windows store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "photos app": "ms-photos:",
    "camera app": "microsoft.windows.camera:",
    "clock app": "ms-clock:",
    "alarms app": "ms-clock:",
    "maps app": "bingmaps:",
    "mail app": "outlookmail:",
    "calendar app": "outlookcal:",
    "xbox app": "xbox:",
    "feedback hub": "feedback-hub:",
    "get help app": "ms-get-help:",
    "phone link": "ms-phone:",
    "sticky notes": "ms-stickynotes:",
    "voice recorder": "ms-callrecording:",
}

# ---------------------------------------------------------------------------
# 3. Popular Websites & Web Apps
# ---------------------------------------------------------------------------
_URLS_RAW: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "youtube shorts": "https://www.youtube.com/shorts",
    "youtube studio": "https://studio.youtube.com",
    "youtube music": "https://music.youtube.com",
    "youtube history": "https://www.youtube.com/feed/history",
    "youtube subscriptions": "https://www.youtube.com/feed/subscriptions",
    "youtube watch later": "https://www.youtube.com/playlist?list=WL",
    "youtube liked videos": "https://www.youtube.com/playlist?list=LL",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "google drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com",
    "google slides": "https://slides.google.com",
    "google forms": "https://forms.google.com",
    "google calendar": "https://calendar.google.com",
    "google meet": "https://meet.google.com",
    "google chat": "https://chat.google.com",
    "google maps": "https://maps.google.com",
    "google translate": "https://translate.google.com",
    "google photos": "https://photos.google.com",
    "google keep": "https://keep.google.com",
    "google classroom": "https://classroom.google.com",
    "google news": "https://news.google.com",
    "google scholar": "https://scholar.google.com",
    "google colab": "https://colab.research.google.com",
    "github": "https://github.com",
    "github trending": "https://github.com/trending",
    "github notifications": "https://github.com/notifications",
    "github gists": "https://gist.github.com",
    "gitlab": "https://gitlab.com",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x dot com": "https://x.com",
    "instagram": "https://www.instagram.com",
    "instagram reels": "https://www.instagram.com/reels/",
    "facebook": "https://www.facebook.com",
    "whatsapp web": "https://web.whatsapp.com",
    "telegram web": "https://web.telegram.org",
    "discord web": "https://discord.com/app",
    "linkedin": "https://www.linkedin.com",
    "pinterest": "https://www.pinterest.com",
    "netflix": "https://www.netflix.com",
    "prime video": "https://www.primevideo.com",
    "hotstar": "https://www.hotstar.com",
    "spotify web": "https://open.spotify.com",
    "soundcloud": "https://soundcloud.com",
    "twitch": "https://www.twitch.tv",
    "chatgpt": "https://chatgpt.com",
    "gemini web": "https://gemini.google.com",
    "claude web": "https://claude.ai",
    "perplexity": "https://www.perplexity.ai",
    "huggingface": "https://huggingface.co",
    "notion": "https://www.notion.so",
    "figma": "https://www.figma.com",
    "canva": "https://www.canva.com",
    "trello": "https://trello.com",
    "wikipedia": "https://www.wikipedia.org",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "speedtest": "https://www.speedtest.net",
    "fast com": "https://fast.com",
    "leetcode": "https://leetcode.com",
    "hackerrank": "https://www.hackerrank.com",
    "codepen": "https://codepen.io",
    "replit": "https://replit.com",
    "vercel": "https://vercel.com",
    "netlify": "https://app.netlify.com",
    "cloudflare": "https://dash.cloudflare.com",
    "supabase": "https://supabase.com/dashboard",
    "firebase console": "https://console.firebase.google.com",
    "pypi": "https://pypi.org",
    "npm": "https://www.npmjs.com",
    "mdn": "https://developer.mozilla.org",
    "w3schools": "https://www.w3schools.com",
    "geeksforgeeks": "https://www.geeksforgeeks.org",
    "udemy": "https://www.udemy.com",
    "coursera": "https://www.coursera.org",
    "khan academy": "https://www.khanacademy.org",
    "weather website": "https://www.timeanddate.com/weather/",
    "typing test": "https://monkeytype.com",
    "monkeytype": "https://monkeytype.com",
    "regex tester": "https://regex101.com",
    "json formatter": "https://jsonformatter.org",
    "excalidraw": "https://excalidraw.com",
    "remove bg": "https://www.remove.bg",
    "ilovepdf": "https://www.ilovepdf.com",
    "smallpdf": "https://smallpdf.com",
    # Extra AI, coding, student & cloud sites
    "stackblitz": "https://stackblitz.com",
    "codesandbox": "https://codesandbox.io",
    "kaggle": "https://www.kaggle.com",
    "huggingface spaces": "https://huggingface.co/spaces",
    "wolframalpha": "https://www.wolframalpha.com",
    "wolfram alpha": "https://www.wolframalpha.com",
    "desmos": "https://www.desmos.com/calculator",
    "geogebra": "https://www.geogebra.org",
    "overleaf": "https://www.overleaf.com",
    "internet archive": "https://archive.org",
    "devdocs": "https://devdocs.io",
    "roadmap sh": "https://roadmap.sh",
    "python docs": "https://docs.python.org/3/",
    "qt docs": "https://doc.qt.io",
    "groq console": "https://console.groq.com",
    "deepseek": "https://chat.deepseek.com",
    "mistral": "https://chat.mistral.ai",
    "openrouter": "https://openrouter.ai",
    "linear": "https://linear.app",
    "jira": "https://www.atlassian.com/software/jira",
    "slack web": "https://app.slack.com",
    "zoom web": "https://zoom.us/join",
    "gmail sent": "https://mail.google.com/mail/u/0/#sent",
    "gmail drafts": "https://mail.google.com/mail/u/0/#drafts",
    "gmail starred": "https://mail.google.com/mail/u/0/#starred",
    "gmail spam": "https://mail.google.com/mail/u/0/#spam",
    "drive trash": "https://drive.google.com/drive/trash",
    "drive shared": "https://drive.google.com/drive/shared-with-me",
    "drive recent": "https://drive.google.com/drive/recent",
    "youtube library": "https://www.youtube.com/feed/library",
    "youtube trending": "https://www.youtube.com/feed/trending",
    "virustotal": "https://www.virustotal.com",
    "caniuse": "https://caniuse.com",
    "flaticon": "https://www.flaticon.com",
    "unsplash": "https://unsplash.com",
    "pexels": "https://www.pexels.com",
    "fonts google": "https://fonts.google.com",
    "google fonts": "https://fonts.google.com",
    "coolors": "https://coolors.co",
    "mermaid live": "https://mermaid.live",
    "diagrams net": "https://app.diagrams.net",
}

# ---------------------------------------------------------------------------
# 4. Hotkeys & Productivity Shortcuts (Windows / Apps / Editing / Media / Desktop)
# ---------------------------------------------------------------------------
_HOTKEYS_RAW: dict[str, tuple[str, ...]] = {
    # Virtual Desktops & Snap
    "new virtual desktop": ("win", "ctrl", "d"),
    "create desktop": ("win", "ctrl", "d"),
    "next virtual desktop": ("win", "ctrl", "right"),
    "previous virtual desktop": ("win", "ctrl", "left"),
    "close virtual desktop": ("win", "ctrl", "f4"),
    "task view": ("win", "tab"),
    "snap layouts": ("win", "z"),
    "snap menu": ("win", "z"),
    "snap window left": ("win", "left"),
    "snap window right": ("win", "right"),
    "snap window up": ("win", "up"),
    "snap window down": ("win", "down"),
    "minimize all windows": ("win", "m"),
    "restore all windows": ("win", "shift", "m"),
    "show desktop toggle": ("win", "d"),
    "action center": ("win", "a"),
    "quick settings": ("win", "a"),
    "notification center": ("win", "n"),
    "calendar popup": ("win", "n"),
    "widgets panel": ("win", "w"),
    "open widgets": ("win", "w"),
    "clipboard popup": ("win", "v"),
    "open clipboard history": ("win", "v"),
    "emoji panel": ("win", "."),
    "open emoji picker": ("win", "."),
    "voice typing": ("win", "h"),
    "windows dictation": ("win", "h"),
    "windows search": ("win", "s"),
    "run dialog": ("win", "r"),
    "open run": ("win", "r"),
    "power user menu": ("win", "x"),
    "quick link menu": ("win", "x"),
    "project display": ("win", "p"),
    "second screen menu": ("win", "p"),
    "cast screen": ("win", "k"),
    "connect wireless display": ("win", "k"),
    "xbox game bar": ("win", "g"),
    "start screen record": ("win", "alt", "r"),
    "take game screenshot": ("win", "alt", "prtsc"),
    "windows copilot": ("win", "c"),
    "magnifier zoom in": ("win", "="),
    "magnifier zoom out": ("win", "-"),
    "magnifier exit": ("win", "esc"),
    "invert colors": ("win", "ctrl", "c"),
    "toggle high contrast": ("alt", "shift", "prtsc"),
    "cycle taskbar apps": ("win", "t"),
    "open taskbar app 1": ("win", "1"),
    "open taskbar app 2": ("win", "2"),
    "open taskbar app 3": ("win", "3"),
    "open taskbar app 4": ("win", "4"),
    "open taskbar app 5": ("win", "5"),
    "open taskbar app 6": ("win", "6"),
    "open taskbar app 7": ("win", "7"),
    "open taskbar app 8": ("win", "8"),
    "open taskbar app 9": ("win", "9"),
    "switch window prev": ("alt", "shift", "tab"),
    "close active window": ("alt", "f4"),
    "window system menu": ("alt", "space"),
    "minimize active window": ("win", "down"),
    "maximize active window": ("win", "up"),
    # Editing & Text
    "select all text": ("ctrl", "a"),
    "copy selection": ("ctrl", "c"),
    "cut selection": ("ctrl", "x"),
    "paste plain text": ("ctrl", "shift", "v"),
    "paste clipboard": ("ctrl", "v"),
    "undo last": ("ctrl", "z"),
    "redo last": ("ctrl", "y"),
    "save document": ("ctrl", "s"),
    "save as dialog": ("ctrl", "shift", "s"),
    "print document": ("ctrl", "p"),
    "open file dialog": ("ctrl", "o"),
    "new document": ("ctrl", "n"),
    "find on page": ("ctrl", "f"),
    "find and replace": ("ctrl", "h"),
    "bold text": ("ctrl", "b"),
    "italic text": ("ctrl", "i"),
    "underline text": ("ctrl", "u"),
    "select word left": ("ctrl", "shift", "left"),
    "select word right": ("ctrl", "shift", "right"),
    "delete word back": ("ctrl", "backspace"),
    "delete word forward": ("ctrl", "delete"),
    "jump word left": ("ctrl", "left"),
    "jump word right": ("ctrl", "right"),
    "jump line start": ("home",),
    "jump line end": ("end",),
    "select to line start": ("shift", "home"),
    "select to line end": ("shift", "end"),
    "jump doc start": ("ctrl", "home"),
    "jump doc end": ("ctrl", "end"),
    "select to doc start": ("ctrl", "shift", "home"),
    "select to doc end": ("ctrl", "shift", "end"),
    "insert newline": ("shift", "enter"),
    "indent line": ("tab",),
    "outdent line": ("shift", "tab"),
    "zoom bigger": ("ctrl", "="),
    "zoom smaller": ("ctrl", "-"),
    "zoom default": ("ctrl", "0"),
    # Code Editor / IDE
    "vs code palette": ("ctrl", "shift", "p"),
    "vs code quick open": ("ctrl", "p"),
    "vs code terminal": ("ctrl", "`"),
    "vs code sidebar": ("ctrl", "b"),
    "vs code search all": ("ctrl", "shift", "f"),
    "vs code replace all": ("ctrl", "shift", "h"),
    "vs code format": ("shift", "alt", "f"),
    "vs code comment": ("ctrl", "/"),
    "vs code split": ("ctrl", "\\"),
    "vs code settings": ("ctrl", ","),
    "vs code explorer": ("ctrl", "shift", "e"),
    "vs code source control": ("ctrl", "shift", "g"),
    "vs code extensions": ("ctrl", "shift", "x"),
    "vs code debug": ("ctrl", "shift", "d"),
    "vs code problems": ("ctrl", "shift", "m"),
    "vs code output": ("ctrl", "shift", "u"),
    "vs code close editor": ("ctrl", "w"),
    "vs code save all": ("ctrl", "s"),
    "vs code go to line": ("ctrl", "g"),
    "vs code rename symbol": ("f2",),
    "vs code go to definition": ("f12",),
    "vs code run": ("f5",),
    "vs code run without debug": ("ctrl", "f5"),
    "vs code move line up": ("alt", "up"),
    "vs code move line down": ("alt", "down"),
    "vs code copy line down": ("shift", "alt", "down"),
    "vs code copy line up": ("shift", "alt", "up"),
    "vs code delete line": ("ctrl", "shift", "k"),
    "vs code add cursor": ("ctrl", "d"),
    "vs code zen mode": ("ctrl", "k"),
    # Media & Playback
    "play pause media": ("playpause",),
    "pause media": ("playpause",),
    "resume media": ("playpause",),
    "stop media": ("stop",),
    "next track": ("nexttrack",),
    "next song": ("nexttrack",),
    "previous track": ("prevtrack",),
    "previous song": ("prevtrack",),
    "toggle mute": ("volumemute",),
    "mute speakers": ("volumemute",),
    "volume step up": ("volumeup",),
    "volume step down": ("volumedown",),
    # Browser Extra
    "new browser tab": ("ctrl", "t"),
    "close browser tab": ("ctrl", "w"),
    "reopen browser tab": ("ctrl", "shift", "t"),
    "reload page": ("f5",),
    "force reload page": ("ctrl", "shift", "r"),
    "focus address bar": ("alt", "d"),
    "browser back": ("alt", "left"),
    "browser forward": ("alt", "right"),
    "browser tab next": ("ctrl", "tab"),
    "browser tab prev": ("ctrl", "shift", "tab"),
    "browser print": ("ctrl", "p"),
    "browser save": ("ctrl", "s"),
    "browser history page": ("ctrl", "h"),
    "browser downloads page": ("ctrl", "j"),
    "browser bookmarks": ("ctrl", "shift", "o"),
    "browser bookmark bar": ("ctrl", "shift", "b"),
    "browser devtools": ("ctrl", "shift", "i"),
    "browser console": ("ctrl", "shift", "j"),
    "browser source": ("ctrl", "u"),
    "browser incognito": ("ctrl", "shift", "n"),
    "browser fullscreen": ("f11",),
    "browser task manager": ("shift", "esc"),
    # Explorer Extra
    "explorer new folder": ("ctrl", "shift", "n"),
    "explorer rename item": ("f2",),
    "explorer item properties": ("alt", "enter"),
    "explorer copy path": ("ctrl", "shift", "c"),
    "explorer context menu": ("shift", "f10"),
    "explorer preview pane": ("alt", "p"),
    "explorer details pane": ("alt", "shift", "p"),
    "explorer details view": ("ctrl", "shift", "6"),
    "explorer list view": ("ctrl", "shift", "5"),
    "explorer tiles view": ("ctrl", "shift", "7"),
    "explorer content view": ("ctrl", "shift", "8"),
    "explorer extra large icons": ("ctrl", "shift", "1"),
    "explorer large icons": ("ctrl", "shift", "2"),
    "explorer medium icons": ("ctrl", "shift", "3"),
    "explorer small icons": ("ctrl", "shift", "4"),
    "explorer parent folder": ("alt", "up"),
    "explorer address dropdown": ("f4",),
    "explorer cycle panes": ("f6",),
    "explorer menu bar": ("f10",),
    # Terminal
    "terminal new tab": ("ctrl", "shift", "t"),
    "terminal close tab": ("ctrl", "shift", "w"),
    "terminal copy": ("ctrl", "shift", "c"),
    "terminal paste": ("ctrl", "shift", "v"),
    "terminal find": ("ctrl", "shift", "f"),
    "terminal interrupt": ("ctrl", "c"),
    "terminal clear": ("ctrl", "l"),
    # Screenshots
    "take snip screenshot": ("win", "shift", "s"),
    "full screenshot save": ("win", "prtsc"),
    "active window screenshot": ("alt", "prtsc"),
    # Function Keys
    "press f1": ("f1",),
    "press f2": ("f2",),
    "press f3": ("f3",),
    "press f4": ("f4",),
    "press f5": ("f5",),
    "press f6": ("f6",),
    "press f7": ("f7",),
    "press f8": ("f8",),
    "press f9": ("f9",),
    "press f10": ("f10",),
    "press f11": ("f11",),
    "press f12": ("f12",),
    # Microsoft Office (Word / Excel / PowerPoint)
    "excel autosum": ("alt", "="),
    "excel insert chart": ("alt", "f1"),
    "excel filter toggle": ("ctrl", "shift", "l"),
    "excel format cells": ("ctrl", "1"),
    "excel insert date": ("ctrl", ";"),
    "excel insert time": ("ctrl", "shift", ";"),
    "excel new sheet": ("shift", "f11"),
    "excel edit cell": ("f2",),
    "excel insert table": ("ctrl", "t"),
    "excel flash fill": ("ctrl", "e"),
    "excel paste values": ("ctrl", "shift", "v"),
    "excel hide row": ("ctrl", "9"),
    "excel hide column": ("ctrl", "0"),
    "excel select row": ("shift", "space"),
    "excel select column": ("ctrl", "space"),
    "excel currency format": ("ctrl", "shift", "$"),
    "excel percent format": ("ctrl", "shift", "%"),
    "word center align": ("ctrl", "e"),
    "word left align": ("ctrl", "l"),
    "word right align": ("ctrl", "r"),
    "word justify align": ("ctrl", "j"),
    "word double space": ("ctrl", "2"),
    "word single space": ("ctrl", "1"),
    "word increase font": ("ctrl", "shift", ">"),
    "word decrease font": ("ctrl", "shift", "<"),
    "word page break": ("ctrl", "enter"),
    "word insert hyperlink": ("ctrl", "k"),
    "word spell check": ("f7",),
    "word thesaurus": ("shift", "f7"),
    "word clear formatting": ("ctrl", "space"),
    "powerpoint new slide": ("ctrl", "m"),
    "powerpoint duplicate slide": ("ctrl", "d"),
    "powerpoint start slideshow": ("f5",),
    "powerpoint current slide": ("shift", "f5"),
    "powerpoint group objects": ("ctrl", "g"),
    "powerpoint ungroup objects": ("ctrl", "shift", "g"),
    # Chat Apps (Discord / WhatsApp / Telegram / Teams)
    "discord quick switcher": ("ctrl", "k"),
    "discord mute mic": ("ctrl", "shift", "m"),
    "discord deafen": ("ctrl", "shift", "d"),
    "discord mark server read": ("shift", "esc"),
    "discord toggle inbox": ("ctrl", "i"),
    "discord answer call": ("ctrl", "enter"),
    "discord emoji picker": ("ctrl", "e"),
    "whatsapp search chat": ("ctrl", "alt", "/"),
    "whatsapp new chat": ("ctrl", "alt", "n"),
    "whatsapp archive chat": ("ctrl", "alt", "shift", "e"),
    "whatsapp pin chat": ("ctrl", "alt", "shift", "p"),
    "whatsapp mute chat": ("ctrl", "alt", "shift", "m"),
    "whatsapp mark unread": ("ctrl", "alt", "shift", "u"),
    "whatsapp settings": ("ctrl", "alt", ","),
    "whatsapp profile": ("ctrl", "alt", "p"),
    "telegram lock": ("ctrl", "l"),
    "telegram search": ("ctrl", "f"),
    "telegram settings": ("ctrl", ","),
    "telegram next chat": ("ctrl", "tab"),
    "telegram prev chat": ("ctrl", "shift", "tab"),
    # Media Players (VLC / Spotify / YouTube)
    "vlc fullscreen": ("f",),
    "vlc mute": ("m",),
    "vlc subtitles": ("v",),
    "vlc audio track": ("b",),
    "vlc faster": ("]",),
    "vlc slower": ("[",),
    "vlc normal speed": ("=",),
    "vlc snapshot": ("shift", "s"),
    "vlc playlist": ("ctrl", "l"),
    "vlc jump forward": ("shift", "right"),
    "vlc jump back": ("shift", "left"),
    "vlc loop toggle": ("l",),
    "spotify search": ("ctrl", "l"),
    "spotify shuffle": ("ctrl", "s"),
    "spotify repeat": ("ctrl", "r"),
    "spotify lyrics": ("ctrl", "shift", "l"),
    "spotify queue": ("ctrl", "q"),
    "youtube theater mode": ("t",),
    "youtube miniplayer": ("i",),
    "youtube captions": ("c",),
    "youtube fullscreen": ("f",),
    "youtube mute": ("m",),
    "youtube pause": ("k",),
    "youtube forward 10": ("l",),
    "youtube back 10": ("j",),
    "youtube speed up": ("shift", "."),
    "youtube slow down": ("shift", ","),
}

# ---------------------------------------------------------------------------
# 5. Live System Info Queries
# ---------------------------------------------------------------------------
_INFO_COMMANDS: frozenset[str] = frozenset({
    "my ip", "local ip", "ip address", "what is my ip",
    "hostname", "computer name", "pc name",
    "username", "who am i", "current user",
    "windows version", "os version", "system version",
    "cpu count", "core count", "how many cores",
    "uptime", "pc uptime", "system uptime",
    "battery percentage", "battery level", "check battery",
    "ram usage", "memory usage", "check ram",
    "disk space", "free space", "storage space",
    "running process count", "how many processes",
    # Extra live system info
    "python version", "screen resolution", "display resolution",
    "free ram", "total ram", "used ram",
    "drive b space", "drive c space", "drive e space",
    "downloads count", "desktop count",
    "today date", "what date is it", "current date",
    "current time", "day of week", "week number",
    "active window", "active app", "cpu speed",
    "battery time left",
})

# Compile unified lookup table (exact phrase -> (kind, value))
_COMMAND_TABLE: dict[str, tuple[str, object]] = {}
for _k, _v in _SETTINGS_RAW.items():
    _COMMAND_TABLE[_k] = ("settings", _v)
for _k, _v in _TOOLS_RAW.items():
    _COMMAND_TABLE[_k] = ("tool", _v)
for _k, _v in _URLS_RAW.items():
    _COMMAND_TABLE[_k] = ("url", _v)
    _COMMAND_TABLE[f"open {_k}"] = ("url", _v)
    _COMMAND_TABLE[f"launch {_k}"] = ("url", _v)
    _COMMAND_TABLE[f"go to {_k}"] = ("url", _v)
for _k, _v in _HOTKEYS_RAW.items():
    _COMMAND_TABLE[_k] = ("hotkey", _v)
for _k in _INFO_COMMANDS:
    _COMMAND_TABLE[_k] = ("info", _k)


def command_pack_stats() -> dict[str, int]:
    return {
        "total": len(_COMMAND_TABLE),
        "settings": len(_SETTINGS_RAW),
        "tools": len(_TOOLS_RAW),
        "websites": len(_URLS_RAW),
        "hotkeys": len(_HOTKEYS_RAW),
        "info": len(_INFO_COMMANDS),
    }


_ALL_KEYS: list[str] = list(_COMMAND_TABLE.keys())


def match_command_pack(text: str) -> ToolCall | None:
    """Late fallback matcher for all 1,000+ Hero commands (exact + safe typo-tolerant)."""
    raw = re.sub(r"\s+", " ", (text or "").strip().casefold().rstrip(".!? "))
    if not raw:
        return None
    if raw in {
        "how many commands", "command count", "total commands",
        "list command pack", "show command pack", "command pack stats",
    }:
        return ToolCall(name="command_pack", args={"action": "stats"})
    m_find = re.fullmatch(r"(?:find|search)\s+commands?(?:\s+for)?\s+(.+)", raw) or re.fullmatch(r"commands?\s+for\s+(.+)", raw)
    if m_find:
        return ToolCall(name="command_pack", args={"action": "search", "command": m_find[1].strip()})
    if raw in _COMMAND_TABLE:
        kind, _ = _COMMAND_TABLE[raw]
        return ToolCall(name="command_pack", args={"action": kind, "command": raw})
    # Strip polite lead-in ("open ", "launch ", "run ", "start ", "show ") for settings/tools
    core = raw
    m = re.fullmatch(r"(?:open|launch|run|start|show|go to)\s+(?:the\s+|my\s+)?(.+)", raw)
    if m:
        core = m[1].strip()
        if core in _COMMAND_TABLE:
            kind, _ = _COMMAND_TABLE[core]
            return ToolCall(name="command_pack", args={"action": kind, "command": core})
    # Safe fuzzy match for missing 'k' keys / small typos (only longer phrases, high cutoff).
    if len(core) >= 8 and len(core.split()) >= 2:
        close = difflib.get_close_matches(core, _ALL_KEYS, n=1, cutoff=0.87)
        if close:
            hit = close[0]
            kind, _ = _COMMAND_TABLE[hit]
            return ToolCall(name="command_pack", args={"action": kind, "command": hit})
    return None


def _run_info_sync(cmd: str) -> str:
    if cmd in {"my ip", "local ip", "ip address", "what is my ip"}:
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except Exception:
            ip = "unavailable"
        return f"Local IP: **{ip}**"
    if cmd in {"hostname", "computer name", "pc name"}:
        return f"PC name: **{socket.gethostname()}**"
    if cmd in {"username", "who am i", "current user"}:
        return f"User: **{os.environ.get('USERNAME', 'unknown')}**"
    if cmd in {"windows version", "os version", "system version"}:
        return f"OS: **{platform.platform()}**"
    if cmd in {"cpu count", "core count", "how many cores"}:
        return f"CPU cores: **{psutil.cpu_count(logical=False) or '?'} physical / {psutil.cpu_count(logical=True) or '?'} logical**"
    if cmd in {"uptime", "pc uptime", "system uptime"}:
        secs = int(max(0, time.time() - psutil.boot_time()))
        h, rem = divmod(secs, 3600)
        m, _ = divmod(rem, 60)
        return f"Uptime: **{h}h {m}m**"
    if cmd in {"battery percentage", "battery level", "check battery"}:
        b = psutil.sensors_battery()
        if not b:
            return "No battery detected (desktop/AC)."
        return f"Battery: **{b.percent:.0f}%** ({'charging' if b.power_plugged else 'on battery'})"
    if cmd in {"ram usage", "memory usage", "check ram"}:
        vm = psutil.virtual_memory()
        return f"RAM: **{vm.percent:.0f}%** used ({vm.used / (1024**3):.1f} / {vm.total / (1024**3):.1f} GB)"
    if cmd in {"disk space", "free space", "storage space"}:
        du = psutil.disk_usage("C:\\")
        return f"Drive C: **{du.free / (1024**3):.1f} GB free** of {du.total / (1024**3):.1f} GB ({du.percent:.0f}% used)"
    if cmd in {"running process count", "how many processes"}:
        return f"Running processes: **{len(psutil.pids())}**"
    if cmd == "python version":
        return f"Python: **{platform.python_version()}**"
    if cmd in {"screen resolution", "display resolution"}:
        w, h = pyautogui.size()
        return f"Screen resolution: **{w}×{h}**"
    if cmd == "free ram":
        return f"Free RAM: **{psutil.virtual_memory().available / (1024**3):.1f} GB**"
    if cmd == "total ram":
        return f"Total RAM: **{psutil.virtual_memory().total / (1024**3):.1f} GB**"
    if cmd == "used ram":
        return f"Used RAM: **{psutil.virtual_memory().used / (1024**3):.1f} GB**"
    if cmd in {"drive b space", "drive c space", "drive e space"}:
        drv = cmd.split()[1].upper() + ":\\"
        if not os.path.exists(drv):
            return f"Drive **{drv}** not found."
        du = psutil.disk_usage(drv)
        return f"Drive {drv} **{du.free / (1024**3):.1f} GB free** of {du.total / (1024**3):.1f} GB ({du.percent:.0f}% used)"
    if cmd == "downloads count":
        d = os.path.join(os.path.expanduser("~"), "Downloads")
        return f"Downloads items: **{len(os.listdir(d)) if os.path.exists(d) else 0}**"
    if cmd == "desktop count":
        d = os.path.join(os.path.expanduser("~"), "Desktop")
        return f"Desktop items: **{len(os.listdir(d)) if os.path.exists(d) else 0}**"
    if cmd in {"today date", "what date is it", "current date"}:
        return f"Date: **{time.strftime('%A, %d %B %Y')}**"
    if cmd == "current time":
        return f"Time: **{time.strftime('%I:%M:%S %p')}**"
    if cmd == "day of week":
        return f"Today is **{time.strftime('%A')}**"
    if cmd == "week number":
        return f"Week **#{time.strftime('%W')}** of {time.strftime('%Y')}"
    if cmd in {"active window", "active app"}:
        try:
            import win32gui
            title = win32gui.GetWindowText(win32gui.GetForegroundWindow()) or "unknown"
            return f"Active window: **{title}**"
        except Exception:
            return "Active window unavailable."
    if cmd == "cpu speed":
        freq = psutil.cpu_freq()
        return f"CPU frequency: **{freq.current:.0f} MHz** (max {freq.max:.0f} MHz)" if freq else "CPU frequency unavailable."
    if cmd == "battery time left":
        b = psutil.sensors_battery()
        if not b:
            return "No battery detected."
        if b.power_plugged:
            return f"Charging (**{b.percent:.0f}%**)."
        if b.secsleft in (-1, -2):
            return f"Calculating battery time (**{b.percent:.0f}%**)."
        h, rem = divmod(int(b.secsleft), 3600)
        m, _ = divmod(rem, 60)
        return f"Battery time left: **~{h}h {m}m** (**{b.percent:.0f}%**)"
    return "System info ready."


async def command_pack(context: ToolContext, action: str = "stats", command: str = "") -> dict:
    """Execute any command from Hero's 500+ Command Pack."""
    act = (action or "stats").strip().lower()
    if act == "search":
        q = (command or "").strip().lower()
        hits = [(k, v[0]) for k, v in _COMMAND_TABLE.items() if q in k]
        hits.sort(key=lambda item: (len(item[0]), item[0]))
        top = hits[:20]
        if not top:
            return {"matches": [], "verified": True, "final_reply": f"No commands matched **`{command}`**."}
        lines = [f"**Found {len(hits)} command(s) for `{command}`:**"]
        for k, kind in top:
            lines.append(f"- `{k}` ({kind})")
        if len(hits) > 20:
            lines.append(f"- …and **{len(hits) - 20}** more.")
        return {"matches": [k for k, _ in top], "total_matches": len(hits), "verified": True, "final_reply": "\n".join(lines)}

    if act == "stats":
        st = command_pack_stats()
        msg = (
            f"**Hero Command Pack — {st['total']} active commands**\n"
            f"- Windows Settings (`ms-settings:`): **{st['settings']}**\n"
            f"- Built-in Tools & Control Panel: **{st['tools']}**\n"
            f"- Websites & Web Apps (with aliases): **{st['websites']}** sites\n"
            f"- Hotkeys & Productivity Shortcuts: **{st['hotkeys']}**\n"
            f"- Live System Info Queries: **{st['info']}**"
        )
        return {"stats": st, "verified": True, "final_reply": msg}

    key = re.sub(r"\s+", " ", (command or "").strip().casefold())
    entry = _COMMAND_TABLE.get(key)
    if entry is None:
        return {"error": f"Unknown command pack item: '{command}'"}

    kind, val = entry
    if kind == "settings":
        await asyncio.to_thread(os.startfile, str(val))
        return {"command": key, "uri": str(val), "verified": True, "final_reply": f"Opened **{key}**."}
    if kind == "tool":
        target = str(val)
        def _launch():
            if target.endswith(":"):
                os.startfile(target)
            else:
                subprocess.Popen(target, shell=True)
        await asyncio.to_thread(_launch)
        return {"command": key, "target": target, "verified": True, "final_reply": f"Launched **{key}**."}
    if kind == "url":
        await asyncio.to_thread(webbrowser.open, str(val))
        return {"command": key, "url": str(val), "verified": True, "final_reply": f"Opened **{key}** (`{val}`)."}
    if kind == "hotkey":
        keys = tuple(val)  # type: ignore[arg-type]
        if len(keys) == 1:
            await asyncio.to_thread(pyautogui.press, keys[0])
        else:
            await asyncio.to_thread(pyautogui.hotkey, *keys)
        return {"command": key, "keys": list(keys), "verified": True, "final_reply": f"Ran **{key}** (`{'+'.join(keys)}`)."}
    if kind == "info":
        msg = await asyncio.to_thread(_run_info_sync, str(val))
        return {"command": key, "verified": True, "final_reply": msg}

    return {"error": f"Unsupported command kind: {kind}"}
