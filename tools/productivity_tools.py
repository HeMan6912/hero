"""Productivity, web research, clipboard, memory, document, timer, and RAM tools."""

from __future__ import annotations

import asyncio
import csv
import ctypes
from ctypes import wintypes
import gc
import html
from html.parser import HTMLParser
import io
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, quote_plus, unquote, urlsplit

import psutil

from tools.tool_registry import ToolContext, safety_guards_enabled

log = logging.getLogger(__name__)

_ACTIVE_TIMERS: dict[str, dict] = {}
_TIMER_COUNTER = 0
_MAX_CLIPBOARD_CHARS = 12000
_MAX_FETCH_BYTES = 1_500_000
_MAX_FETCH_CHARS = 8000
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_SET_QUOTA = 0x0100


class _ReadableHTMLParser(HTMLParser):
    """Extract clean readable title and body text from HTML."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})
    _BLOCK_TAGS = frozenset({"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br", "section", "article"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True
        elif t in self._BLOCK_TAGS and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False
        elif t in self._BLOCK_TAGS and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def _failure(message: str, **details) -> dict:
    return {"error": message, "verified": False, "final_reply": message, **details}


def _is_public_hostname(host: str) -> bool:
    """Reject loopback, private, link-local, and multicast targets to prevent SSRF."""
    if not host:
        return False
    low = host.strip().lower().rstrip(".")
    if low in {"localhost", "localhost.localdomain"}:
        return False
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        addr = info[4][0].split("%")[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False
    return True


def _fetch_url_sync(url: str, max_chars: int, allow_private: bool = False) -> dict:
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return _failure("Only valid http:// or https:// URLs are supported.")
    if not allow_private and not _is_public_hostname(parts.hostname):
        return _failure("Blocked private, loopback, or unresolvable host.")

    req = urllib.request.Request(
        url.strip(),
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HeroAssistant/1.0",
            "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.5",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            final_url = resp.geturl()
            final_host = urlsplit(final_url).hostname or ""
            if not allow_private and not _is_public_hostname(final_host):
                return _failure("Redirected to a blocked private or loopback host.")
            content_type = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(_MAX_FETCH_BYTES)
    except urllib.error.HTTPError as exc:
        return _failure(f"HTTP error {exc.code} while fetching the page.")
    except Exception as exc:
        return _failure(f"Could not fetch URL: {exc}")

    text_raw = raw.decode("utf-8", errors="replace")
    title = ""
    if "html" in content_type or "<html" in text_raw[:500].lower():
        parser = _ReadableHTMLParser()
        parser.feed(text_raw)
        parser.close()
        title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
        body = "".join(parser.text_parts)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in body.splitlines()]
        clean_text = "\n".join(ln for ln in lines if ln)
    else:
        clean_text = text_raw.strip()

    bounded = clean_text[:max_chars]
    return {
        "url": final_url,
        "title": title,
        "content": bounded,
        "truncated": len(clean_text) > len(bounded),
        "verified": True,
        "final_reply": f"Fetched content from {title or final_url} ({len(bounded)} chars).",
    }


async def web_fetch(context: ToolContext, url: str, max_chars: int = _MAX_FETCH_CHARS) -> dict:
    """Fetch and extract readable text from a web page or document."""
    clamped = max(500, min(int(max_chars), 16000))
    return await asyncio.to_thread(
        _fetch_url_sync, url, clamped, not safety_guards_enabled(context)
    )


def _read_clipboard_sync() -> str:
    import win32clipboard
    import win32con

    win32clipboard.OpenClipboard()
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            return str(data or "")
        return ""
    finally:
        win32clipboard.CloseClipboard()


def _write_clipboard_sync(text: str) -> None:
    import win32clipboard
    import win32con

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


async def clipboard_action(context: ToolContext, action: str, text: str = "") -> dict:
    """Read or write the Windows clipboard text."""
    act = (action or "").strip().lower()
    if act == "read":
        try:
            content = await asyncio.to_thread(_read_clipboard_sync)
        except Exception as exc:
            return _failure(f"Could not read clipboard: {exc}")
        if not content:
            return {
                "action": "read",
                "text": "",
                "empty": True,
                "verified": True,
                "final_reply": "Your clipboard is currently empty (or does not contain plain text).",
            }
        preview = content[:_MAX_CLIPBOARD_CHARS]
        return {
            "action": "read",
            "text": preview,
            "length": len(content),
            "truncated": len(content) > len(preview),
            "verified": True,
            "final_reply": f"Clipboard text ({len(content)} chars):\n{preview}",
        }

    if act == "write":
        if not text:
            return _failure("Provide non-empty text to copy to the clipboard.")
        if len(text) > _MAX_CLIPBOARD_CHARS:
            return _failure(f"Clipboard text exceeds {_MAX_CLIPBOARD_CHARS} characters.")
        if safety_guards_enabled(context) and context.config.confirm_mutating_commands:
            preview = text if len(text) <= 180 else text[:177] + "..."
            approved = await context.ask_confirmation(
                "Confirm clipboard update",
                f"Hero wants to replace your clipboard text with:\n\n{preview}",
            )
            if not approved:
                return _failure("User declined clipboard update.", declined=True)
        try:
            await asyncio.to_thread(_write_clipboard_sync, text)
        except Exception as exc:
            return _failure(f"Could not update clipboard: {exc}")
        return {
            "action": "write",
            "length": len(text),
            "verified": True,
            "final_reply": f"Copied {len(text)} characters to your clipboard.",
        }

    if act in {"history", "restore", "clear_history"}:
        features = getattr(context, "features", None)
        if features is not None and not getattr(features, "clipboard_history", True):
            return _failure("Clipboard history is disabled in Settings -> Features.")
        memory = getattr(context, "memory", None)
        if memory is None:
            return _failure("Clipboard history store is unavailable.")
        if act == "clear_history":
            removed = memory.clear_clipboard_history()
            return {"action": "clear_history", "removed": removed, "verified": True, "final_reply": f"Cleared {removed} clipboard history entry(s)."}
        items = memory.list_clipboard(limit=15)
        if act == "history":
            if not items:
                return {"action": "history", "items": [], "verified": True, "final_reply": "Clipboard history is empty."}
            lines = [f"[{it['index']}] {' '.join(it['text'].split())[:72]}" for it in items[:10]]
            return {"action": "history", "items": items, "verified": True, "final_reply": "Clipboard history:\n" + "\n".join(lines)}
        # restore by 1-based index
        idx_str = (text or "").strip()
        if not idx_str.isdigit():
            return _failure("Specify which clipboard history number to restore (e.g. 1).")
        pick = int(idx_str)
        match_item = next((it for it in items if it["index"] == pick), None)
        if match_item is None:
            return _failure(f"Clipboard history item #{pick} not found.")
        try:
            await asyncio.to_thread(_write_clipboard_sync, match_item["text"])
        except Exception as exc:
            return _failure(f"Could not restore clipboard item #{pick}: {exc}")
        return {"action": "restore", "index": pick, "verified": True, "final_reply": f"Restored clipboard item #{pick}."}

    return _failure("Unsupported clipboard action. Use 'read', 'write', 'history', 'restore', or 'clear_history'.")


async def memory_fact(
    context: ToolContext,
    action: str,
    key: str = "",
    value: str = "",
) -> dict:
    """Remember, forget, or list persistent user facts in Hero's SQLite memory."""
    memory = getattr(context, "memory", None)
    if memory is None:
        return _failure("Persistent memory store is not attached.")

    act = (action or "").strip().lower()
    if act == "list":
        facts = memory.get_facts()
        if not facts:
            return {"action": "list", "facts": {}, "verified": True, "final_reply": "No saved facts yet."}
        lines = [f"- {k}: {v}" for k, v in sorted(facts.items())]
        return {
            "action": "list",
            "facts": facts,
            "verified": True,
            "final_reply": "Saved facts:\n" + "\n".join(lines),
        }

    clean_key = key.strip()[:120]
    if not clean_key:
        return _failure("Provide a non-empty fact key.")

    if act == "remember":
        clean_val = value.strip()[:1000]
        if not clean_val:
            return _failure("Provide a non-empty value to remember.")
        memory.remember_fact(clean_key, clean_val)
        return {
            "action": "remember",
            "key": clean_key,
            "value": clean_val,
            "verified": True,
            "final_reply": f"Remembered {clean_key}: {clean_val}",
        }

    if act == "forget":
        removed = False
        if hasattr(memory, "forget_fact"):
            removed = bool(memory.forget_fact(clean_key))
        return {
            "action": "forget",
            "key": clean_key,
            "removed": removed,
            "verified": True,
            "final_reply": f"Forgot '{clean_key}'." if removed else f"No saved fact named '{clean_key}'.",
        }

    return _failure("Unsupported memory_fact action. Use 'remember', 'forget', or 'list'.")


def _safe_filename(title: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", title.strip()).strip("._-")
    return (cleaned or "hero_report")[:80]


def _default_reports_dir() -> Path:
    docs = Path.home() / "Documents" / "Hero Reports"
    docs.mkdir(parents=True, exist_ok=True)
    return docs


def _write_pdf_via_pillow(path: Path, title: str, content: str) -> None:
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1240, 1754  # 150 DPI A4
    margin_x, margin_y = 80, 90
    line_h = 34
    font_title = ImageFont.load_default(size=28)
    font_body = ImageFont.load_default(size=20)

    wrapped: list[str] = []
    for raw_line in content.splitlines() or [""]:
        if not raw_line.strip():
            wrapped.append("")
            continue
        words = raw_line.split(" ")
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip()
            if len(cand) <= 82:
                cur = cand
            else:
                if cur:
                    wrapped.append(cur)
                cur = w
        if cur:
            wrapped.append(cur)

    pages: list[Image.Image] = []
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    y = margin_y
    draw.text((margin_x, y), title[:80], fill=(20, 24, 34), font=font_title)
    y += 54
    draw.line([(margin_x, y), (width - margin_x, y)], fill=(180, 190, 205), width=2)
    y += 24

    for ln in wrapped:
        if y + line_h > height - margin_y:
            pages.append(img)
            img = Image.new("RGB", (width, height), "white")
            draw = ImageDraw.Draw(img)
            y = margin_y
        draw.text((margin_x, y), ln, fill=(35, 40, 50), font=font_body)
        y += line_h
    pages.append(img)

    pages[0].save(
        str(path),
        "PDF",
        resolution=150.0,
        save_all=len(pages) > 1,
        append_images=pages[1:],
    )


def _create_document_sync(title: str, content: str, fmt: str, folder: str) -> dict:
    fmt_clean = fmt.strip().lower().lstrip(".")
    if fmt_clean not in {"md", "txt", "csv", "html", "pdf"}:
        return _failure("Unsupported format. Use 'md', 'txt', 'csv', 'html', or 'pdf'.")

    if folder.strip():
        target_dir = Path(folder).expanduser().resolve()
        home_dir = Path.home().resolve()
        if not target_dir.is_dir():
            return _failure("Target folder does not exist.")
        if home_dir not in target_dir.parents and target_dir != home_dir:
            return _failure("Target folder must be inside your user home directory.")
    else:
        target_dir = _default_reports_dir()

    stem = _safe_filename(title)
    dest = target_dir / f"{stem}.{fmt_clean}"
    counter = 1
    while dest.exists():
        dest = target_dir / f"{stem}_{counter}.{fmt_clean}"
        counter += 1

    if fmt_clean == "pdf":
        _write_pdf_via_pillow(dest, title, content)
    elif fmt_clean == "html":
        escaped_title = html.escape(title)
        escaped_body = html.escape(content).replace("\n", "<br>\n")
        doc = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{escaped_title}</title>"
            "<style>body{font-family:Segoe UI,sans-serif;max-width:820px;margin:40px auto;line-height:1.6;color:#1e293b;padding:0 20px;}</style>"
            f"</head><body><h1>{escaped_title}</h1><div>{escaped_body}</div></body></html>"
        )
        dest.write_text(doc, encoding="utf-8")
    elif fmt_clean == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        for line in content.splitlines():
            if not line.strip():
                continue
            cells = [c.strip() for c in (line.split("|") if "|" in line else line.split(","))]
            writer.writerow(cells)
        dest.write_text(buf.getvalue(), encoding="utf-8")
    elif fmt_clean == "md":
        body = content if content.lstrip().startswith("#") else f"# {title}\n\n{content}"
        dest.write_text(body, encoding="utf-8")
    else:
        dest.write_text(f"{title}\n{'=' * len(title)}\n\n{content}", encoding="utf-8")

    return {
        "path": str(dest),
        "format": fmt_clean,
        "size_bytes": dest.stat().st_size,
        "verified": True,
        "final_reply": f"Created {fmt_clean.upper()} document at {dest}",
    }


async def create_document(
    context: ToolContext,
    title: str,
    content: str,
    format: str = "md",
    folder: str = "",
) -> dict:
    """Create a Markdown, text, CSV, HTML, or PDF document under Documents\\Hero Reports."""
    if not title.strip() or not content.strip():
        return _failure("Both title and content are required.")
    return await asyncio.to_thread(_create_document_sync, title, content, format, folder)


def cancel_all_timers() -> int:
    """Cancel all active countdown timers on application shutdown."""
    cancelled = 0
    for item in list(_ACTIVE_TIMERS.values()):
        task = item.get("task")
        if task is not None and not task.done():
            task.cancel()
            cancelled += 1
    _ACTIVE_TIMERS.clear()
    return cancelled


def active_timers_snapshot() -> list[dict]:
    """Return sorted active countdown timers with remaining seconds."""
    now = time.monotonic()
    active: list[dict] = []
    for tid, info in list(_ACTIVE_TIMERS.items()):
        task = info.get("task")
        if task is None or task.done():
            _ACTIVE_TIMERS.pop(tid, None)
            continue
        rem = max(0, int(round(info["end_at"] - now)))
        active.append({"id": tid, "label": info["label"], "remaining_seconds": rem})
    active.sort(key=lambda t: t["remaining_seconds"])
    return active


async def timer_reminder(
    context: ToolContext,
    action: str = "set",
    seconds: int = 0,
    minutes: float = 0.0,
    label: str = "Timer",
    timer_id: str = "",
) -> dict:
    """Set, list, or cancel non-blocking countdown timers/reminders."""
    global _TIMER_COUNTER
    act = (action or "set").strip().lower()

    if act == "list":
        now = time.monotonic()
        active = []
        for tid, info in list(_ACTIVE_TIMERS.items()):
            task = info.get("task")
            if task is None or task.done():
                _ACTIVE_TIMERS.pop(tid, None)
                continue
            rem = max(0, int(round(info["end_at"] - now)))
            active.append({"id": tid, "label": info["label"], "remaining_seconds": rem})
        if not active:
            return {"action": "list", "timers": [], "verified": True, "final_reply": "No active timers."}
        lines = [f"- {t['id']}: {t['label']} ({t['remaining_seconds']}s left)" for t in active]
        return {
            "action": "list",
            "timers": active,
            "verified": True,
            "final_reply": "Active timers:\n" + "\n".join(lines),
        }

    if act == "cancel":
        if not timer_id.strip():
            count = cancel_all_timers()
            return {"action": "cancel", "cancelled": count, "verified": True, "final_reply": f"Cancelled {count} timer(s)."}
        info = _ACTIVE_TIMERS.pop(timer_id.strip(), None)
        if not info:
            return _failure(f"Timer '{timer_id}' was not found.")
        task = info.get("task")
        if task and not task.done():
            task.cancel()
        return {"action": "cancel", "id": timer_id, "verified": True, "final_reply": f"Cancelled timer '{info['label']}'."}

    if act != "set":
        return _failure("Unsupported timer action. Use 'set', 'list', or 'cancel'.")

    total_sec = int(round(max(0, seconds) + max(0.0, minutes) * 60.0))
    if total_sec <= 0 or total_sec > 86400:
        return _failure("Timer duration must be between 1 second and 24 hours.")

    _TIMER_COUNTER += 1
    tid = f"timer-{_TIMER_COUNTER}"
    clean_label = (label or "Timer").strip()[:80]
    notify = getattr(context, "notify", None)

    async def _run_timer() -> None:
        try:
            await asyncio.sleep(total_sec)
            _ACTIVE_TIMERS.pop(tid, None)
            if notify is not None:
                notify("Hero Reminder", f"{clean_label} ({total_sec}s elapsed)")
        except asyncio.CancelledError:
            _ACTIVE_TIMERS.pop(tid, None)

    task = asyncio.create_task(_run_timer(), name=f"hero-{tid}")
    _ACTIVE_TIMERS[tid] = {
        "task": task,
        "label": clean_label,
        "end_at": time.monotonic() + total_sec,
    }
    human = f"{total_sec // 60}m {total_sec % 60}s" if total_sec >= 60 else f"{total_sec}s"
    return {
        "action": "set",
        "id": tid,
        "label": clean_label,
        "seconds": total_sec,
        "verified": True,
        "final_reply": f"Timer '{clean_label}' set for {human} ({tid}).",
    }


def _clean_ram_sync() -> dict:
    before = psutil.virtual_memory()
    gc.collect()
    trimmed = 0

    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        psapi = None
        try:
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
            psapi.EmptyWorkingSet.restype = wintypes.BOOL
        except Exception:
            psapi = None

        empty_fn = getattr(psapi, "EmptyWorkingSet", None) if psapi else None
        if empty_fn is None and hasattr(kernel32, "K32EmptyWorkingSet"):
            kernel32.K32EmptyWorkingSet.argtypes = [wintypes.HANDLE]
            kernel32.K32EmptyWorkingSet.restype = wintypes.BOOL
            empty_fn = kernel32.K32EmptyWorkingSet

        self_pid = os.getpid()
        if empty_fn is not None:
            for proc in psutil.process_iter(["pid", "ppid"]):
                try:
                    pid = proc.info["pid"]
                    ppid = proc.info.get("ppid")
                    if pid <= 4 or pid == self_pid or ppid == self_pid:
                        continue
                    handle = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_QUERY_INFORMATION, False, pid)
                    if handle:
                        try:
                            if empty_fn(handle):
                                trimmed += 1
                        finally:
                            kernel32.CloseHandle(handle)
                except (psutil.NoSuchProcess, psutil.AccessDenied, PermissionError):
                    continue
                except Exception:
                    continue

    after = psutil.virtual_memory()
    freed_mb = round(max(0.0, (after.available - before.available) / (1024 * 1024)), 1)
    return {
        "action": "clean_ram",
        "trimmed_processes": trimmed,
        "freed_mb": freed_mb,
        "before_percent": before.percent,
        "after_percent": after.percent,
        "available_gb": round(after.available / (1024 ** 3), 2),
        "verified": True,
        "final_reply": (
            f"RAM optimized across {trimmed} background processes: "
            f"{before.percent:.1f}% -> {after.percent:.1f}% "
            f"({freed_mb} MB freed, {round(after.available / (1024 ** 3), 2)} GB available)."
        ),
    }


def _system_status_sync() -> dict:
    mem = psutil.virtual_memory()
    top = []
    for proc in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            rss_mb = proc.info["memory_info"].rss / (1024 * 1024)
            top.append((rss_mb, proc.info["name"] or str(proc.info["pid"])))
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, TypeError):
            continue
    top.sort(reverse=True)
    top_str = ", ".join(f"{name} ({mb:.0f} MB)" for mb, name in top[:5])

    temp_dir = Path(tempfile.gettempdir())
    temp_mb = 0.0
    try:
        temp_bytes = sum(
            entry.stat().st_size
            for entry in temp_dir.iterdir()
            if entry.is_file()
        )
        temp_mb = round(temp_bytes / (1024 * 1024), 1)
    except OSError:
        pass

    return {
        "action": "status",
        "ram_percent": mem.percent,
        "available_gb": round(mem.available / (1024 ** 3), 2),
        "total_gb": round(mem.total / (1024 ** 3), 2),
        "temp_top_level_mb": temp_mb,
        "top_processes": [{"name": n, "rss_mb": round(m, 1)} for m, n in top[:5]],
        "verified": True,
        "final_reply": (
            f"RAM: {mem.percent:.1f}% used ({round(mem.available / (1024 ** 3), 2)} / "
            f"{round(mem.total / (1024 ** 3), 2)} GB free). Top processes: {top_str}. "
            f"Temp root files: {temp_mb} MB."
        ),
    }


async def optimize_system(context: ToolContext, action: str = "status") -> dict:
    """Inspect RAM/temp usage or safely trim idle external working sets on Windows."""
    act = (action or "status").strip().lower()
    if act == "status":
        return await asyncio.to_thread(_system_status_sync)
    if act == "clean_ram":
        return await asyncio.to_thread(_clean_ram_sync)
    return _failure("Unsupported optimize_system action. Use 'status' or 'clean_ram'.")


class _DuckDuckGoLiteParser(HTMLParser):
    """Parse search result links and snippets from DuckDuckGo Lite HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._cur_href = ""
        self._cur_title: list[str] = []
        self._cur_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        attr_map = dict(attrs)
        cls = (attr_map.get("class") or "").lower()
        if tag.lower() == "a" and "result-link" in cls:
            self._in_link = True
            self._cur_href = attr_map.get("href") or ""
            self._cur_title = []
        elif tag.lower() == "td" and "result-snippet" in cls:
            self._in_snippet = True
            self._cur_snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._in_link:
            self._in_link = False
            title = re.sub(r"\s+", " ", "".join(self._cur_title)).strip()
            url = self._unwrap_url(self._cur_href)
            if title and url:
                self.results.append({"title": title, "url": url, "snippet": ""})
        elif tag.lower() == "td" and self._in_snippet:
            self._in_snippet = False
            snippet = re.sub(r"\s+", " ", "".join(self._cur_snippet)).strip()
            if self.results and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snippet

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)

    @staticmethod
    def _unwrap_url(raw_href: str) -> str:
        href = raw_href.strip()
        if href.startswith("//"):
            href = "https:" + href
        parsed = urlsplit(href)
        if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
            qs = parse_qs(parsed.query)
            if qs.get("uddg"):
                return unquote(qs["uddg"][0])
        return href if parsed.scheme in {"http", "https"} else ""


def _web_research_sync(query: str, max_results: int) -> dict:
    q = query.strip()
    if not q:
        return _failure("Provide a non-empty search query.")
    url = f"https://lite.duckduckgo.com/lite/?q={quote_plus(q)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HeroAssistant/1.0",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            raw = resp.read(_MAX_FETCH_BYTES).decode("utf-8", errors="replace")
    except Exception as exc:
        return _failure(f"Web research failed: {exc}")

    parser = _DuckDuckGoLiteParser()
    parser.feed(raw)
    parser.close()
    items = parser.results[:max_results]
    if not items:
        return {
            "query": q,
            "results": [],
            "verified": True,
            "final_reply": f"No live web snippets matched '{q}'.",
        }
    lines = [
        f"{idx}. {item['title']} ({item['url']})"
        + (f" — {item['snippet']}" if item.get("snippet") else "")
        for idx, item in enumerate(items, 1)
    ]
    return {
        "query": q,
        "results": items,
        "verified": True,
        "final_reply": f"Live search results for '{q}':\n" + "\n".join(lines),
    }


async def web_research(context: ToolContext, query: str, max_results: int = 5) -> dict:
    """Search the web and return live result titles, URLs, and snippets directly in chat."""
    clamped = max(1, min(int(max_results), 8))
    return await asyncio.to_thread(_web_research_sync, query, clamped)


_WMO_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing rime fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
    71: "Slight snow", 73: "Moderate snow", 75: "Heavy snow",
    80: "Rain showers", 81: "Moderate rain showers", 82: "Violent rain showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Severe thunderstorm with hail",
}


def _http_json(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "HeroAssistant/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(512_000).decode("utf-8", errors="replace"))


def _get_weather_sync(location: str) -> dict:
    city = location.strip()
    if not city:
        return _failure("Specify a city or location (e.g. 'Chennai' or 'London').")
    try:
        geo = _http_json(
            f"https://geocoding-api.open-meteo.com/v1/search?name={quote_plus(city)}&count=1&language=en&format=json"
        )
        places = geo.get("results") or []
        if not places:
            return _failure(f"Could not find location '{city}'.")
        place = places[0]
        lat, lon = place["latitude"], place["longitude"]
        label = ", ".join(p for p in (place.get("name"), place.get("admin1"), place.get("country")) if p)
        forecast = _http_json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
            "&daily=weather_code,temperature_2m_max,temperature_2m_min"
            "&timezone=auto&forecast_days=3"
        )
    except Exception as exc:
        return _failure(f"Weather lookup failed: {exc}")

    cur = forecast.get("current") or {}
    daily = forecast.get("daily") or {}
    cond = _WMO_CODES.get(cur.get("weather_code"), "Unknown conditions")
    temp = cur.get("temperature_2m")
    feels = cur.get("apparent_temperature")
    hum = cur.get("relative_humidity_2m")
    wind = cur.get("wind_speed_10m")

    days = []
    dates = daily.get("time") or []
    tmax = daily.get("temperature_2m_max") or []
    tmin = daily.get("temperature_2m_min") or []
    wcodes = daily.get("weather_code") or []
    for d, hi, lo, wc in zip(dates, tmax, tmin, wcodes):
        days.append(f"{d}: {_WMO_CODES.get(wc, 'Conditions')} ({lo}°C–{hi}°C)")

    reply = (
        f"Weather in {label}: {cond}, {temp}°C (feels like {feels}°C), "
        f"humidity {hum}%, wind {wind} km/h."
        + ("\nForecast: " + " | ".join(days) if days else "")
    )
    return {
        "location": label,
        "condition": cond,
        "temperature_c": temp,
        "feels_like_c": feels,
        "humidity_percent": hum,
        "wind_kmh": wind,
        "forecast": days,
        "verified": True,
        "final_reply": reply,
    }


async def get_weather(context: ToolContext, location: str = "") -> dict:
    """Fetch live weather conditions and 3-day forecast for a city."""
    target = location.strip()
    if not target and getattr(context, "memory", None) is not None:
        target = str(context.memory.get_facts().get("location", "")).strip()
    return await asyncio.to_thread(_get_weather_sync, target)


def _network_diagnostics_sync() -> dict:
    ips: list[str] = []
    for iface, addrs in psutil.net_if_addrs().items():
        for addr in addrs:
            if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                ips.append(f"{iface}: {addr.address}")

    dns_ms: float | None = None
    tcp_ms: float | None = None
    online = False
    try:
        t0 = time.perf_counter()
        socket.getaddrinfo("www.google.com", 443, type=socket.SOCK_STREAM)
        dns_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    except OSError:
        pass
    try:
        t1 = time.perf_counter()
        with socket.create_connection(("1.1.1.1", 443), timeout=3.0):
            tcp_ms = round((time.perf_counter() - t1) * 1000.0, 1)
            online = True
    except OSError:
        pass

    io_c = psutil.net_io_counters()
    sent_mb = round(io_c.bytes_sent / (1024 * 1024), 1)
    recv_mb = round(io_c.bytes_recv / (1024 * 1024), 1)
    status_str = "Online" if online else "Offline"
    lat_str = f"TCP {tcp_ms} ms, DNS {dns_ms} ms" if online else "Unreachable"
    return {
        "online": online,
        "tcp_latency_ms": tcp_ms,
        "dns_lookup_ms": dns_ms,
        "local_ipv4": ips[:4],
        "sent_mb": sent_mb,
        "recv_mb": recv_mb,
        "verified": True,
        "final_reply": (
            f"Network: {status_str} ({lat_str}). "
            f"Interfaces: {', '.join(ips[:3]) or 'none'}. "
            f"Session traffic: {recv_mb} MB down / {sent_mb} MB up."
        ),
    }


async def network_diagnostics(context: ToolContext) -> dict:
    """Measure internet reachability, DNS/TCP latency, active IPv4 interfaces, and traffic."""
    return await asyncio.to_thread(_network_diagnostics_sync)


_ORGANIZE_CATEGORIES = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico", ".heic"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".ppt", ".pptx", ".xls", ".xlsx", ".csv"},
    "Videos": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv"},
    "Music": {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".yml", ".xml", ".sql", ".ps1", ".sh"},
    "Exes": {".exe", ".msi", ".msix"},
}


def _resolve_organize_dir(target: str) -> Path | None:
    low = (target or "downloads").strip().lower()
    if low == "downloads":
        p = Path.home() / "Downloads"
        return p if p.is_dir() else None
    if low == "desktop":
        for cand in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
            if cand.is_dir():
                return cand
        return None
    return None


def _undo_manifest_path() -> Path:
    from core.config_manager import DATA_DIR

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR / "organize_undo.json"


def _plan_organize(folder: Path) -> list[tuple[Path, Path, str]]:
    ext_map = {ext: cat for cat, exts in _ORGANIZE_CATEGORIES.items() for ext in exts}
    plan: list[tuple[Path, Path, str]] = []
    for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        if ext in {".lnk", ".url", ".ini", ".tmp", ".crdownload", ".part"} or entry.name.startswith("."):
            continue
        category = ext_map.get(ext, "Other")
        dest_dir = folder / category
        dest = dest_dir / entry.name
        plan.append((entry, dest, category))
    return plan


def _execute_organize_sync(plan: list[tuple[Path, Path, str]]) -> dict:
    moved_records: list[dict[str, str]] = []
    for src, dest, _cat in plan:
        dest.parent.mkdir(parents=True, exist_ok=True)
        final_dest = dest
        counter = 1
        while final_dest.exists():
            final_dest = dest.with_name(f"{dest.stem}_{counter}{dest.suffix}")
            counter += 1
        shutil.move(str(src), str(final_dest))
        moved_records.append({"from": str(src), "to": str(final_dest)})

    _undo_manifest_path().write_text(json.dumps(moved_records, indent=2), encoding="utf-8")
    return {
        "action": "organize",
        "moved_count": len(moved_records),
        "verified": True,
        "final_reply": f"Organized {len(moved_records)} file(s). Say 'undo organize' if you want to restore them.",
    }


def _undo_organize_sync() -> dict:
    manifest = _undo_manifest_path()
    if not manifest.exists():
        return _failure("No recent folder organization undo log was found.")
    try:
        records = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception as exc:
        return _failure(f"Could not read undo log: {exc}")

    restored = 0
    remaining: list[dict[str, str]] = []
    for item in records:
        src = Path(item["to"])
        dst = Path(item["from"])
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            restored += 1
        elif src.exists():
            remaining.append(item)

    if remaining:
        manifest.write_text(json.dumps(remaining, indent=2), encoding="utf-8")
    else:
        manifest.unlink(missing_ok=True)

    return {
        "action": "undo",
        "restored_count": restored,
        "skipped_count": len(remaining),
        "verified": True,
        "final_reply": f"Restored {restored} file(s) to their original locations."
        + (f" Skipped {len(remaining)} collision(s)." if remaining else ""),
    }


async def organize_folder(
    context: ToolContext,
    action: str = "preview",
    target: str = "downloads",
) -> dict:
    """Preview, safely execute (with confirmation), or undo file organization in Downloads/Desktop."""
    act = (action or "preview").strip().lower()
    if act == "undo":
        return await asyncio.to_thread(_undo_organize_sync)

    folder = _resolve_organize_dir(target)
    if folder is None:
        return _failure("Supported targets are 'downloads' and 'desktop'.")

    plan = await asyncio.to_thread(_plan_organize, folder)
    if not plan:
        return {
            "action": act,
            "target": str(folder),
            "count": 0,
            "verified": True,
            "final_reply": f"No loose files to organize in {folder}.",
        }

    counts: dict[str, int] = {}
    for _, _, cat in plan:
        counts[cat] = counts.get(cat, 0) + 1
    summary = ", ".join(f"{cat}: {n}" for cat, n in sorted(counts.items()))

    if act == "preview":
        return {
            "action": "preview",
            "target": str(folder),
            "count": len(plan),
            "categories": counts,
            "verified": True,
            "final_reply": f"Preview for {folder} ({len(plan)} files): {summary}.",
        }

    if act == "organize":
        if safety_guards_enabled(context):
            approved = await context.ask_confirmation(
                "Confirm folder organization",
                f"Hero wants to organize {len(plan)} file(s) in:\n{folder}\n\nBreakdown: {summary}\n\nProceed?",
            )
            if not approved:
                return _failure("Folder organization cancelled by user.", declined=True)
        return await asyncio.to_thread(_execute_organize_sync, plan)

    return _failure("Unsupported action. Use 'preview', 'organize', or 'undo'.")


async def voice_control(context: ToolContext, action: str = "status") -> dict:
    """Enable/disable spoken replies, stop current speech, adjust rate, or repeat last reply."""
    handler = getattr(context, "voice_control", None)
    if handler is None:
        return _failure("Voice controller is not attached.")
    act = (action or "status").strip().lower()
    if act not in {"enable", "disable", "stop", "faster", "slower", "normal", "repeat", "status"}:
        return _failure("Unsupported voice_control action.")
    result = handler(act)
    if asyncio.iscoroutine(result):
        result = await result
    return result


async def quick_notes(
    context: ToolContext,
    action: str = "list",
    text: str = "",
    kind: str = "note",
    item: str = "",
) -> dict:
    """Save, list, complete, or delete quick notes and to-do tasks in local memory."""
    memory = getattr(context, "memory", None)
    if memory is None:
        return _failure("Local notes store is unavailable.")
    act = (action or "list").strip().lower()

    if act == "add":
        clean = (text or "").strip()
        if not clean:
            return _failure("Specify the note or task text to save.")
        note = memory.add_note(clean, kind="todo" if kind == "todo" else "note")
        if not note:
            return _failure("Could not save note.")
        label = "to-do" if note["kind"] == "todo" else "note"
        return {
            "action": "add",
            "note": note,
            "verified": True,
            "final_reply": f"Saved {label} #{note['id']}: {note['text']}",
        }

    if act == "done":
        target = (item or text or "").strip()
        updated = memory.mark_note_done(target)
        if updated is None:
            return _failure(f"No open note or task matched '{target}'.")
        return {
            "action": "done",
            "note": updated,
            "verified": True,
            "final_reply": f"Completed #{updated['id']}: {updated['text']}",
        }

    if act == "delete":
        target = (item or text or "").strip()
        if memory.delete_note(target):
            return {
                "action": "delete",
                "verified": True,
                "final_reply": f"Deleted note/task matching '{target}'.",
            }
        return _failure(f"No note or task matched '{target}'.")

    if act == "clear_done":
        removed = memory.clear_done_notes()
        return {
            "action": "clear_done",
            "removed": removed,
            "verified": True,
            "final_reply": f"Cleared {removed} completed task(s).",
        }

    notes = memory.list_notes(include_done=True)
    if not notes:
        return {"action": "list", "notes": [], "verified": True, "final_reply": "No saved notes or tasks yet."}
    lines = []
    for n in notes[:20]:
        box = "[x]" if n["done"] else ("[ ]" if n["kind"] == "todo" else "•")
        lines.append(f"#{n['id']} {box} {n['text']}")
    return {
        "action": "list",
        "count": len(notes),
        "notes": notes,
        "verified": True,
        "final_reply": "Saved notes & tasks:\n" + "\n".join(lines),
    }


_PROTECTED_PROCESSES = frozenset({
    "system", "idle", "system idle process", "registry", "memory compression",
    "csrss.exe", "wininit.exe", "lsass.exe", "smss.exe", "services.exe",
    "svchost.exe", "winlogon.exe", "dwm.exe", "explorer.exe", "audiodg.exe",
})


def _scan_processes_sync(filter_name: str = "") -> list[dict]:
    import psutil

    needle = filter_name.strip().lower()
    rows: list[dict] = []
    for proc in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            name = proc.info.get("name") or ""
            if needle and needle not in name.lower():
                continue
            rss_mb = round((proc.info["memory_info"].rss if proc.info.get("memory_info") else 0) / 1048576, 1)
            rows.append({"pid": proc.pid, "name": name, "ram_mb": rss_mb})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    rows.sort(key=lambda r: r["ram_mb"], reverse=True)
    return rows


async def manage_process(context: ToolContext, action: str = "list", target: str = "") -> dict:
    """List top RAM processes, search processes by name, or terminate a non-system process with confirmation."""
    act = (action or "list").strip().lower()
    if act == "list":
        rows = await asyncio.to_thread(_scan_processes_sync, "")
        top = rows[:10]
        summary = ", ".join(f"{r['name']} ({r['ram_mb']:.0f} MB, PID {r['pid']})" for r in top[:6])
        return {
            "action": "list",
            "processes": top,
            "verified": True,
            "final_reply": f"Top running processes by RAM: {summary}.",
        }

    needle = (target or "").strip()
    if not needle:
        return _failure("Specify a process or app name (e.g. 'notepad' or 'chrome').")

    matches = await asyncio.to_thread(_scan_processes_sync, needle)
    if act == "find":
        if not matches:
            return {"action": "find", "matches": [], "verified": True, "final_reply": f"No running process matched '{needle}'."}
        summary = ", ".join(f"{r['name']} (PID {r['pid']}, {r['ram_mb']:.0f} MB)" for r in matches[:8])
        return {"action": "find", "matches": matches[:15], "verified": True, "final_reply": f"Found {len(matches)} process(es): {summary}."}

    if act in {"kill", "restart"}:
        if not matches:
            return _failure(f"No running process matched '{needle}'.")
        own_pid = os.getpid()
        guards = safety_guards_enabled(context)
        safe_targets = [
            r for r in matches
            if r["pid"] != own_pid and (not guards or r["name"].lower() not in _PROTECTED_PROCESSES)
        ]
        if not safe_targets:
            return _failure(f"Refused to terminate protected system or Hero process '{needle}'.")
        if guards:
            preview = ", ".join(f"{r['name']} (PID {r['pid']})" for r in safe_targets[:5])
            verb = "Restart" if act == "restart" else "Terminate"
            approved = await context.ask_confirmation(
                f"Confirm Process {verb}",
                f"{verb} {len(safe_targets)} matching process(es)?\n\n{preview}",
            )
            if not approved:
                return _failure(f"Process {act} cancelled by user.", declined=True)

        def _kill_and_collect_sync() -> tuple[int, list[str]]:
            import psutil

            ended = 0
            exes: list[str] = []
            for item in safe_targets:
                try:
                    p = psutil.Process(item["pid"])
                    try:
                        exe = p.exe()
                        if exe and exe not in exes:
                            exes.append(exe)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    p.terminate()
                    ended += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            return ended, exes

        ended, exes = await asyncio.to_thread(_kill_and_collect_sync)
        if act == "restart":
            await asyncio.sleep(0.4)
            restarted: list[str] = []
            targets_to_start = exes or (["explorer.exe"] if "explorer" in needle.lower() else [])
            for exe in targets_to_start[:3]:
                try:
                    await asyncio.to_thread(os.startfile, exe)
                    restarted.append(Path(exe).name)
                except OSError:
                    pass
            return {
                "action": "restart",
                "terminated_count": ended,
                "restarted": restarted,
                "verified": bool(restarted),
                "final_reply": f"Restarted {', '.join(restarted) or needle} (stopped {ended} process(es)).",
            }
        return {
            "action": "kill",
            "terminated_count": ended,
            "verified": True,
            "final_reply": f"Sent terminate to {ended} process(es) matching '{needle}'.",
        }

    return _failure("Unsupported manage_process action. Use 'list', 'find', 'kill', or 'restart'.")


async def hero_ui(context: ToolContext, action: str = "history") -> dict:
    """Open Hero's own built-in panels ('history', 'settings', 'explain_screen', 'export_chat', 'chat', or 'quit')."""
    handler = getattr(context, "ui_control", None)
    if handler is None:
        return _failure("Hero UI controller is not attached.")
    act = (action or "history").strip().lower()
    if act not in {"history", "settings", "explain_screen", "export_chat", "chat", "quit"}:
        return _failure("Unsupported hero_ui action. Use 'history', 'settings', 'explain_screen', 'export_chat', 'chat', or 'quit'.")
    if act == "explain_screen":
        features = getattr(context, "features", None)
        if features is not None and not getattr(features, "snip_explain", True):
            return _failure("Snip & Explain is disabled in Settings -> Features.")
    result = handler(act)
    if asyncio.iscoroutine(result):
        result = await result
    return result


async def macro_action(
    context: ToolContext, action: str = "list", trigger: str = "", command: str = ""
) -> dict:
    """Add, list, or delete custom user command macros."""
    features = getattr(context, "features", None)
    if features is not None and not getattr(features, "custom_macros", True):
        return _failure("Custom Command Macros are disabled in Settings -> Features.")
    memory = getattr(context, "memory", None)
    if memory is None:
        return _failure("Macro storage is unavailable.")
    act = (action or "list").strip().lower()
    if act == "add":
        if not trigger.strip() or not command.strip():
            return _failure("Provide both a trigger phrase and target command.")
        if not memory.save_macro(trigger, command):
            return _failure("Could not save custom macro.")
        return {
            "action": "add",
            "trigger": trigger.strip().lower(),
            "command": command.strip(),
            "verified": True,
            "final_reply": f"Saved macro '{trigger.strip().lower()}' -> '{command.strip()}'.",
        }
    if act == "delete":
        removed = memory.delete_macro(trigger)
        return {
            "action": "delete",
            "removed": removed,
            "verified": True,
            "final_reply": f"Deleted macro '{trigger}'." if removed else f"No macro named '{trigger}'.",
        }
    macros = memory.list_macros()
    if not macros:
        return {"action": "list", "macros": {}, "verified": True, "final_reply": "No custom macros saved yet."}
    lines = [f"- **{k}** -> `{v}`" for k, v in macros.items()]
    return {"action": "list", "macros": macros, "verified": True, "final_reply": "Custom macros:\n" + "\n".join(lines)}


def _list_com_ports_sync() -> list[dict]:
    ports: list[dict] = []
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                idx = 0
                while True:
                    try:
                        dev_name, port_name, _ = winreg.EnumValue(key, idx)
                        ports.append({"port": str(port_name), "device": str(dev_name)})
                        idx += 1
                    except OSError:
                        break
        except OSError:
            pass
    return ports


def _read_serial_sync(port: str, baud: int = 9600) -> dict:
    clean_port = (port or "").strip().upper()
    if not re.fullmatch(r"COM\d{1,3}", clean_port):
        return _failure("Specify a valid Windows COM port like COM3 or COM4.")
    if os.name != "nt":
        return _failure("Serial port capture is only supported on Windows.")

    class _DCB(ctypes.Structure):
        _fields_ = [
            ("DCBlength", wintypes.DWORD),
            ("BaudRate", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("wReserved", wintypes.WORD),
            ("XonLim", wintypes.WORD),
            ("XoffLim", wintypes.WORD),
            ("ByteSize", wintypes.BYTE),
            ("Parity", wintypes.BYTE),
            ("StopBits", wintypes.BYTE),
            ("XonChar", ctypes.c_char),
            ("XoffChar", ctypes.c_char),
            ("ErrorChar", ctypes.c_char),
            ("EofChar", ctypes.c_char),
            ("EvtChar", ctypes.c_char),
            ("wReserved1", wintypes.WORD),
        ]

    class _COMMTIMEOUTS(ctypes.Structure):
        _fields_ = [
            ("ReadIntervalTimeout", wintypes.DWORD),
            ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
            ("ReadTotalTimeoutConstant", wintypes.DWORD),
            ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
            ("WriteTotalTimeoutConstant", wintypes.DWORD),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = k32.CreateFileW(rf"\\.\{clean_port}", 0x80000000, 0, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value or handle == -1:
        err = ctypes.get_last_error()
        return _failure(f"Could not open {clean_port} (WinError {err}; check connection or close Arduino Serial Monitor).")
    try:
        dcb = _DCB()
        dcb.DCBlength = ctypes.sizeof(_DCB)
        if k32.GetCommState(handle, ctypes.byref(dcb)):
            dcb.BaudRate = max(300, int(baud or 9600))
            dcb.ByteSize = 8
            dcb.Parity = 0
            dcb.StopBits = 0
            k32.SetCommState(handle, ctypes.byref(dcb))
        timeouts = _COMMTIMEOUTS(50, 0, 1200, 0, 0)
        k32.SetCommTimeouts(handle, ctypes.byref(timeouts))
        buf = ctypes.create_string_buffer(2048)
        read_bytes = wintypes.DWORD(0)
        ok = k32.ReadFile(handle, buf, 2048, ctypes.byref(read_bytes), None)
        data = buf.raw[: read_bytes.value].decode("utf-8", errors="replace").strip() if ok else ""
    finally:
        k32.CloseHandle(handle)
    return {
        "action": "read",
        "port": clean_port,
        "baud": baud,
        "output": data,
        "verified": True,
        "final_reply": f"{clean_port} ({baud} baud) output:\n```\n{data or '(no serial data received in 1.2s)'}\n```",
    }


async def arduino_tool(
    context: ToolContext, action: str = "ports", port: str = "", baud: int = 9600
) -> dict:
    """List Arduino/USB COM ports, read brief serial output, or check arduino-cli availability."""
    features = getattr(context, "features", None)
    if features is not None and not getattr(features, "arduino_helper", True):
        return _failure("Arduino & Serial Helper is disabled in Settings -> Features.")
    act = (action or "ports").strip().lower()
    if act == "cli":
        import shutil
        cli = shutil.which("arduino-cli")
        return {
            "action": "cli",
            "available": cli is not None,
            "path": cli or "",
            "verified": True,
            "final_reply": f"arduino-cli found at {cli}." if cli else "arduino-cli is not installed on PATH.",
        }
    if act == "read":
        return await asyncio.to_thread(_read_serial_sync, port, baud)
    ports = await asyncio.to_thread(_list_com_ports_sync)
    if not ports:
        return {"action": "ports", "ports": [], "verified": True, "final_reply": "No serial/COM ports detected right now."}
    listing = ", ".join(f"{p['port']} ({p['device'].split('\\')[-1]})" for p in ports)
    return {"action": "ports", "ports": ports, "verified": True, "final_reply": f"Detected serial port(s): {listing}."}


_LENGTH_UNITS = {
    "mm": 0.001, "millimeter": 0.001, "millimeters": 0.001,
    "cm": 0.01, "centimeter": 0.01, "centimeters": 0.01,
    "m": 1.0, "meter": 1.0, "meters": 1.0,
    "km": 1000.0, "kilometer": 1000.0, "kilometers": 1000.0,
    "in": 0.0254, "inch": 0.0254, "inches": 0.0254,
    "ft": 0.3048, "foot": 0.3048, "feet": 0.3048,
    "yd": 0.9144, "yard": 0.9144, "yards": 0.9144,
    "mi": 1609.344, "mile": 1609.344, "miles": 1609.344,
}
_WEIGHT_UNITS = {
    "mg": 0.001, "g": 1.0, "gram": 1.0, "grams": 1.0,
    "kg": 1000.0, "kilogram": 1000.0, "kilograms": 1000.0,
    "oz": 28.349523125, "ounce": 28.349523125, "ounces": 28.349523125,
    "lb": 453.59237, "lbs": 453.59237, "pound": 453.59237, "pounds": 453.59237,
}
_TIME_UNITS = {
    "ms": 0.001, "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
    "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
    "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0,
    "d": 86400.0, "day": 86400.0, "days": 86400.0,
}
_DATA_UNITS = {
    "b": 1.0, "byte": 1.0, "bytes": 1.0,
    "kb": 1024.0, "mb": 1024.0 ** 2, "gb": 1024.0 ** 3, "tb": 1024.0 ** 4,
}
_SPEED_UNITS = {
    "m/s": 1.0, "mps": 1.0,
    "km/h": 1.0 / 3.6, "kmh": 1.0 / 3.6, "kph": 1.0 / 3.6,
    "mph": 0.44704,
}
_TEMP_ALIASES = {
    "c": "c", "celsius": "c", "f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k",
}


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-9 and abs(val) < 1e15:
        return f"{int(round(val)):,}" if abs(val) >= 1000 else str(int(round(val)))
    return f"{val:.6g}"


def _convert_units(val: float, src: str, dst: str) -> tuple[float, str] | None:
    s, d = src.lower(), dst.lower()
    if s in _TEMP_ALIASES and d in _TEMP_ALIASES:
        ts, td = _TEMP_ALIASES[s], _TEMP_ALIASES[d]
        c = val if ts == "c" else ((val - 32.0) * 5.0 / 9.0 if ts == "f" else val - 273.15)
        out = c if td == "c" else (c * 9.0 / 5.0 + 32.0 if td == "f" else c + 273.15)
        return out, f"°{td.upper()}"
    for table in (_LENGTH_UNITS, _WEIGHT_UNITS, _TIME_UNITS, _DATA_UNITS, _SPEED_UNITS):
        if s in table and d in table:
            return val * table[s] / table[d], dst
    return None


def _safe_eval_math(expr: str) -> float:
    import ast
    import math
    import operator

    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
    }
    funcs = {
        "sqrt": math.sqrt,
        "sin": math.sin,
        "cos": math.cos,
        "tan": math.tan,
        "log": math.log10,
        "ln": math.log,
        "abs": abs,
        "round": round,
    }
    consts = {"pi": math.pi, "e": math.e}

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id.lower() in consts:
            return consts[node.id.lower()]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            val = _eval(node.operand)
            return val if isinstance(node.op, ast.UAdd) else -val
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise ValueError("Exponent too large.")
            return float(ops[type(node.op)](left, right))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = funcs.get(node.func.id.lower())
            if fn and len(node.args) == 1 and not node.keywords:
                return float(fn(_eval(node.args[0])))
        raise ValueError("Unsupported math expression.")

    cleaned = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    tree = ast.parse(cleaned, mode="eval")
    return float(_eval(tree))


async def calculator_convert(context: ToolContext, expression: str) -> dict:
    """Evaluate arithmetic or convert units completely offline."""
    features = getattr(context, "features", None)
    if features is not None and not getattr(features, "offline_math", True):
        return _failure("Offline Math & Unit Converter is disabled in Settings -> Features.")
    raw = (expression or "").strip()
    if not raw:
        return _failure("Provide a math expression or unit conversion.")

    pct_match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*%\s*of\s*(-?\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if pct_match:
        pct, base = float(pct_match[1]), float(pct_match[2])
        ans = pct * base / 100.0
        txt = _fmt_num(ans)
        return {"expression": raw, "result": txt, "verified": True, "final_reply": f"{pct_match[1]}% of {pct_match[2]} is {txt}."}

    unit_match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*([A-Za-z/]+)\s+(?:to|in|as)\s+([A-Za-z/]+)", raw, re.IGNORECASE)
    if unit_match:
        val, src, dst = float(unit_match[1]), unit_match[2], unit_match[3]
        conv = _convert_units(val, src, dst)
        if conv is not None:
            ans, label = conv
            txt = _fmt_num(ans)
            return {
                "expression": raw,
                "result": txt,
                "unit": label,
                "verified": True,
                "final_reply": f"{unit_match[1]} {src} = {txt} {label}",
            }

    try:
        ans = _safe_eval_math(raw)
    except Exception as exc:
        return _failure(f"Could not evaluate '{raw}': {exc}")
    txt = _fmt_num(ans)
    return {"expression": raw, "result": txt, "verified": True, "final_reply": f"{raw} = {txt}"}


def _project_summary_sync(folder_str: str) -> dict:
    from collections import Counter

    raw = (folder_str or "").strip().strip('"').strip("'")
    if not raw:
        return _failure("Specify a project folder path to inspect.")
    target = Path(os.path.expandvars(raw)).expanduser()
    if not target.is_absolute():
        target = Path.home() / target
    try:
        resolved = target.resolve()
    except OSError as exc:
        return _failure(f"Invalid folder path: {exc}")
    if not resolved.exists() or not resolved.is_dir():
        return _failure(f"Folder not found: {resolved}")

    skip = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist", ".pytest_cache"}
    ext_counts: Counter[str] = Counter()
    total_files = 0
    key_files: list[str] = []
    markers = {"readme.md", "pyproject.toml", "package.json", "requirements.txt", "main.py", "cargo.toml"}
    for root, dirs, files in os.walk(resolved):
        dirs[:] = [d for d in dirs if d.lower() not in skip]
        for fname in files:
            total_files += 1
            ext = Path(fname).suffix.lower() or "(no ext)"
            ext_counts[ext] += 1
            if fname.lower() in markers and len(key_files) < 8:
                rel = Path(root, fname).relative_to(resolved)
                key_files.append(str(rel))
            if total_files >= 2500:
                break
        if total_files >= 2500:
            break

    readme_preview = ""
    for candidate in ("README.md", "readme.md", "README.txt"):
        rp = resolved / candidate
        if rp.is_file():
            try:
                readme_preview = rp.read_text(encoding="utf-8", errors="replace")[:500].strip()
            except OSError:
                pass
            break

    top_exts = ", ".join(f"{ext}: {cnt}" for ext, cnt in ext_counts.most_common(6))
    parts = [f"**{resolved.name}** — {total_files}{'+' if total_files >= 2500 else ''} files"]
    if top_exts:
        parts.append(f"Top file types: {top_exts}")
    if key_files:
        parts.append(f"Key files: {', '.join(key_files)}")
    if readme_preview:
        parts.append(f"README excerpt:\n{readme_preview}")
    return {
        "folder": str(resolved),
        "file_count": total_files,
        "top_extensions": dict(ext_counts.most_common(6)),
        "key_files": key_files,
        "verified": True,
        "final_reply": "\n".join(parts),
    }


async def project_summary(context: ToolContext, folder: str = "") -> dict:
    """Summarize a local folder's files, key manifests, and README safely."""
    return await asyncio.to_thread(_project_summary_sync, folder)


async def hero_settings(context: ToolContext, setting: str = "", value: str = "") -> dict:
    """Read or update Hero's own settings. Use dotted paths like 'voice.tts_enabled', 'ui.text_scale', 'features.live_talk'."""
    cm = getattr(context, "config_manager", None)
    if cm is None:
        return _failure("Hero config manager is not attached.")
    cfg = cm.config
    if not setting:
        return {"action": "list", "verified": True, "final_reply": "Provide a setting path and value."}
    parts = setting.strip().split(".")
    obj = cfg
    for part in parts[:-1]:
        obj = getattr(obj, part, None)
        if obj is None:
            return _failure(f"Unknown setting path: {setting}")
    field = parts[-1]
    if not hasattr(obj, field):
        return _failure(f"Unknown setting: {setting}")
    if value == "":
        return {"action": "get", "setting": setting, "value": getattr(obj, field), "verified": True, "final_reply": f"{setting} = {getattr(obj, field)}"}
    current = getattr(obj, field)
    if isinstance(current, bool):
        v_low = value.strip().lower()
        if v_low in {"toggle", "flip", "switch"}:
            val = not current
        else:
            val = v_low in {"true", "1", "yes", "on", "enable", "enabled"}
    elif isinstance(current, int):
        val = int(value)
    elif isinstance(current, float):
        val = float(value)
    else:
        val = value
    setattr(obj, field, val)
    cm.save()
    label = field.replace("_", " ").strip()
    if isinstance(val, bool):
        reply = f"Turned {'on' if val else 'off'} {label}."
    else:
        reply = f"Set {label} to {val}."
    return {"action": "set", "setting": setting, "value": val, "verified": True, "final_reply": reply}
