"""Hero native tool surface, wired for both Gemini and Ollama."""

from __future__ import annotations

from pathlib import Path

from core.config_manager import ConfigModel
from tools.local_search import LocalFileIndex, make_search_handler, read_local_file
from tools.mouse_actions import (
    _KEYS,
    _MAX_PRESSES,
    _MAX_SCROLL,
    click_object,
    clear_text,
    mouse_click,
    mouse_drag,
    mouse_scroll,
    type_keys,
)
from tools.multitask_tools import camera_action, save_screen_image, whatsapp_action
from tools.screen_reader import read_screen_text
from tools.system_actions import (
    execute_safe_command,
    get_pc_diagnostics,
    launch_application,
    manage_window_state,
    control_system,
    control_window,
    send_shortcut,
    open_item,
    play_music,
    web_search,
    SYSTEM_ACTIONS,
    WINDOW_ACTIONS,
    SHORTCUTS,
)
from tools.tool_registry import ToolRegistry, ToolSpec
from tools.text_input import type_text
from tools.vision_tools import capture_screen
from tools.media_screen_tools import (
    media_toolkit,
    pick_color,
    qr_tool,
    record_screen,
    translate_screen_or_text,
)
from tools.connectivity_audio import audio_devices, bluetooth_devices, wifi_devices
from tools.advanced_controls import launch_workspace, manage_files, schedule_action, send_hotkey
from tools.jarvis_pc import inspect_pc, pc_control
from tools.skydive import skydive_overlay, skydive_pilot
from tools.shorts_mode import shorts_mode
from tools.handsfree_mode import handsfree_mode
from tools.power_suite import app_shortcuts, autopilot_routine, find_and_act, quick_media_pdf
from tools.command_pack_500 import command_pack
from tools.opensky_features import check_my_computer, opensky_label, repeat_scroll, workflow_runner
from tools.multiclick_loop import multiclick_loop
from tools.paint_draw import draw_on_paint
from tools.paint_mode import paint_mode
from tools.macro_recorder import macro_recorder
from tools.open_in_tools import open_in_context
from tools.notch_features import coding_sessions
from tools.productivity_tools import (
    arduino_tool,
    calculator_convert,
    clipboard_action,
    create_document,
    get_weather,
    hero_ui,
    hero_settings,
    macro_action,
    manage_process,
    memory_fact,
    network_diagnostics,
    optimize_system,
    organize_folder,
    project_summary,
    quick_notes,
    timer_reminder,
    voice_control,
    web_fetch,
    web_research,
)


def create_registry(cfg: ConfigModel, data_dir: Path) -> tuple[ToolRegistry, LocalFileIndex]:
    registry = ToolRegistry()
    index = LocalFileIndex(cfg.tools, data_dir)

    registry.register(
        ToolSpec(
            name="launch_application",
            description=(
                "Launch a Windows application, Store/UWP app, Control Panel applet, or admin console by name. "
                "Resolves PATH executables, App Paths registry entries, Start Menu shortcuts, Start Apps (shell:AppsFolder), "
                "and Windows software controls (e.g. 'chrome', 'device manager', 'services', 'regedit', 'store')."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "Application name or executable, e.g. 'chrome'.",
                    }
                },
                "required": ["app_name"],
            },
            handler=launch_application,
        )
    )
    registry.register(
        ToolSpec(
            name="get_pc_diagnostics",
            description=(
                "Report live PC health: CPU usage, RAM used/available, battery, "
                "disk space, established network connections, and top RAM processes."
            ),
            parameters={"type": "object", "properties": {}},
            handler=get_pc_diagnostics,
        )
    )
    registry.register(
        ToolSpec(
            name="search_local_files",
            description=(
                "Search an indexed copy of the user's Documents, Downloads, and "
                "Desktop folders by file name. All query tokens must match. "
                "Optionally filter by extension."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "File name tokens, e.g. 'budget report'.",
                    },
                    "extension": {
                        "type": "string",
                        "description": "Optional extension filter, e.g. 'pdf' or '.xlsx'.",
                    },
                },
                "required": ["query"],
            },
            handler=make_search_handler(index),
        )
    )
    registry.register(
        ToolSpec(
            name="manage_window_state",
            description=(
                "Control the desktop: 'minimize_all' shows the desktop (Win+D), "
                "'toggle_mute' toggles system audio mute, 'lock' locks the workstation."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["minimize_all", "toggle_mute", "lock"],
                        "description": "The window/system action to perform.",
                    }
                },
                "required": ["action"],
            },
            handler=manage_window_state,
        )
    )
    registry.register(
        ToolSpec(
            name="execute_safe_command",
            description=(
                "Run a shell command on the user's PC with a timeout and return "
                "stdout/stderr/exit code. Destructive commands (rm, del, format, ...) "
                "require explicit user confirmation via a dialog. Use for system "
                "queries and automation the other tools do not cover."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The shell command line to execute.",
                    }
                },
                "required": ["command"],
            },
            handler=execute_safe_command,
        )
    )
    registry.register(
        ToolSpec(
            name="capture_screen",
            description=(
                "Capture a screenshot and receive it as an image for analysis. "
                "'full_screen' grabs all monitors (or a specific monitor index), "
                "'active_window' grabs the focused window."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": ["full_screen", "active_window"],
                        "description": "What to capture. Defaults to full_screen.",
                    },
                    "monitor": {
                        "type": "integer",
                        "description": "Monitor index; 0 = entire virtual desktop.",
                    },
                    "copy_to_clipboard": {
                        "type": "boolean",
                        "description": "Copy the captured screenshot image to the clipboard.",
                    },
                },
            },
            handler=capture_screen,
        )
    )
    registry.register(ToolSpec(
        name="control_system",
        description=(
            "Control Bluetooth/Wi-Fi with explicit on/off or read live status; never use a toggle for an on/off request. "
            "Read/set volume, mute/unmute, brightness, media keys, lock or confirmed power actions. "
            "State changes are re-read from Windows. final_reply is authoritative; do not claim more. "
            "Wi-Fi off may disconnect chat. Night Light is not directly supported: open its Settings page instead."
        ),
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": SYSTEM_ACTIONS},
            "value": {"type": "integer", "minimum": 0, "maximum": 100,
                      "description": "Percentage for set_volume/set_brightness or step for up/down (default 10)."},
            "delay_seconds": {"type": "integer", "minimum": 0, "maximum": 3600,
                              "description": "Delay in seconds before shutdown/restart (default 15)."},
        }, "required": ["action"]}, handler=control_system,
    ))
    registry.register(ToolSpec(
        name="control_window",
        description=(
            "Control the user's working window, never the assistant HUD. Omit target for the app used before summoning Hero, "
            "or supply a specific window title/application. Minimize/maximize/restore/focus are verified. "
            "Tab and snap commands send shortcuts to the verified target; their app result is not guaranteed. "
            "go_to_tab uses value 1-9, with 9 selecting the last tab."
        ),
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": WINDOW_ACTIONS},
            "target": {"type": "string", "description": "Optional application/title; blank = captured working window."},
            "value": {"type": "integer", "minimum": 1, "maximum": 9, "description": "Tab number for go_to_tab."},
        }, "required": ["action"]}, handler=control_window,
    ))
    registry.register(ToolSpec(
        name="send_shortcut",
        description="Send a bounded editing/navigation shortcut to the captured working window or a named app. Focus is checked first; app effects are not verified.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": list(SHORTCUTS)},
            "target": {"type": "string", "description": "Optional window title or application."},
        }, "required": ["action"]}, handler=send_shortcut,
    ))
    registry.register(ToolSpec(
        name="open_item",
        description="Open any Windows Settings page (by name or ms-settings: URI), Windows Control Panel / admin utility (e.g. device manager, disk management, services, registry editor, firewall, power options, environment variables, installed apps, startup apps), existing file/folder, or HTTP(S) URL, optionally inside a specific browser like 'comet'. Night Light only opens Settings; it does not change the switch. Not for running scripts.",
        parameters={"type": "object", "properties": {
            "target": {"type": "string", "description": "Settings page name or ms-settings: URI (e.g. 'bluetooth settings', 'developer settings', 'storage settings', 'device manager', 'control panel', 'ms-settings:privacy'), control name, path, URL, site name, or known folder."},
            "browser": {"type": "string", "description": "Optional browser app name to open the URL in, e.g. 'comet'."},
        }, "required": ["target"]}, handler=open_item,
    ))
    registry.register(ToolSpec(
        name="web_search",
        description="Open a Google/Bing/YouTube search in the default browser. Does not read results.",
        parameters={"type": "object", "properties": {
            "query": {"type": "string"},
            "engine": {"type": "string", "enum": ["google", "bing", "youtube"]},
        }, "required": ["query"]}, handler=web_search,
    ))
    registry.register(ToolSpec(
        name="camera_action",
        description="Control Windows Camera: open the camera app, trigger the shutter (only while the real Camera window is focused), or open the latest captured photo. A photo is verified only when a new Camera Roll file appears; otherwise the shutter is reported as sent, not verified.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["open", "take_photo", "open_latest", "capture_and_view"],
                    "description": "Camera action to execute: 'open', 'take_photo', 'open_latest', or 'capture_and_view'.",
                }
            },
            "required": ["action"],
        },
        handler=camera_action,
    ))
    registry.register(ToolSpec(
        name="whatsapp_action",
        description="Open WhatsApp (desktop or web) and send messages to the topmost recent conversation (asks confirmation only when strict safety guards are enabled); the result is reported as sent, never as verified delivery.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["open", "send_recent"],
                    "description": "WhatsApp action to execute: 'open' or 'send_recent'.",
                },
                "message": {
                    "type": "string",
                    "description": "Message text to send to the recent chat (e.g. 'hi').",
                },
            },
            "required": ["action"],
        },
        handler=whatsapp_action,
    ))
    registry.register(ToolSpec(
        name="read_screen_text",
        description=(
            "Screen reader: lets the user snip a screen region, extracts the text in it "
            "(local Tesseract OCR, or Gemini vision when Tesseract is absent), shows the "
            "text and reads it aloud. Use for 'read screen', 'read this text' or 'spell it'."
        ),
        parameters={"type": "object", "properties": {}},
        handler=read_screen_text,
    ))
    registry.register(ToolSpec(
        name="play_music",
        description="Find a song in the user's music collection (Music folder) and open it in the default player; playback itself is not verified. Opens a random track when no song is named.",
        parameters={
            "type": "object",
            "properties": {
                "song_name": {
                    "type": "string",
                    "description": "Song name or keyword (e.g. 'Adchithooku', 'Agent Vikram', or empty for random music).",
                },
            },
        },
        handler=play_music,
    ))
    registry.register(ToolSpec(
        name="mouse_click",
        description=(
            "Click, double click, right click, middle click, or hover/move cursor at screen coordinates (x, y), "
            "or at the current cursor position when omitted, optionally holding ctrl/shift/alt modifier. "
            "Coordinates are physical pixels of the whole virtual desktop."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["click", "double_click", "right_click", "middle_click", "hover"],
                    "description": "Click or cursor action: 'click', 'double_click', 'right_click', 'middle_click', or 'hover'.",
                },
                "x": {"type": "integer", "description": "Horizontal pixel coordinate."},
                "y": {"type": "integer", "description": "Vertical pixel coordinate."},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Mouse button."},
                "modifier": {"type": "string", "description": "Optional modifier key(s): 'ctrl', 'shift', or 'alt'."},
            },
        },
        handler=mouse_click,
    ))
    registry.register(ToolSpec(
        name="mouse_drag",
        description=(
            "Drag objects or draw on screen: drag between coordinates (start_x, start_y) -> (end_x, end_y), "
            "drag a named UI/screen object `source` onto `target`, drag in a `direction` by `distance`, "
            "or draw a `shape` ('circle', 'square', 'rectangle', 'triangle', 'star', 'heart', 'diamond', 'arrow', 'line', 'spiral', 'zigzag', 'smiley')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "end_x": {"type": "integer", "description": "Target X coordinate to drag to."},
                "end_y": {"type": "integer", "description": "Target Y coordinate to drag to."},
                "start_x": {"type": "integer", "description": "Optional start/center X coordinate."},
                "start_y": {"type": "integer", "description": "Optional start/center Y coordinate."},
                "duration": {"type": "number", "description": "Drag duration in seconds."},
                "source": {"type": "string", "description": "Optional UI/screen item name to drag from."},
                "target": {"type": "string", "description": "Optional UI/screen item name to drop onto."},
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"], "description": "Optional relative drag direction."},
                "distance": {"type": "integer", "description": "Pixels for directional drag (default 220)."},
                "shape": {"type": "string", "description": "Optional shape to draw: circle, oval, square, rectangle, triangle, star, heart, diamond, arrow, line, spiral, zigzag, smiley."},
                "size": {"type": "integer", "description": "Shape size in pixels (default 140)."},
            },
        },
        handler=mouse_drag,
    ))
    registry.register(ToolSpec(
        name="mouse_scroll",
        description=(
            "Scroll the focused external window up/down/left/right. Navigation only, so no "
            "confirmation dialog; terminal hosts and Hero's own HUD are still refused. "
            "The resulting view is not verified."
        ),
        parameters={
            "type": "object",
            "properties": {
                "amount": {"type": "integer", "minimum": 1, "maximum": _MAX_SCROLL,
                           "description": "Number of scroll clicks (default 5)."},
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"],
                              "description": "Direction to scroll."},
            },
        },
        handler=mouse_scroll,
    ))
    registry.register(ToolSpec(
        name="type_keys",
        description=(
            "Press one named key (enter, tab, esc, arrows, F-keys) in the focused external window. "
            "No confirmation prompt is shown; returns to the captured window if Hero's HUD is focused, "
            "and terminal hosts are still refused. "
            "For literal text use type_text instead. The app's resulting state is not verified."
        ),
        parameters={
            "type": "object",
            "properties": {
                "key": {"type": "string", "enum": sorted(_KEYS),
                        "description": "Named key to press, e.g. 'enter', 'tab', 'esc'."},
                "presses": {"type": "integer", "minimum": 1, "maximum": _MAX_PRESSES,
                            "description": "Number of times to press the key (default 1)."},
            },
            "required": ["key"],
        },
        handler=type_keys,
    ))
    registry.register(ToolSpec(
        name="clear_text",
        description=(
            "Select all and delete the text in the focused window. Use for 'clear the text', "
            "'delete the text' or 'erase the text'. No confirmation prompt is shown; returns to the captured "
            "window if Hero's HUD is focused, and terminal hosts are still refused."
        ),
        parameters={"type": "object", "properties": {}},
        handler=clear_text,
    ))
    registry.register(ToolSpec(
        name="type_text",
        description=(
            "Type literal Unicode text into the captured working window or a named app, without "
            "touching the clipboard. Always asks the user first, refuses terminal hosts, sends no "
            "Enter/Tab, and stops if focus changes. Reports characters actually accepted; the "
            "app's effect is never verified. Use this for any text, not type_keys."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Literal text to type (max 4000 characters, no newlines)."},
                "target": {"type": "string", "description": "Optional window title/application; blank = captured working window."},
            },
            "required": ["text"],
        },
        handler=type_text,
    ))
    registry.register(ToolSpec(
        name="click_object",
        description=(
            "Locate an object, button, context-menu option, icon or text via Windows UIA or Gemini Vision, then click or hover it "
            "with optional modifier ('ctrl', 'shift', 'alt')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "object_name": {"type": "string", "description": "Name or description of the UI/context-menu item (e.g. 'Save image as', 'Submit button', 'first video')."},
                "click_type": {"type": "string", "enum": ["click", "double_click", "right_click", "middle_click", "hover"], "description": "Click or hover type to execute."},
                "modifier": {"type": "string", "description": "Optional modifier key(s): 'ctrl', 'shift', or 'alt'."},
            },
            "required": ["object_name"],
        },
        handler=click_object,
    ))
    registry.register(ToolSpec(
        name="web_fetch",
        description=(
            "Fetch and read clean text from a public http:// or https:// web page, documentation page, "
            "or article so you can summarize or answer questions about its content."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public http:// or https:// URL to fetch."},
                "max_chars": {"type": "integer", "minimum": 500, "maximum": 16000, "description": "Maximum characters to return (default 8000)."},
            },
            "required": ["url"],
        },
        handler=web_fetch,
    ))
    registry.register(ToolSpec(
        name="clipboard_action",
        description="Read/write the Windows clipboard, or view/restore/clear Hero's clipboard history ring.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["read", "write", "history", "restore", "clear_history"],
                    "description": "'read', 'write', 'history', 'restore', or 'clear_history'.",
                },
                "text": {
                    "type": "string",
                    "description": "Text to copy when action is 'write', or 1-based history index when action is 'restore'.",
                },
            },
            "required": ["action"],
        },
        handler=clipboard_action,
    ))
    registry.register(ToolSpec(
        name="memory_fact",
        description="Save, forget, or list persistent user facts (name, preferences, paths) in local SQLite memory.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["remember", "forget", "list"], "description": "'remember', 'forget', or 'list'."},
                "key": {"type": "string", "description": "Fact key, e.g. 'preferred_editor' or 'name'."},
                "value": {"type": "string", "description": "Fact value when action is 'remember'."},
            },
            "required": ["action"],
        },
        handler=memory_fact,
    ))
    registry.register(ToolSpec(
        name="create_document",
        description="Create and save a clean Markdown, text, CSV, HTML, or PDF report under Documents\\Hero Reports.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Document title and base filename."},
                "content": {"type": "string", "description": "Full document body text."},
                "format": {"type": "string", "enum": ["md", "txt", "csv", "html", "pdf"], "description": "Output format (default 'md')."},
                "folder": {"type": "string", "description": "Optional subfolder inside user home."},
            },
            "required": ["title", "content"],
        },
        handler=create_document,
    ))
    registry.register(ToolSpec(
        name="timer_reminder",
        description="Set, list, or cancel a background countdown timer or reminder.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["set", "list", "cancel"], "description": "'set', 'list', or 'cancel'."},
                "seconds": {"type": "integer", "minimum": 0, "maximum": 86400, "description": "Duration in seconds."},
                "minutes": {"type": "number", "minimum": 0, "maximum": 1440, "description": "Duration in minutes."},
                "label": {"type": "string", "description": "Reminder label."},
                "timer_id": {"type": "string", "description": "Optional timer id to cancel."},
            },
            "required": ["action"],
        },
        handler=timer_reminder,
    ))
    registry.register(ToolSpec(
        name="optimize_system",
        description="Inspect RAM usage, top memory hogs, and %TEMP% size ('status'), or safely trim idle background process working sets ('clean_ram').",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "clean_ram"], "description": "'status' or 'clean_ram'."},
            },
            "required": ["action"],
        },
        handler=optimize_system,
    ))
    registry.register(ToolSpec(
        name="web_research",
        description="Search the live web and return top titles, URLs, and snippets directly in chat without opening a browser tab.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 8, "description": "Number of results (default 5)."},
            },
            "required": ["query"],
        },
        handler=web_research,
    ))
    registry.register(ToolSpec(
        name="get_weather",
        description="Get live weather conditions and a 3-day forecast for a city (or the user's saved location fact).",
        parameters={
            "type": "object",
            "properties": {
                "location": {"type": "string", "description": "City or place name, e.g. 'Chennai'."},
            },
        },
        handler=get_weather,
    ))
    registry.register(ToolSpec(
        name="network_diagnostics",
        description="Check internet connectivity, DNS and TCP latency (ms), active local IPv4 interfaces, and session bandwidth.",
        parameters={"type": "object", "properties": {}},
        handler=network_diagnostics,
    ))
    registry.register(ToolSpec(
        name="organize_folder",
        description="Categorize loose files in 'downloads' or 'desktop' into subfolders: 'preview' first, 'organize' (requires confirmation), or 'undo' the last run.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["preview", "organize", "undo"], "description": "'preview', 'organize', or 'undo'."},
                "target": {"type": "string", "enum": ["downloads", "desktop"], "description": "Target folder (default 'downloads')."},
            },
            "required": ["action"],
        },
        handler=organize_folder,
    ))
    registry.register(ToolSpec(
        name="voice_control",
        description="Control Hero's spoken voice replies: 'enable', 'disable', 'stop' speaking, 'faster', 'slower', 'normal' speed, 'repeat' last reply, or 'status'.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["enable", "disable", "stop", "faster", "slower", "normal", "repeat", "status"]},
            },
            "required": ["action"],
        },
        handler=voice_control,
    ))
    registry.register(ToolSpec(
        name="read_local_file",
        description="Read numbered lines from a local text/code/log/csv/json/docx/pdf file safely without executing anything.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path to read."},
                "start_line": {"type": "integer", "minimum": 1, "description": "1-based starting line number."},
                "max_lines": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Maximum lines to read (default 120)."},
            },
            "required": ["path"],
        },
        handler=read_local_file,
    ))
    registry.register(ToolSpec(
        name="quick_notes",
        description="Save, list, complete ('done'), delete, or clear completed quick notes and to-do tasks in local SQLite memory.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "done", "delete", "clear_done"]},
                "text": {"type": "string", "description": "Note or to-do task text when action is 'add'."},
                "kind": {"type": "string", "enum": ["note", "todo"], "description": "'note' or 'todo'."},
                "item": {"type": "string", "description": "Note ID (e.g. '2') or matching text keyword for 'done'/'delete'."},
            },
            "required": ["action"],
        },
        handler=quick_notes,
    ))
    registry.register(ToolSpec(
        name="manage_process",
        description="List top RAM processes ('list'), search running processes ('find'), terminate a process ('kill'), or restart a running app/explorer ('restart').",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "find", "kill", "restart"]},
                "target": {"type": "string", "description": "Process or app name filter for 'find'/'kill'/'restart'."},
            },
            "required": ["action"],
        },
        handler=manage_process,
    ))
    registry.register(ToolSpec(
        name="hero_ui",
        description="Control Hero's own built-in panels or lifecycle: 'history', 'settings', 'explain_screen', 'export_chat', 'chat', or 'quit'.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["history", "settings", "explain_screen", "export_chat", "chat", "quit"]},
            },
            "required": ["action"],
        },
        handler=hero_ui,
    ))
    registry.register(ToolSpec(
        name="hero_settings",
        description="Read or update Hero's own settings using a dotted path like 'voice.tts_enabled', 'ui.text_scale', or 'features.live_talk'.",
        parameters={
            "type": "object",
            "properties": {
                "setting": {"type": "string", "description": "Dotted setting path, e.g. 'voice.tts_enabled'."},
                "value": {"type": "string", "description": "New value (omit to read current value)."},
            },
            "required": ["setting"],
        },
        handler=hero_settings,
    ))
    registry.register(ToolSpec(
        name="macro_action",
        description="Save, list, or delete custom user command macros (short trigger phrases expanding to commands).",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "delete"], "description": "'add', 'list', or 'delete'."},
                "trigger": {"type": "string", "description": "Short macro trigger phrase, e.g. 'morning setup'."},
                "command": {"type": "string", "description": "Command or prompt executed when triggered (required for 'add')."},
            },
            "required": ["action"],
        },
        handler=macro_action,
    ))
    registry.register(ToolSpec(
        name="arduino_tool",
        description="List Windows Arduino/USB COM serial ports ('ports'), read brief serial monitor output ('read'), or check 'arduino-cli' ('cli').",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["ports", "read", "cli"], "description": "'ports', 'read', or 'cli'."},
                "port": {"type": "string", "description": "Windows COM port name such as 'COM3' for action='read'."},
                "baud": {"type": "integer", "minimum": 300, "maximum": 2000000, "description": "Serial baud rate (default 9600)."},
            },
            "required": ["action"],
        },
        handler=arduino_tool,
    ))
    registry.register(ToolSpec(
        name="calculator_convert",
        description="Evaluate math expressions (including percentages and sqrt/trig) or convert units offline (length, weight, temp, time, data, speed).",
        parameters={
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "Expression or conversion like '25% of 480', '(41-35)/5', or '15 km to miles'."},
            },
            "required": ["expression"],
        },
        handler=calculator_convert,
    ))
    registry.register(ToolSpec(
        name="project_summary",
        description="Safely inspect a local project folder's file count, file types, key manifests, and README excerpt.",
        parameters={
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Folder path to summarize."},
            },
            "required": ["folder"],
        },
        handler=project_summary,
    ))
    registry.register(ToolSpec(
        name="record_screen",
        description="Start, stop, check status of, or capture a timed screen recording as .mp4 or .gif saved to Screen Recordings.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "record", "status"]},
                "duration_seconds": {"type": "number", "minimum": 0, "maximum": 300},
                "fps": {"type": "integer", "minimum": 2, "maximum": 30},
                "format": {"type": "string", "enum": ["mp4", "gif"]},
            },
            "required": ["action"],
        },
        handler=record_screen,
    ))
    registry.register(ToolSpec(
        name="pick_color",
        description="Sample the screen pixel color at (x, y) or cursor position, returning #HEX and RGB and copying #HEX to clipboard.",
        parameters={
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "copy": {"type": "boolean"},
            },
        },
        handler=pick_color,
    ))
    registry.register(ToolSpec(
        name="media_toolkit",
        description="Offline image conversion ('convert_image': png/jpg/webp/bmp/ico/gif/pdf), image compression ('compress_image'), multi-image PDF export ('images_to_pdf'), and audio extraction ('extract_audio').",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["convert_image", "compress_image", "images_to_pdf", "extract_audio"]},
                "source": {"type": "string", "description": "Source file path, comma-separated paths, or folder."},
                "target": {"type": "string", "description": "Optional output file or folder path."},
                "output_format": {"type": "string", "description": "Output format (png, jpg, webp, pdf, mp3, wav, etc.)."},
                "quality": {"type": "integer", "minimum": 10, "maximum": 100},
                "max_width": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
        handler=media_toolkit,
    ))
    registry.register(ToolSpec(
        name="qr_tool",
        description="Generate QR code PNG images completely offline ('generate'), or scan/decode QR codes from screen or image file ('scan').",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["generate", "scan"]},
                "data": {"type": "string", "description": "Text or URL to encode for 'generate'."},
                "output_path": {"type": "string"},
                "image_path": {"type": "string"},
            },
            "required": ["action"],
        },
        handler=qr_tool,
    ))
    registry.register(ToolSpec(
        name="translate_screen_or_text",
        description="Translate text, clipboard contents ('clipboard'), or visible on-screen text (capture=true) into target_language.",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "target_language": {"type": "string"},
                "capture": {"type": "boolean"},
            },
        },
        handler=translate_screen_or_text,
    ))
    registry.register(ToolSpec(
        name="manage_files",
        description="Perform file operations: move, copy, rename, mkdir, open_latest, zip, unzip, largest_files, clean_temp, empty_recycle_bin.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["move", "copy", "rename", "mkdir", "open_latest", "zip", "unzip", "largest_files", "clean_temp", "empty_recycle_bin"]},
                "source": {"type": "string"},
                "destination": {"type": "string"},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            "required": ["action"],
        },
        handler=manage_files,
    ))
    registry.register(ToolSpec(
        name="save_screen_image",
        description="Visually locate an image described by the user anywhere on screen, download/save it into Downloads (using browser Save Image As or cropped screen capture fallback), and optionally open it right away.",
        parameters={
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": "Visual description and/or screen location of the image (e.g. 'red sunset photo on the right side')."},
                "open_after": {"type": "boolean", "description": "Open the saved image immediately after downloading (default true)."},
                "destination": {"type": "string", "description": "Optional target folder path (defaults to Downloads)."},
            },
            "required": ["description"],
        },
        handler=save_screen_image,
    ))
    registry.register(ToolSpec(
        name="send_hotkey",
        description="Send an arbitrary multi-key keyboard shortcut combination like 'ctrl+shift+t', 'win+v', 'alt+tab', or 'win+shift+s'.",
        parameters={
            "type": "object",
            "properties": {
                "keys": {"type": "string", "description": "Key combination joined by '+', e.g. 'ctrl+shift+t'."},
                "target": {"type": "string", "description": "Optional window title or app name."},
            },
            "required": ["keys"],
        },
        handler=send_hotkey,
    ))
    registry.register(ToolSpec(
        name="launch_workspace",
        description="Launch a curated workspace mode ('coding', 'study', 'gaming', 'music', 'morning', or 'list').",
        parameters={
            "type": "object",
            "properties": {
                "workspace": {"type": "string"},
            },
            "required": ["workspace"],
        },
        handler=launch_workspace,
    ))
    registry.register(ToolSpec(
        name="bluetooth_devices",
        description="List/scan available & paired Bluetooth devices, or connect/disconnect a paired Bluetooth device by name.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "scan", "connect", "disconnect"]},
                "device_name": {"type": "string", "description": "Bluetooth device name or partial name."},
            },
            "required": ["action"],
        },
        handler=bluetooth_devices,
    ))
    registry.register(ToolSpec(
        name="wifi_devices",
        description="List/scan available nearby & saved Wi-Fi networks, connect to a Wi-Fi SSID (with optional password), or disconnect.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "scan", "connect", "disconnect"]},
                "network_name": {"type": "string", "description": "Wi-Fi SSID name to connect to."},
                "password": {"type": "string", "description": "Optional WPA2 password for a new network."},
            },
            "required": ["action"],
        },
        handler=wifi_devices,
    ))
    registry.register(ToolSpec(
        name="audio_devices",
        description="List active speakers & microphones, or switch Windows default speaker ('switch_output'), microphone ('switch_input'), or both ('switch_both') to a Bluetooth or built-in device.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "switch_output", "switch_input", "switch_both"]},
                "device_name": {"type": "string", "description": "Target audio device or keyword (e.g. 'bluetooth', 'bt', 'speaker', 'headphones', or model name)."},
            },
            "required": ["action"],
        },
        handler=audio_devices,
    ))
    registry.register(ToolSpec(
        name="schedule_action",
        description="Schedule any command to run automatically after an exact delay in seconds (e.g. 'switch tab' after 10s).",
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Natural command to run once the delay finishes."},
                "delay_seconds": {"type": "number", "minimum": 0, "maximum": 3600},
            },
            "required": ["command", "delay_seconds"],
        },
        handler=schedule_action,
    ))
    registry.register(ToolSpec(
        name="inspect_pc",
        description=(
            "Deeply inspect this PC like J.A.R.V.I.S./F.R.I.D.A.Y.: full hardware specs, CPU/GPU/BIOS, "
            "all drives (B:, C:, E:, F:), installed software search, listening network ports, Windows services, "
            "startup programs, USB devices, monitors, battery wear/health report, and saved Wi-Fi passwords."
        ),
        parameters={
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": [
                        "overview", "hardware", "storage", "gpu", "network",
                        "software", "services", "startup", "usb", "monitors",
                        "ports", "battery_health", "wifi_passwords",
                    ],
                    "description": "What part of the PC to inspect (default 'overview').",
                },
                "query": {
                    "type": "string",
                    "description": "Optional filter keyword (e.g. app name, service name, or SSID).",
                },
            },
        },
        handler=inspect_pc,
    ))
    registry.register(ToolSpec(
        name="pc_control",
        description=(
            "Control Windows-wide settings & operations: dark_mode/light_mode/toggle_theme, "
            "screen_off, display_mode ('internal'/'external'/'extend'/'duplicate'), power_plan, "
            "battery_saver ('on'/'off'), screen_timeout/sleep_timeout (minutes), "
            "mic_mute/mic_unmute/mic_toggle/mic_status/mic_volume, set_wallpaper, "
            "hidden_files/file_extensions/desktop_icons/taskbar_autohide/notifications/win_clipboard_history, "
            "mouse_speed, startup_enable/startup_disable, eject_drive, relaunch_as_admin, "
            "flush_dns, kill_port, service_start/service_stop/service_restart, get_env/set_env, "
            "and winget_search/winget_install/winget_upgrade/winget_uninstall."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "dark_mode", "light_mode", "toggle_theme", "screen_off", "display_mode",
                        "power_plan", "flush_dns", "kill_port", "service_start", "service_stop",
                        "service_restart", "get_env", "set_env",
                        "winget_search", "winget_install", "winget_upgrade", "winget_uninstall",
                        "mic_mute", "mic_unmute", "mic_toggle", "mic_status", "mic_volume",
                        "set_wallpaper", "hidden_files", "file_extensions", "desktop_icons",
                        "taskbar_autohide", "notifications", "win_clipboard_history",
                        "battery_saver", "screen_timeout", "sleep_timeout", "mouse_speed",
                        "startup_enable", "startup_disable", "eject_drive", "relaunch_as_admin",
                    ],
                    "description": "PC-wide control operation to perform.",
                },
                "target": {
                    "type": "string",
                    "description": "Target port, service, power plan, display mode, env var, winget app, file path, drive letter, minutes, or on/off value.",
                },
                "value": {
                    "type": "string",
                    "description": "Optional value (for set_env or on/off state).",
                },
            },
            "required": ["action"],
        },
        handler=pc_control,
    ))
    registry.register(ToolSpec(
        name="skydive_pilot",
        description=(
            "Skydive / Freefall-style multi-step desktop autopilot. Supports 4 modes: "
            "'drive' (clicks/types normally with animated Hero cursor), 'background' (operates a target window "
            "via Windows messages WITHOUT moving your physical mouse), 'dry_run' (previews & highlights planned steps "
            "without touching mouse/keys), and 'guide' (points out each step visually without clicking)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "What to accomplish on screen."},
                "mode": {"type": "string", "enum": ["drive", "background", "dry_run", "guide"], "description": "Execution mode (default 'drive')."},
                "target": {"type": "string", "description": "Optional target window title/app (especially for background mode)."},
                "max_steps": {"type": "integer", "minimum": 1, "maximum": 15, "description": "Maximum action steps (default 8)."},
            },
            "required": ["goal"],
        },
        handler=skydive_pilot,
    ))
    registry.register(ToolSpec(
        name="skydive_overlay",
        description=(
            "Show a glowing click-through visual highlight box and label directly over an on-screen button or "
            "region ('highlight'), or clear/stop active Skydive overlays ('clear'/'stop')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["highlight", "clear", "stop"]},
                "target": {"type": "string", "description": "Button, menu, icon, or screen area to highlight."},
                "label": {"type": "string", "description": "Optional short floating badge label."},
                "duration_sec": {"type": "number", "minimum": 1, "maximum": 20},
            },
            "required": ["action"],
        },
        handler=skydive_overlay,
    ))
    registry.register(ToolSpec(
        name="coding_sessions",
        description=(
            "Monitor active AI coding agents & IDEs running on Windows "
            "(Antigravity IDE, VS Code, Cursor, Claude Code, Codex, OpenCode, Copilot CLI) "
            "and focus/switch to any session window."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "focus"]},
                "target": {"type": "string", "description": "Optional app or window keyword when focusing."},
            },
            "required": ["action"],
        },
        handler=coding_sessions,
    ))
    registry.register(ToolSpec(
        name="shorts_mode",
        description=(
            "Start, stop, or inspect Shorts / Reels auto-scroll mode. Uses pixel progress-bar "
            "velocity + Gemini Vision ad skipping, auto-deletes screenshots older than 7 days, "
            "and stops on 'exit the mode'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "status"]},
            },
            "required": ["action"],
        },
        handler=shorts_mode,
    ))
    registry.register(ToolSpec(
        name="handsfree_mode",
        description=(
            "Advanced Voice Mouse / Hands-Free PC Mode with a click-through 3x3 recursive "
            "numbered grid (1-9), click/double/right/drag, directional steering, auto-scroll, "
            "and common keyboard shortcuts."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "start", "stop", "status", "show_grid", "hide_grid", "reset_grid", "zoom_out",
                        "zoom_cell", "click_cell", "double_click_cell", "triple_click_cell",
                        "right_click_cell", "middle_click_cell", "hover_cell", "multi_click_cells", "drag_cells", "drag_dir", "draw",
                        "click", "double_click", "triple_click", "right_click", "middle_click",
                        "mouse_down", "mouse_up", "move", "jump", "goto_folder", "scroll", "auto_scroll",
                        "stop_scroll", "shortcut",
                    ],
                },
                "cell": {"type": "integer", "description": "Grid cell 1..9."},
                "target_cell": {"type": "integer", "description": "Destination cell 1..9 for drag."},
                "direction": {"type": "string", "description": "up, down, left, right."},
                "step": {"type": "string", "description": "tiny, small, medium, big, far."},
                "target": {"type": "string", "description": "Shortcut name or jump target."},
            },
            "required": ["action"],
        },
        handler=handsfree_mode,
    ))
    registry.register(ToolSpec(
        name="find_and_act",
        description=(
            "Smart file search across user folders (Downloads, Desktop, Documents, Pictures, "
            "Videos, Music) by keyword, file type, or recency (days), with "
            "instant actions: find, open, reveal, copy_path, or zip."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Filename/folder keywords."},
                "action": {"type": "string", "enum": ["find", "open", "reveal", "copy_path", "zip"]},
                "file_type": {"type": "string", "description": "Optional type (pdf, image, video, audio, zip, doc, code) or extension."},
                "days": {"type": "integer", "description": "Only files modified within the last N days."},
            },
            "required": ["action"],
        },
        handler=find_and_act,
    ))
    registry.register(ToolSpec(
        name="quick_media_pdf",
        description=(
            "Local zero-install media, image, archive, and PDF toolkit: images_to_pdf, "
            "convert_image, compress_image, zip, unzip, or image_info."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["images_to_pdf", "convert_image", "compress_image", "zip", "unzip", "image_info"]},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "List of input file paths."},
                "target": {"type": "string", "description": "Single input file/folder path."},
                "output_format": {"type": "string", "description": "Target format for convert_image (png, jpg, webp, bmp, tiff)."},
                "quality": {"type": "integer", "description": "JPEG quality 10-95 for compress_image."},
                "scale": {"type": "number", "description": "Resize scale 0.1-1.0 for compress_image."},
            },
            "required": ["action"],
        },
        handler=quick_media_pdf,
    ))
    registry.register(ToolSpec(
        name="app_shortcuts",
        description=(
            "App-aware smart shortcuts for any app on Windows (Chrome/Edge/Brave/Firefox, "
            "File Explorer, VS Code/Antigravity/IDE, Terminal, Office, Notepad, Media Players, "
            "Chat apps, and universal Windows fallback). Can show or run any listed shortcut."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["show", "run"]},
                "app_name": {"type": "string", "description": "Optional app name; defaults to active foreground app."},
                "run_shortcut": {"type": "string", "description": "Shortcut label or combo when action='run'."},
            },
            "required": ["action"],
        },
        handler=app_shortcuts,
    ))
    registry.register(ToolSpec(
        name="autopilot_routine",
        description=(
            "Create, list, toggle, remove, or immediately run scheduled autopilot routines "
            "triggered by daily time (HH:MM), low battery (<= pct unplugged), or app open (exe name)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "remove", "toggle", "run_now"]},
                "name": {"type": "string", "description": "Unique routine name."},
                "trigger": {"type": "string", "enum": ["time", "battery", "app_open"]},
                "task": {"type": "string", "enum": ["clean_temp", "optimize_ram", "mute", "lock", "notify"]},
                "time_hhmm": {"type": "string", "description": "24h HH:MM for trigger='time'."},
                "battery_pct": {"type": "integer", "description": "Threshold % for trigger='battery'."},
                "app_exe": {"type": "string", "description": "Process exe name for trigger='app_open'."},
                "message": {"type": "string", "description": "Reminder text for task='notify'."},
            },
            "required": ["action"],
        },
        handler=autopilot_routine,
    ))
    registry.register(ToolSpec(
        name="command_pack",
        description=(
            "Execute any command from Hero's 500+ Command Pack: Windows 11 ms-settings pages, "
            "built-in tools & Control Panel applets, popular websites, hotkeys/shortcuts across "
            "all major apps, and live PC info queries."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["stats", "search", "settings", "tool", "url", "hotkey", "info"]},
                "command": {"type": "string", "description": "Exact command phrase from the pack."},
            },
            "required": ["action"],
        },
        handler=command_pack,
    ))
    registry.register(ToolSpec(
        name="check_my_computer",
        description=(
            "Run local non-destructive readiness checks (display size & DPI scale, screen capture, "
            "active window focus, pointer control, RAM/battery, and AI provider config)."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=check_my_computer,
    ))
    registry.register(ToolSpec(
        name="opensky_label",
        description="Display an instant floating label banner on screen (works offline, auto-dismisses).",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Short label text to show on screen."},
                "duration_ms": {"type": "integer", "description": "Auto-hide delay in milliseconds."},
            },
            "required": ["text"],
        },
        handler=opensky_label,
    ))
    registry.register(ToolSpec(
        name="repeat_scroll",
        description="Scroll a little more in the most recent scroll direction (within 15 seconds).",
        parameters={
            "type": "object",
            "properties": {
                "amount": {"type": "integer", "description": "Scroll amount (80..1200)."},
            },
            "required": [],
        },
        handler=repeat_scroll,
    ))
    registry.register(ToolSpec(
        name="workflow_runner",
        description=(
            "Save, list, delete, or run reusable parameterized multi-step workflows with "
            "{{var}} placeholders stored in workflows.json."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["save", "run", "list", "delete"]},
                "name": {"type": "string", "description": "Workflow name (letters, numbers, hyphens)."},
                "steps": {"type": "array", "items": {"type": "string"}, "description": "1..8 local command step templates."},
                "variables": {"type": "object", "description": "Key-value map for {{var}} placeholders."},
                "value": {"type": "string", "description": "Single shortcut value for the first {{var}}."},
            },
            "required": ["action"],
        },
        handler=workflow_runner,
    ))
    registry.register(ToolSpec(
        name="multiclick_loop",
        description=(
            "AI Vision multiclick loop: takes one screenshot, asks AI to locate and click the 1st target, "
            "takes a verification screenshot, and reuses that exact verification screenshot for each next target "
            "in a loop (N+1 screenshots for N clicks, no confirmation prompts)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "targets": {
                    "type": "string",
                    "description": "Comma/then-separated target names in click order, e.g. 'Settings, Wi-Fi, Bluetooth'.",
                },
                "settle_sec": {"type": "number", "description": "Wait after each click before verification screenshot (default 0.55)."},
            },
            "required": ["targets"],
        },
        handler=multiclick_loop,
    ))
    registry.register(ToolSpec(
        name="draw_on_paint",
        description=(
            "Open or focus Microsoft Paint and draw shapes, composite sketches (house, sun, stickman, tree, "
            "flower, car), or any AI-generated line-art subject smoothly on the canvas."
        ),
        parameters={
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "What to draw on Paint, e.g. 'house', 'star', 'cat', 'rocket'."},
                "size": {"type": "integer", "description": "Approximate drawing size in pixels (default 300)."},
            },
            "required": ["subject"],
        },
        handler=draw_on_paint,
    ))
    registry.register(ToolSpec(
        name="paint_mode",
        description=(
            "Full interactive Microsoft Paint Mode: start/stop/status, color switching, tool switching "
            "(pencil, fill bucket, text, eraser, picker, magnifier, brush size), auto-fill, clear/undo/redo/new/grid/rulers, "
            "write text, multi-object scene composer, auto-save drawing, connected contour image tracing, "
            "and emergency stop drawing."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "stop", "stop_drawing", "status", "shortcuts", "color", "tool", "canvas", "uia_button", "shape", "brush_type", "rotate", "fill", "write", "save", "trace", "draw"],
                },
                "value": {"type": "string", "description": "Color name, tool name, text, filename, image path, or drawing prompt."},
            },
            "required": ["action"],
        },
        handler=paint_mode,
    ))
    registry.register(ToolSpec(
        name="macro_recorder",
        description=(
            "Live mouse macro recorder: record real left/right/middle clicks with timing, "
            "stop and save to macros.json, replay smoothly, list, or delete saved macros."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "play", "list", "delete", "status"]},
                "name": {"type": "string", "description": "Optional macro name."},
            },
            "required": ["action"],
        },
        handler=macro_recorder,
    ))
    registry.register(ToolSpec(
        name="open_in_context",
        description=(
            "Open the active File Explorer folder (or an explicit path) in Windows Terminal, "
            "PowerShell, CMD, VS Code, Antigravity, Cursor, Explorer, or copy its path."
        ),
        parameters={
            "type": "object",
            "properties": {
                "app": {
                    "type": "string",
                    "enum": ["terminal", "powershell", "cmd", "vscode", "antigravity", "cursor", "explorer", "copy_path"],
                },
                "path": {"type": "string", "description": "Optional explicit folder path."},
            },
            "required": ["app"],
        },
        handler=open_in_context,
    ))
    return registry, index