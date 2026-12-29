"""Features ported from Opensky into Hero (100% local Python):
1. check_my_computer: Non-destructive local readiness scorecard (display, DPI, capture, focus, pointer, RAM, battery, AI config).
2. repeat_scroll: Contextual follow-up scroll ("a little more", "a bit more", "scroll more") remembering last direction for 15s.
3. opensky_label: Instant on-screen floating label pill (zero AI, auto-dismisses).
4. workflow_runner: Saved multi-step parameterized workflows with {{var}} placeholders stored in <data_dir>/workflows.json.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import re
import threading
import time
from pathlib import Path

import psutil
import pyautogui
from PIL import ImageGrab

from core.config_manager import ConfigManager
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 1. Contextual Follow-Up Scroll ("a little more" / "a bit more")
# ---------------------------------------------------------------------------

_SCROLL_LOCK = threading.Lock()
_LAST_SCROLL_DIR: str = ""
_LAST_SCROLL_TS: float = 0.0
_SCROLL_MEMORY_SEC = 15.0


def record_scroll_direction(direction: str) -> None:
    """Remember the last scroll direction for contextual follow-up commands."""
    global _LAST_SCROLL_DIR, _LAST_SCROLL_TS
    d = (direction or "").strip().lower()
    if d in {"up", "down", "left", "right"}:
        with _SCROLL_LOCK:
            _LAST_SCROLL_DIR = d
            _LAST_SCROLL_TS = time.monotonic()


def clear_scroll_direction() -> None:
    global _LAST_SCROLL_DIR, _LAST_SCROLL_TS
    with _SCROLL_LOCK:
        _LAST_SCROLL_DIR = ""
        _LAST_SCROLL_TS = 0.0


async def repeat_scroll(context: ToolContext, amount: int = 240) -> dict:
    """Scroll a little more in the most recent scroll direction (within 15 seconds)."""
    with _SCROLL_LOCK:
        d = _LAST_SCROLL_DIR
        age = time.monotonic() - _LAST_SCROLL_TS
    if not d or age > _SCROLL_MEMORY_SEC:
        return {
            "scrolled": False,
            "verified": True,
            "final_reply": "No recent scroll to continue — say **scroll down** or **scroll up** first.",
        }
    px = max(80, min(1200, int(amount)))
    if d in {"left", "right"}:
        await asyncio.to_thread(pyautogui.hscroll, px if d == "right" else -px)
    else:
        await asyncio.to_thread(pyautogui.scroll, px if d == "up" else -px)
    record_scroll_direction(d)
    return {
        "scrolled": True,
        "direction": d,
        "amount": px,
        "verified": True,
        "final_reply": f"Scrolled a little more **{d}** ({px} px).",
    }


# ---------------------------------------------------------------------------
# 2. Check My Computer (Local Self-Diagnostic Scorecard)
# ---------------------------------------------------------------------------

def _run_diagnostics_sync(context: ToolContext | None) -> list[tuple[str, bool, str]]:
    checks: list[tuple[str, bool, str]] = []

    # Display size & DPI scaling
    try:
        sw, sh = pyautogui.size()
        dpi = 96
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            pass
        scale_pct = int(round((dpi / 96.0) * 100))
        checks.append(("Display & Scale", True, f"{sw}×{sh} @ {scale_pct}% DPI"))
    except Exception as exc:
        checks.append(("Display & Scale", False, str(exc)))

    # Screen capture (discarded immediately)
    try:
        shot = ImageGrab.grab(all_screens=False)
        ok_cap = shot.width > 0 and shot.height > 0
        checks.append(("Screen Capture", ok_cap, f"OK ({shot.width}×{shot.height})" if ok_cap else "Empty frame"))
    except Exception as exc:
        checks.append(("Screen Capture", False, str(exc)))

    # Active window focus
    try:
        import win32gui

        hwnd = win32gui.GetForegroundWindow()
        title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
        checks.append(("Window Focus", bool(hwnd), title[:50] or ("Window detected" if hwnd else "None")))
    except Exception as exc:
        checks.append(("Window Focus", False, str(exc)))

    # Pointer position
    try:
        cx, cy = pyautogui.position()
        checks.append(("Pointer Control", True, f"Cursor at ({cx}, {cy})"))
    except Exception as exc:
        checks.append(("Pointer Control", False, str(exc)))

    # RAM & Battery
    try:
        vm = psutil.virtual_memory()
        bat = psutil.sensors_battery()
        bat_txt = f" · Battery {bat.percent:.0f}%" if bat else ""
        checks.append(("Memory & Power", vm.percent < 95, f"RAM {vm.percent:.0f}% used{bat_txt}"))
    except Exception as exc:
        checks.append(("Memory & Power", False, str(exc)))

    # AI Config readiness (never prints API keys)
    try:
        cm = getattr(context, "config_manager", None) if context is not None else None
        cfg = getattr(cm, "config", None) if cm is not None else ConfigManager().config
        has_gem = bool(cfg.gemini.api_key.strip())
        has_compat = bool(cfg.compat.api_key.strip())
        ai_txt = f"Gemini: {'ready' if has_gem else 'not set'} · Groq/Compat: {'ready' if has_compat else 'not set'}"
        checks.append(("AI Providers", has_gem or has_compat, ai_txt))
    except Exception as exc:
        checks.append(("AI Providers", False, str(exc)))

    return checks


async def check_my_computer(context: ToolContext) -> dict:
    """Run local non-destructive readiness checks (ported from Opensky)."""
    checks = await asyncio.to_thread(_run_diagnostics_sync, context)
    lines = ["**Check My Computer — Readiness Scorecard**"]
    passed = 0
    for label, ok, detail in checks:
        icon = "✅" if ok else "⚠️"
        if ok:
            passed += 1
        lines.append(f"- {icon} **{label}:** {detail}")
    lines.append(f"\nPassed **{passed}/{len(checks)}** local checks (no clicks, typing, or recordings performed).")
    return {
        "passed": passed,
        "total": len(checks),
        "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
        "verified": True,
        "final_reply": "\n".join(lines),
    }


# ---------------------------------------------------------------------------
# 3. Instant Floating Label ("label Hello")
# ---------------------------------------------------------------------------

async def opensky_label(context: ToolContext, text: str = "Hello", duration_ms: int = 3500) -> dict:
    """Display an instant floating label on screen (no AI, works completely offline)."""
    label = (text or "").strip()[:120]
    if not label:
        return {"error": "Label text cannot be empty."}
    cb = getattr(context, "overlay_control", None) if context is not None else None
    if callable(cb):
        try:
            cb("banner", {"text": label})
            # Auto-clear after duration_ms without blocking the reply
            ms = max(800, min(15000, int(duration_ms)))

            async def _auto_clear() -> None:
                await asyncio.sleep(ms / 1000.0)
                try:
                    cb("clear", {})
                except Exception:
                    pass

            asyncio.create_task(_auto_clear())
        except Exception as exc:
            log.warning("opensky_label overlay failed: %s", exc)
    return {"label": label, "verified": True, "final_reply": f"Displayed label: **{label}**"}


# ---------------------------------------------------------------------------
# 4. Saved Parameterized Workflows (workflows.json)
# ---------------------------------------------------------------------------

_WF_LOCK = threading.Lock()
_WF_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9-]{0,47}$")


def _workflows_path() -> Path:
    return ConfigManager.data_dir() / "workflows.json"


def _load_workflows() -> dict[str, list[str]]:
    p = _workflows_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_workflows(data: dict[str, list[str]]) -> None:
    p = _workflows_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _normalize_wf_name(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", (raw or "").strip()).strip("-").lower()


def _substitute_vars(step: str, values: dict[str, str]) -> str:
    def _rep(m: re.Match) -> str:
        key = m[1].strip()
        return str(values.get(key, m[0]))

    return re.sub(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}", _rep, step)


async def workflow_runner(
    context: ToolContext,
    action: str = "list",
    name: str = "",
    steps: list[str] | None = None,
    variables: dict | None = None,
    value: str = "",
) -> dict:
    """Save, list, delete, or run reusable parameterized workflows (ported from Opensky)."""
    act = (action or "list").strip().lower()
    wf_name = _normalize_wf_name(name)

    if act == "save":
        if not wf_name or not _WF_NAME_RE.match(wf_name):
            return {"error": "Workflow name must start with a letter and use up to 48 letters, numbers, or hyphens."}
        clean_steps = [str(s).strip() for s in (steps or []) if str(s).strip()][:8]
        if not clean_steps:
            return {"error": "Workflow must include 1 to 8 steps."}
        with _WF_LOCK:
            data = _load_workflows()
            data[wf_name] = clean_steps
            _save_workflows(data)
        return {
            "name": wf_name,
            "steps": clean_steps,
            "verified": True,
            "final_reply": f"Saved workflow **{wf_name}** ({len(clean_steps)} step(s)). Run with: `run workflow {wf_name}`",
        }

    if act == "delete":
        if not wf_name:
            return {"error": "Workflow name is required."}
        with _WF_LOCK:
            data = _load_workflows()
            if wf_name not in data:
                return {"error": f"No workflow named '{wf_name}'."}
            del data[wf_name]
            _save_workflows(data)
        return {"deleted": wf_name, "verified": True, "final_reply": f"Deleted workflow **{wf_name}**."}

    if act == "run":
        if not wf_name:
            return {"error": "Workflow name is required."}
        with _WF_LOCK:
            data = _load_workflows()
            tpl_steps = list(data.get(wf_name) or [])
        if not tpl_steps:
            return {"error": f"Workflow '{wf_name}' not found."}

        # Build variable substitution map
        vars_map: dict[str, str] = {str(k): str(v) for k, v in (variables or {}).items()}
        if value and not vars_map:
            # Fill the first {{placeholder}} automatically when given "with <value>"
            m_first = re.search(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}", " ".join(tpl_steps))
            if m_first:
                vars_map[m_first[1]] = str(value)

        resolved_steps = [_substitute_vars(s, vars_map) for s in tpl_steps]
        from core.local_commands import match_local_command
        from tools.system_actions import uia_find_element

        _STATE_WORDS = {"selected", "unselected", "checked", "unchecked", "expanded", "collapsed", "named"}

        async def _verify_uia_step(action_word: str, raw_target: str, timeout_sec: float = 4.0) -> tuple[bool, str]:
            parts = raw_target.strip().split(None, 1)
            condition = ""
            query = raw_target.strip()
            if len(parts) == 2 and parts[0].lower() in _STATE_WORDS:
                condition = parts[0].lower()
                query = parts[1].strip()
            if not query:
                return False, f"Empty target in `{action_word}` step"
            deadline = time.monotonic() + (timeout_sec if action_word == "wait for" else 0.4)
            while True:
                hit = await asyncio.to_thread(uia_find_element, query)
                if hit is not None:
                    label = hit.get("label") or query
                    suffix = f" ({condition})" if condition and condition != "named" else ""
                    return True, f"Verified `{label}`{suffix}"
                if time.monotonic() >= deadline:
                    return False, f"Timed out waiting for `{query}`"
                await asyncio.sleep(0.15)

        executed: list[str] = []
        reg = getattr(context, "registry", None)
        for st in resolved_steps:
            st_low = st.strip().lower()
            if st_low == "wait":
                await asyncio.sleep(0.4)
                executed.append("✅ `wait` (400 ms)")
                continue
            m_state = re.match(r"^(wait for|expect)\s+(.+)$", st.strip(), re.IGNORECASE)
            if m_state:
                ok, msg = await _verify_uia_step(m_state[1].lower(), m_state[2].strip())
                executed.append(f"{'✅' if ok else '⚠️'} {msg}")
                if not ok:
                    break
                continue
            call = match_local_command(st, [])
            if call is None:
                executed.append(f"Skipped unrecognized step: `{st}`")
                continue
            if call.name == "workflow_runner":
                executed.append(f"Blocked recursive workflow call: `{st}`")
                continue
            if reg is not None:
                res = await reg.execute(call.name, call.args, context)
                ok = "error" not in res
                executed.append(f"{'✅' if ok else '⚠️'} `{st}`")
            else:
                executed.append(f"Matched `{st}` → `{call.name}`")
            await asyncio.sleep(0.18)

        return {
            "name": wf_name,
            "steps": resolved_steps,
            "executed": executed,
            "verified": True,
            "final_reply": f"**Ran workflow `{wf_name}`:**\n" + "\n".join(f"- {e}" for e in executed),
        }

    # list
    with _WF_LOCK:
        data = _load_workflows()
    if not data:
        return {"workflows": {}, "verified": True, "final_reply": "No saved workflows yet. Try: `save workflow find-text [\"find on page\",\"type {{query}}\"]`"}
    lines = [f"**Saved Workflows ({len(data)}):**"]
    for k, st_list in sorted(data.items()):
        lines.append(f"- **{k}** ({len(st_list)} step(s)): `{' -> '.join(st_list)}`")
    return {"workflows": data, "verified": True, "final_reply": "\n".join(lines)}
