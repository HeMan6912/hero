"""Native multi-tasking: Camera and WhatsApp pipelines.

Same safety rails as the mouse tools: the real app window must be found and
focused before any key is sent, WhatsApp messages are confirmed before typing,
input is guarded against focus changes, and a delivered keystroke is never
reported as a verified app result. Only a new Camera Roll file counts as a
verified photo.
"""
from __future__ import annotations

import asyncio
import ctypes
from datetime import datetime
import io
import logging
import os
import time
import webbrowser
from pathlib import Path

from PIL import Image
import psutil
import pyautogui
import win32gui
import win32process

from tools.mouse_actions import (
    _GuardError,
    _clamp,
    _ensure_dpi_aware,
    _failed,
    _foreground_guard,
    _inject_click,
    _locate_prompt,
    _sent,
    _virtual_screen,
)
from tools.system_actions import _focus_window
from tools.text_input import _BATCH_CHARACTERS, _MODIFIERS, INPUT, _native_api, _unicode_inputs
from tools.tool_registry import ToolContext, safety_guards_enabled
from tools.vision_tools import capture_full_screen, discard_capture

log = logging.getLogger(__name__)

_CAMERA_PROCESSES = frozenset({"windowscamera.exe"})
_WHATSAPP_PROCESSES = frozenset({"whatsapp.exe", "whatsappdesktop.exe"})
_PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png"})
_MAX_MESSAGE = 2000


def get_camera_roll_dir() -> Path:
    """Resolve the user's Camera Roll directory dynamically via Windows shell API."""
    try:
        import ctypes.wintypes
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHGetFolderPathW.argtypes = [
            ctypes.wintypes.HWND, ctypes.c_int, ctypes.wintypes.HANDLE,
            ctypes.wintypes.DWORD, ctypes.wintypes.LPWSTR,
        ]
        shell32.SHGetFolderPathW.restype = ctypes.c_long
        buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
        # 0x0027 = CSIDL_MYPICTURES
        shell32.SHGetFolderPathW(None, 0x0027, None, 0, buf)
        if buf.value:
            candidate = Path(buf.value) / "Camera Roll"
            if candidate.exists():
                return candidate
    except Exception as exc:
        log.warning("Could not resolve CSIDL_MYPICTURES: %s", exc)

    std = Path.home() / "Pictures" / "Camera Roll"
    if std.exists():
        return std

    onedrive = Path.home() / "OneDrive" / "Pictures" / "Camera Roll"
    if onedrive.exists():
        return onedrive

    return std


def _find_app_window(process_names: frozenset[str], exact_title: str) -> int | None:
    """Find the real app window by process, not by any title mentioning it.

    A browser tab titled "camera settings" or a document about WhatsApp must
    never receive shutter keys or messages. An exact-title match is only a
    fallback for apps whose process name is unknown.
    """
    process_match: list[int] = []
    title_match: list[int] = []

    def enum_cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return
        try:
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            name = str(psutil.Process(pid).name()).casefold()
        except Exception:
            name = ""
        if name in process_names:
            process_match.append(hwnd)
        elif title.casefold() == exact_title:
            title_match.append(hwnd)

    try:
        win32gui.EnumWindows(enum_cb, None)
    except Exception:
        pass
    return (process_match or title_match or [None])[0]


def find_camera_window() -> int | None:
    """Find the visible Windows Camera app window handle."""
    return _find_app_window(_CAMERA_PROCESSES, "camera")


def find_whatsapp_window() -> int | None:
    """Find the visible WhatsApp Desktop app window handle."""
    return _find_app_window(_WHATSAPP_PROCESSES, "whatsapp")


async def _launch_and_wait(uri: str, finder, timeout: float = 4.0) -> int | None:
    """Launch a protocol app and wait for its real window; never use a shell."""
    try:
        os.startfile(uri)
    except Exception:
        return None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = finder()
        if hwnd:
            return hwnd
        await asyncio.sleep(0.2)
    return finder()


def _roll_photos(directory: Path) -> set[Path]:
    try:
        return {f for f in directory.glob("*.*") if f.suffix.lower() in _PHOTO_SUFFIXES}
    except OSError:
        return set()


async def camera_action(context: ToolContext, action: str) -> dict:
    """Automate Windows Camera with a verified target and honest results."""
    action = str(action).strip().lower()

    if action == "open":
        hwnd = find_camera_window()
        if hwnd:
            if not await asyncio.to_thread(_focus_window, hwnd):
                return _failed("Could not bring Windows Camera to the foreground.", action="open")
            if context.set_target:
                context.set_target(hwnd)
            return {"ok": True, "verified": True, "action": "open",
                    "final_reply": "Brought Camera to foreground."}
        hwnd = await _launch_and_wait("microsoft.windows.camera:", find_camera_window)
        if not hwnd:
            return _failed("Windows Camera did not open. Check that the Camera app is installed.",
                           action="open")
        await asyncio.to_thread(_focus_window, hwnd)
        if context.set_target:
            context.set_target(hwnd)
        return {"ok": True, "verified": True, "action": "open",
                "final_reply": "Opened Windows Camera."}

    if action in {"take_photo", "take_phto", "capture"}:
        hwnd = find_camera_window()
        if not hwnd:
            hwnd = await _launch_and_wait("microsoft.windows.camera:", find_camera_window)
            if hwnd:
                await asyncio.sleep(1.5)  # camera sensor warm-up
        if not hwnd:
            return _failed("Windows Camera is not open and could not be launched. "
                           "No shutter key was sent.", action="take_photo")
        if not await asyncio.to_thread(_focus_window, hwnd):
            return _failed("Could not focus Windows Camera. No shutter key was sent.",
                           action="take_photo")
        try:
            await asyncio.to_thread(_foreground_guard, hwnd)
        except _GuardError as exc:
            return _failed(str(exc), action="take_photo")

        roll_dir = get_camera_roll_dir()
        existing = _roll_photos(roll_dir) if roll_dir.exists() else set()

        def _shutter() -> None:
            # Last native check before the key: never shoot into another app.
            _foreground_guard(hwnd)
            pyautogui.press("space")

        try:
            await asyncio.to_thread(_shutter)
        except _GuardError as exc:
            return _failed(str(exc), action="take_photo")
        except Exception:
            log.warning("Camera shutter injection failed", exc_info=True)
            return _failed("The shutter key could not be delivered; no photo was taken.",
                           action="take_photo")

        # A new file in Camera Roll is the only real verification of a capture.
        new_photo: Path | None = None
        if roll_dir.exists():
            for _ in range(13):
                await asyncio.sleep(0.3)
                fresh = _roll_photos(roll_dir) - existing
                if fresh:
                    try:
                        new_photo = max(fresh, key=lambda f: f.stat().st_mtime)
                    except OSError:
                        new_photo = next(iter(fresh))
                    break
        if new_photo:
            return {"ok": True, "verified": True, "action": "take_photo",
                    "file": str(new_photo),
                    "final_reply": f"Captured photo: {new_photo.name}."}
        return _sent("Shutter key sent to Windows Camera, but no new photo appeared in "
                     "Camera Roll; the capture is not verified.", action="take_photo")

    if action in {"open_latest", "open_photo", "view_photo", "show_photo"}:
        roll_dir = get_camera_roll_dir()
        if not roll_dir.exists():
            return _failed("Could not locate the Camera Roll directory.", action="open_latest")
        photos = _roll_photos(roll_dir)
        if not photos:
            return _failed("No photos found in Camera Roll.", action="open_latest")
        try:
            latest = max(photos, key=lambda f: f.stat().st_mtime)
        except OSError:
            return _failed("Could not read the Camera Roll photos.", action="open_latest")
        try:
            os.startfile(str(latest))
        except Exception:
            return _failed(f"Failed to open photo: {latest.name}", action="open_latest")
        return {"ok": True, "verified": False, "action": "open_latest", "file": str(latest),
                "final_reply": f"Opened latest photo: {latest.name}."}

    if action in {"capture_and_view", "take_and_open"}:
        captured = await camera_action(context, "take_photo")
        if captured.get("error"):
            return {**captured, "action": "capture_and_view"}
        await asyncio.sleep(0.8)
        opened = await camera_action(context, "open_latest")
        if opened.get("error"):
            return {**opened, "action": "capture_and_view",
                    "final_reply": f"{captured.get('final_reply', '')} {opened['final_reply']}"}
        reply = f"{captured.get('final_reply', '')} {opened.get('final_reply', '')}".strip()
        if not captured.get("verified"):
            reply += " The opened photo may be an older one."
        return {"ok": True, "verified": bool(captured.get("verified")),
                "action": "capture_and_view", "file": opened.get("file"),
                "final_reply": reply}

    return _failed(f"Unknown camera action: {action}")


class _PartialMessage(RuntimeError):
    """Typing stopped mid-message; carries how many characters were delivered."""

    def __init__(self, message: str, sent: int) -> None:
        super().__init__(message)
        self.sent = sent


async def whatsapp_action(context: ToolContext, action: str, message: str = "hi") -> dict:
    """Open WhatsApp, or send a confirmed message to the topmost recent chat."""
    action = str(action).strip().lower()

    if action == "open":
        hwnd = find_whatsapp_window()
        if hwnd:
            if not await asyncio.to_thread(_focus_window, hwnd):
                return _failed("Could not bring WhatsApp to the foreground.", action="open")
            return {"ok": True, "verified": True, "action": "open",
                    "final_reply": "Brought WhatsApp to foreground."}
        hwnd = await _launch_and_wait("whatsapp:", find_whatsapp_window, timeout=4.5)
        if hwnd:
            await asyncio.to_thread(_focus_window, hwnd)
            return {"ok": True, "verified": True, "action": "open",
                    "final_reply": "Opened WhatsApp."}
        if webbrowser.open("https://web.whatsapp.com"):
            return {"ok": True, "verified": False, "action": "open",
                    "final_reply": "WhatsApp Desktop did not open; opened WhatsApp Web in your browser."}
        return _failed("WhatsApp did not open. Install WhatsApp Desktop or open web.whatsapp.com yourself.",
                       action="open")

    if action in {"send_recent", "message_recent", "send"}:
        text = str(message).strip()
        if not text:
            return _failed("A message text is required.", action="send_recent")
        if len(text) > _MAX_MESSAGE:
            return _failed(f"Message is too long (max {_MAX_MESSAGE} characters). Nothing was sent.",
                           action="send_recent")

        if safety_guards_enabled(context):
            approved = await context.ask_confirmation(
                "Hero WhatsApp message",
                f"Send this message to the topmost recent chat in WhatsApp?\n\n\"{text}\"\n\n"
                "Hero clicks the first chat in the list, types the message and presses Enter. "
                "The recipient is whoever is at the top of your chat list, and delivery "
                "cannot be verified.",
            )
            if not approved:
                return _failed("WhatsApp message cancelled. Nothing was typed or sent.",
                               action="send_recent", cancelled=True)

        hwnd = find_whatsapp_window()
        if not hwnd:
            hwnd = await _launch_and_wait("whatsapp:", find_whatsapp_window, timeout=4.5)
            if hwnd:
                await asyncio.sleep(1.2)  # let the chat list render
        if not hwnd:
            webbrowser.open("https://web.whatsapp.com")
            return {"ok": True, "verified": False, "status": "opened_only",
                    "action": "send_recent", "message": text,
                    "final_reply": "WhatsApp Desktop did not open; opened WhatsApp Web instead. "
                                   "Nothing was typed or sent — select the chat and send the message yourself."}
        if not await asyncio.to_thread(_focus_window, hwnd):
            return _failed("Could not focus WhatsApp. Nothing was typed or sent.", action="send_recent")
        await asyncio.sleep(0.4)

        def _select_chat() -> None:
            _ensure_dpi_aware()
            _foreground_guard(hwnd)
            rect = win32gui.GetWindowRect(hwnd)
            # First chat entry heuristic, clamped inside the real window bounds.
            x = rect[0] + min(220, max(1, (rect[2] - rect[0]) // 2))
            y = rect[1] + min(180, max(1, (rect[3] - rect[1]) // 2))
            pyautogui.click(x, y)

        try:
            await asyncio.to_thread(_select_chat)
        except _GuardError as exc:
            return _failed(str(exc), action="send_recent")
        except Exception:
            log.warning("WhatsApp chat selection failed", exc_info=True)
            return _failed("Could not select the recent chat. Nothing was typed or sent.",
                           action="send_recent")
        await asyncio.sleep(0.4)

        def _type_and_send() -> None:
            user32 = _native_api()
            sent = 0
            for start in range(0, len(text), _BATCH_CHARACTERS):
                _foreground_guard(hwnd)
                if any(user32.GetAsyncKeyState(key) & 0x8000 for key in _MODIFIERS):
                    raise _PartialMessage("Stopped: a modifier key is held.", sent)
                batch = text[start:start + _BATCH_CHARACTERS]
                events = _unicode_inputs(batch)
                accepted = user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
                if not isinstance(accepted, int) or accepted != len(events):
                    raise _PartialMessage(
                        "Stopped: Windows accepted only part of the message.", sent)
                sent += len(batch)
            # Enter sends the message: only press it while WhatsApp is still focused.
            _foreground_guard(hwnd)
            pyautogui.press("enter")

        try:
            await asyncio.to_thread(_type_and_send)
        except _PartialMessage as exc:
            return _failed(f"{exc} {exc.sent} of {len(text)} characters were typed; "
                           "Enter was not pressed. Check the chat box before retrying.",
                           action="send_recent", characters_sent=exc.sent, partial=True)
        except _GuardError as exc:
            return _failed(str(exc), action="send_recent")
        except Exception:
            log.warning("WhatsApp message injection failed", exc_info=True)
            return _failed("The message could not be delivered; WhatsApp's state is unknown. "
                           "Check the chat before retrying.", action="send_recent")
        return _sent(f"Typed \"{text}\" into the topmost recent WhatsApp chat and pressed "
                     "Enter; delivery is not verified.",
                     action="send_recent", message=text, target_verified=True)

    return _failed(f"Unknown WhatsApp action: {action}")


_TEMP_DOWNLOAD_SUFFIXES = frozenset({".crdownload", ".tmp", ".part", ".opdownload"})


def get_downloads_dir() -> Path:
    for candidate in (
        Path.home() / "Downloads",
        Path.home() / "OneDrive" / "Downloads",
    ):
        if candidate.is_dir():
            return candidate
    return Path.home() / "Downloads"


def _snapshot_dir(folder: Path) -> dict[str, tuple[float, int]]:
    snap: dict[str, tuple[float, int]] = {}
    if not folder.is_dir():
        return snap
    try:
        for entry in folder.iterdir():
            if not entry.is_file() or entry.suffix.lower() in _TEMP_DOWNLOAD_SUFFIXES:
                continue
            try:
                st = entry.stat()
                snap[entry.name] = (st.st_mtime, st.st_size)
            except OSError:
                continue
    except OSError:
        pass
    return snap


def _find_new_download(folder: Path, before: dict[str, tuple[float, int]]) -> Path | None:
    if not folder.is_dir():
        return None
    candidates: list[tuple[float, Path]] = []
    try:
        for entry in folder.iterdir():
            if not entry.is_file() or entry.suffix.lower() in _TEMP_DOWNLOAD_SUFFIXES:
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            prev = before.get(entry.name)
            if prev is None or (st.st_mtime > prev[0] and st.st_size != prev[1]):
                candidates.append((st.st_mtime, entry))
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def _is_save_dialog(hwnd: int) -> bool:
    if not hwnd:
        return False
    try:
        cls = str(win32gui.GetClassName(hwnd) or "").strip()
        title = str(win32gui.GetWindowText(hwnd) or "").strip().lower()
        return cls == "#32770" or any(w in title for w in ("save as", "save image", "save picture", "save file"))
    except Exception:
        return False


def _prepare_jpeg_payload(path: str | Path) -> tuple[bytes, int, int, int, int, Image.Image]:
    with Image.open(path) as img:
        orig = img.convert("RGB")
        raw_w, raw_h = orig.size
        scale = min(1.0, 1600 / max(raw_w, raw_h))
        img_w = max(1, int(round(raw_w * scale)))
        img_h = max(1, int(round(raw_h * scale)))
        resized = orig.resize((img_w, img_h), Image.Resampling.LANCZOS) if scale < 1.0 else orig
        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue(), img_w, img_h, raw_w, raw_h, orig


async def save_screen_image(
    context: ToolContext,
    description: str,
    open_after: bool = True,
    destination: str = "",
) -> dict:
    """Visually locate a described image on screen, save/download it, and optionally open it."""
    from contextlib import nullcontext

    desc = str(description or "").strip()
    if not desc:
        return _failed("Describe which image on the screen to download.")
    provider = getattr(context, "gemini", None)
    if provider is None:
        return _failed("Downloading a described screen image requires an active Gemini Vision connection.")

    allow_terminals = not safety_guards_enabled(context)
    guard_ctx = context.capture_guard() if getattr(context, "capture_guard", None) is not None else nullcontext()

    dl_dir = Path(os.path.expandvars(destination)).expanduser() if str(destination).strip() else get_downloads_dir()
    dl_dir.mkdir(parents=True, exist_ok=True)
    before = _snapshot_dir(dl_dir)

    saved_path: Path | None = None
    method = "browser_download"
    label = desc

    async with guard_ctx:
        try:
            shot = await asyncio.to_thread(capture_full_screen, 0)
            left, top, width, height = await asyncio.to_thread(_virtual_screen)
        except Exception:
            log.warning("Visual capture failed", exc_info=True)
            return _failed("Could not capture the screen to locate the image.")

        path1 = shot.get("path")
        orig_img: Image.Image | None = None
        try:
            payload, img_w, img_h, raw_w, raw_h, orig_img = await asyncio.to_thread(_prepare_jpeg_payload, path1)
        except Exception:
            log.warning("Visual capture could not be read", exc_info=True)
            return _failed("Could not read the screen capture.")
        finally:
            discard_capture(path1)

        try:
            if hasattr(provider, "locate_region"):
                found = await provider.locate_region(payload, desc, image_size=(img_w, img_h))
            else:
                found = await provider.locate_on_screen(
                    payload,
                    desc,
                    image_size=(img_w, img_h),
                    prompt=_locate_prompt(desc, img_w, img_h),
                )
        except Exception as exc:
            if orig_img is not None:
                orig_img.close()
            return _failed(f"Could not locate '{desc}': {exc}")

        if not found:
            if orig_img is not None:
                orig_img.close()
            return _failed(f"Could not see '{desc}' on screen. Make sure it is visible and unobstructed.")

        label = str(found.get("label") or desc)
        target_x = _clamp(left + found["x"] * (width / img_w), left, left + width - 1)
        target_y = _clamp(top + found["y"] * (height / img_h), top, top + height - 1)

        try:
            hwnd, win_title = await asyncio.to_thread(
                _foreground_guard, fallback=context.target_hwnd, allow_terminals=allow_terminals
            )
            await asyncio.to_thread(_inject_click, "Right-click", target_x, target_y, "right", hwnd, allow_terminals)
        except _GuardError as exc:
            if orig_img is not None:
                orig_img.close()
            return _failed(str(exc))
        except Exception as exc:
            if orig_img is not None:
                orig_img.close()
            return _failed(f"Could not right-click '{desc}': {exc}")

        await asyncio.sleep(0.45)

        # Capture context menu and click "Save image as..." if visible
        menu_clicked = False
        try:
            shot2 = await asyncio.to_thread(capture_full_screen, 0)
            path2 = shot2.get("path")
            try:
                payload2, w2, h2, _, _, img2 = await asyncio.to_thread(_prepare_jpeg_payload, path2)
                img2.close()
            finally:
                discard_capture(path2)
            menu_target = await provider.locate_on_screen(
                payload2,
                "Save image as or Save picture as context menu item",
                image_size=(w2, h2),
                prompt=_locate_prompt("Save image as context menu item", w2, h2),
            )
            if menu_target:
                mx = _clamp(left + menu_target["x"] * (width / w2), left, left + width - 1)
                my = _clamp(top + menu_target["y"] * (height / h2), top, top + height - 1)
                await asyncio.to_thread(_inject_click, "Click", mx, my, "left", hwnd, allow_terminals)
                menu_clicked = True
        except Exception:
            menu_clicked = False

        # Chromium/Edge/Comet fallback accelerator ('v') if visual menu locate missed
        if not menu_clicked and any(b in win_title.lower() for b in ("chrome", "edge", "comet", "brave")):
            try:
                await asyncio.to_thread(pyautogui.press, "v")
            except Exception:
                pass

        # Wait up to 3.5s for the Save As dialog, then confirm with Enter
        dialog_confirmed = False
        for _ in range(14):
            await asyncio.sleep(0.25)
            fg = await asyncio.to_thread(win32gui.GetForegroundWindow)
            if _is_save_dialog(fg):
                await asyncio.sleep(0.25)
                try:
                    await asyncio.to_thread(pyautogui.press, "enter")
                    dialog_confirmed = True
                except Exception:
                    pass
                break

        # Poll Downloads up to 8s for new/updated file (if Save dialog confirmed or immediate download triggered)
        poll_steps = 32 if (dialog_confirmed or menu_clicked) else 4
        for _ in range(poll_steps):
            await asyncio.sleep(0.25)
            cand = await asyncio.to_thread(_find_new_download, dl_dir, before)
            if cand is not None:
                # Confirm write completed
                try:
                    sz1 = cand.stat().st_size
                    await asyncio.sleep(0.20)
                    sz2 = cand.stat().st_size
                    if sz2 >= sz1 and sz2 > 0:
                        saved_path = cand
                        break
                except OSError:
                    continue

        # Fallback: crop exact bounding region from unobstructed screenshot if site/app blocked Save As
        if saved_path is None:
            if not dialog_confirmed:
                try:
                    await asyncio.to_thread(pyautogui.press, "esc")
                except Exception:
                    pass
            if (
                orig_img is not None
                and all(k in found for k in ("x1", "y1", "x2", "y2"))
                and found["x2"] - found["x1"] >= 12
                and found["y2"] - found["y1"] >= 12
            ):
                sx1 = max(0, min(raw_w - 1, int(round(found["x1"] * (raw_w / img_w)))))
                sy1 = max(0, min(raw_h - 1, int(round(found["y1"] * (raw_h / img_h)))))
                sx2 = max(sx1 + 1, min(raw_w, int(round(found["x2"] * (raw_w / img_w)))))
                sy2 = max(sy1 + 1, min(raw_h, int(round(found["y2"] * (raw_h / img_h)))))
                crop_path = dl_dir / f"hero_saved_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
                await asyncio.to_thread(orig_img.crop((sx1, sy1, sx2, sy2)).save, crop_path, format="PNG")
                saved_path = crop_path
                method = "screen_crop"

        if orig_img is not None:
            orig_img.close()

    if saved_path is None:
        return _failed(
            f"Located '{label}', but no image download appeared in {dl_dir}.",
            action="save_screen_image",
        )

    opened = False
    if open_after:
        try:
            await asyncio.to_thread(os.startfile, str(saved_path))
            opened = True
        except OSError as exc:
            return {
                "path": str(saved_path), "opened": False, "method": method, "label": label,
                "verified": True,
                "final_reply": f"Saved '{label}' to {saved_path}, but could not open it automatically: {exc}",
            }

    prefix = "Downloaded" if method == "browser_download" else "Captured and saved"
    suffix = " and opened it." if opened else "."
    return {
        "path": str(saved_path),
        "opened": opened,
        "method": method,
        "label": label,
        "verified": True,
        "final_reply": f"{prefix} '{label}' to {saved_path}{suffix}",
    }

