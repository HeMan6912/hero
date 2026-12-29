"""AI Vision Multiclick Loop for Hero.

Takes ONE initial screenshot, sends it to AI to find & click the 1st target,
takes ONE verification screenshot after the click, and REUSES that exact
verification screenshot as the input for the AI to locate & click the next
target — repeating in a loop until every target is clicked (N+1 captures for
N clicks, zero confirmation prompts).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from typing import Any, Callable

import mss
import pyautogui
from google import genai
from google.genai import types
from PIL import Image, ImageChops

from core.config_manager import ConfigManager
from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)

_SPLIT_RE = re.compile(r"\s*(?:,|;|->|→|\||\band\s+then\b|\bthen\b|\band\b)\s*", re.IGNORECASE)
_MAX_TARGETS = 12


_ACTION_PREFIX_RE = re.compile(
    r"^(double[\s-]?click|double[\s-]?tap|triple[\s-]?click|right[\s-]?click|middle[\s-]?click|hover|click|tap)\s+(?:on\s+|at\s+)?(?:the\s+)?(.+)$",
    re.IGNORECASE,
)


def _normalize_step_action(raw: str) -> str:
    s = re.sub(r"[\s-]+", "_", (raw or "").strip().lower())
    if s in {"right_click"}:
        return "right_click"
    if s in {"double_click", "double_tap"}:
        return "double_click"
    if s in {"triple_click"}:
        return "triple_click"
    if s in {"middle_click"}:
        return "middle_click"
    if s in {"hover"}:
        return "hover"
    return "click"


def parse_multiclick_steps(raw: str | list[Any]) -> list[dict[str, str]]:
    """Parse multiclick targets into ordered ``{action, target}`` step dicts."""
    if isinstance(raw, (list, tuple)):
        out: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict):
                tgt = str(item.get("target") or item.get("object_name") or "").strip(" .!?:;'\"")
                if tgt:
                    out.append({"action": _normalize_step_action(str(item.get("action") or item.get("click_type") or "click")), "target": tgt})
            else:
                text = str(item).strip(" .!?:;'\"")
                if not text:
                    continue
                m = _ACTION_PREFIX_RE.match(text)
                if m:
                    out.append({"action": _normalize_step_action(m[1]), "target": m[2].strip(" .!?:;'\"")})
                else:
                    out.append({"action": "click", "target": text})
            if len(out) >= _MAX_TARGETS:
                break
        return out

    text = str(raw or "").strip()
    text = re.sub(r"^(?:multi[\s-]?click|click\s+all|tap\s+all)\s+", "", text, flags=re.IGNORECASE).strip()
    out = []
    for p in _SPLIT_RE.split(text):
        clean = p.strip(" .!?:;'\"")
        if not clean:
            continue
        m = _ACTION_PREFIX_RE.match(clean)
        if m:
            out.append({"action": _normalize_step_action(m[1]), "target": m[2].strip(" .!?:;'\"")})
        else:
            out.append({"action": "click", "target": clean})
        if len(out) >= _MAX_TARGETS:
            break
    return out


def parse_multiclick_targets(raw: str | list[Any]) -> list[str]:
    """Split a spoken/typed multiclick request into an ordered list of target names."""
    return [s["target"] for s in parse_multiclick_steps(raw)]


def _grab_frame_jpeg(max_dim: int = 1920, quality: int = 80) -> tuple[bytes, tuple[int, int, int, int]]:
    """Capture the virtual desktop as fast JPEG bytes plus (left, top, width, height)."""
    try:
        from tools.native_win32 import ensure_dpi_aware
        ensure_dpi_aware()
    except Exception:
        pass
    with mss.mss() as sct:
        mon = sct.monitors[0]
        bounds = (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))
        shot = sct.grab(mon)
        im = Image.frombytes("RGB", shot.size, shot.rgb)
    w, h = im.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        im = im.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality)
    return buf.getvalue(), bounds


def _frame_diff_pct(before_bytes: bytes, after_bytes: bytes) -> float:
    """Fast grayscale pixel-change percentage between two JPEG frames."""
    try:
        with Image.open(io.BytesIO(before_bytes)) as a, Image.open(io.BytesIO(after_bytes)) as b:
            ga = a.convert("L").resize((160, 90), Image.BILINEAR)
            gb = b.convert("L").resize((160, 90), Image.BILINEAR)
            diff = ImageChops.difference(ga, gb)
            pixels = list(diff.get_flattened_data()) if hasattr(diff, "get_flattened_data") else list(diff.getdata())
            if not pixels:
                return 0.0
            changed = sum(1 for v in pixels if v >= 14)
            return round((changed * 100.0) / len(pixels), 2)
    except Exception:
        return 0.0


def _norm_to_screen(x_norm: float, y_norm: float, bounds: tuple[int, int, int, int]) -> tuple[int, int]:
    left, top, width, height = bounds
    xn = max(0.0, min(1000.0, float(x_norm)))
    yn = max(0.0, min(1000.0, float(y_norm)))
    px = int(round(left + (xn / 1000.0) * max(1, width - 1)))
    py = int(round(top + (yn / 1000.0) * max(1, height - 1)))
    return px, py


def _parse_locate_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not m:
        return {"found": False, "reason": "AI did not return JSON coordinates."}
    try:
        data = json.loads(m.group(0))
    except Exception:
        return {"found": False, "reason": "AI returned invalid JSON."}
    if not isinstance(data, dict):
        return {"found": False, "reason": "AI returned non-object JSON."}
    found = bool(data.get("found", False))
    try:
        x = float(data.get("x", -1))
        y = float(data.get("y", -1))
    except Exception:
        found = False
        x, y = -1.0, -1.0
    if not (0.0 <= x <= 1000.0 and 0.0 <= y <= 1000.0):
        found = False
    return {
        "found": found,
        "x": x,
        "y": y,
        "label": str(data.get("label") or "").strip(),
        "reason": str(data.get("reason") or "").strip(),
    }


_CACHED_CLIENT: tuple[str, genai.Client] | None = None


def _get_client(api_key: str) -> genai.Client:
    global _CACHED_CLIENT
    if _CACHED_CLIENT is not None and _CACHED_CLIENT[0] == api_key:
        return _CACHED_CLIENT[1]
    client = genai.Client(api_key=api_key)
    _CACHED_CLIENT = (api_key, client)
    return client


def _locate_sync(
    image_bytes: bytes,
    target: str,
    step_idx: int,
    total: int,
    prev_target: str,
    prev_changed: bool | None,
    api_key: str,
    models: list[str],
    action: str = "click",
    prev_action: str = "",
) -> dict[str, Any]:
    if not api_key:
        return {"found": False, "reason": "Gemini API key is not configured."}
    client = _get_client(api_key)
    context_note = ""
    if prev_target:
        state_txt = "the screen updated" if prev_changed else "the screen looked similar"
        menu_hint = " Look inside the newly opened context menu." if prev_action == "right_click" else ""
        context_note = (
            f"Previous step performed {prev_action or 'click'} on '{prev_target}' ({state_txt}). "
            f"This screenshot is the verified result after that action.{menu_hint}\n"
        )
    action_label = action.replace("_", " ")
    prompt = (
        f"You are Hero's fast screen-clicking vision agent.\n"
        f"{context_note}"
        f"Step {step_idx} of {total}: Find the EXACT {action_label} center for: \"{target}\".\n"
        f"Return ONLY valid JSON with normalized 0..1000 coordinates relative to this image:\n"
        f'{{"found": true, "x": 500, "y": 500, "label": "short name", "reason": "brief"}}\n'
        f'If not visible on screen, return {{"found": false, "x": 0, "y": 0, "label": "", "reason": "why"}}.'
    )
    cfg = types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0,
    )
    parts = [
        types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
        types.Part(text=prompt),
    ]
    last_err = "AI locate failed."
    for model in models:
        try:
            resp = client.models.generate_content(model=model, contents=parts, config=cfg)
            return _parse_locate_json(resp.text or "")
        except Exception as exc:
            last_err = str(exc).splitlines()[0][:120]
            log.warning("multiclick locate failed on %s: %s", model, last_err)
            continue
    return {"found": False, "reason": last_err}


def _perform_click_sync(px: int, py: int, action: str = "click") -> None:
    act = _normalize_step_action(action)
    if act == "hover":
        try:
            from tools.smart_pointer import hover_pointer

            hover_pointer(px, py, wait_free=True, duration=0.05)
            return
        except Exception:
            pass
        pyautogui.moveTo(px, py)
        return
    btn = "right" if act == "right_click" else "middle" if act == "middle_click" else "left"
    count = 2 if act == "double_click" else 3 if act == "triple_click" else 1
    try:
        from tools.native_win32 import send_click

        send_click(px, py, button=btn, count=count, pin=True)
        return
    except Exception:
        log.debug("multiclick native click fallback to pyautogui", exc_info=True)
    if act == "right_click":
        pyautogui.rightClick(px, py)
    elif act == "double_click":
        pyautogui.doubleClick(px, py)
    elif act == "middle_click":
        pyautogui.middleClick(px, py)
    elif act == "triple_click":
        pyautogui.tripleClick(px, py)
    else:
        pyautogui.click(px, py)


def _get_gemini_settings(context: ToolContext | None) -> tuple[str, list[str]]:
    cm = getattr(context, "config_manager", None) if context is not None else None
    cfg = getattr(cm, "config", None) if cm is not None else ConfigManager().config
    g = cfg.gemini
    models = [g.model] + [m for m in (g.fallback_models or []) if m and m != g.model]
    return (g.api_key or "").strip(), [m for m in models if m]


_DESKTOP_RE = re.compile(r"\b(?:home\s*screen|desktop|wallpaper)\b", re.IGNORECASE)


def _is_desktop_target(steps: list[dict[str, str]]) -> bool:
    return any(_DESKTOP_RE.search(s.get("target") or "") for s in steps)


def _foreground_is_desktop() -> bool:
    try:
        import ctypes
        import ctypes.wintypes as wt

        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return False
        buf = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(wt.HWND(hwnd), buf, 128)
        return buf.value in {"Progman", "WorkerW"}
    except Exception:
        return False


def _ensure_desktop_visible() -> None:
    if _foreground_is_desktop():
        return
    try:
        from tools.native_win32 import press_chord

        press_chord(0x5B, 0x44)  # Win + D
    except Exception:
        pyautogui.hotkey("win", "d")


async def multiclick_loop(
    context: ToolContext | None,
    targets: str | list[Any],
    settle_sec: float = 0.55,
    max_attempts: int = 3,
    *,
    _grab_fn: Callable[[], tuple[bytes, tuple[int, int, int, int]]] | None = None,
    _locate_fn: Callable[..., dict[str, Any]] | None = None,
    _click_fn: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Click a sequence of UI targets using verified-screenshot reuse & auto-retry (max 3 tries)."""
    steps = parse_multiclick_steps(targets)
    if not steps:
        return {
            "error": "No targets specified. Example: `multiclick Settings, Wi-Fi, Bluetooth`",
            "verified": False,
            "final_reply": "Tell me what to click — e.g. `multiclick Settings, Network, Wi-Fi`.",
        }

    max_tries = max(1, min(5, int(max_attempts)))
    grab = _grab_fn or _grab_frame_jpeg
    click = _click_fn or _perform_click_sync
    api_key, models = ("", []) if _locate_fn is not None else _get_gemini_settings(context)

    def _default_locate(
        img: bytes,
        target: str,
        idx: int,
        total: int,
        prev_t: str,
        prev_ch: bool | None,
        act: str = "click",
        prev_act: str = "",
    ) -> dict[str, Any]:
        return _locate_sync(img, target, idx, total, prev_t, prev_ch, api_key, models, action=act, prev_action=prev_act)

    locate = _locate_fn or _default_locate

    # 0. Focus the remembered working window — OR show Windows desktop/homescreen when requested.
    on_desktop = _is_desktop_target(steps) or (_grab_fn is None and _foreground_is_desktop())
    target_hwnd = getattr(context, "target_hwnd", None) if context is not None else None
    if _grab_fn is None:
        if _is_desktop_target(steps):
            try:
                await asyncio.to_thread(_ensure_desktop_visible)
                await asyncio.sleep(0.35)
                on_desktop = True
            except Exception:
                pass
        elif target_hwnd and not on_desktop:
            try:
                from tools.system_actions import _focus_window
                _focus_window(int(target_hwnd))
                await asyncio.sleep(0.12)
            except Exception:
                pass

    # Prepare Hero's two-pass zoomed GeminiClient.locate_precise() when running live.
    precise_client = None
    if _locate_fn is None and api_key:
        try:
            from core.gemini_client import GeminiClient
            cm = getattr(context, "config_manager", None) if context is not None else None
            cfg = getattr(cm, "config", None) if cm is not None else ConfigManager().config
            precise_client = GeminiClient(cfg.gemini)
        except Exception:
            precise_client = None

    # 1. Take ONE initial screenshot for the first target.
    curr_img, curr_bounds = await asyncio.to_thread(grab)
    captures_taken = 1
    results: list[dict[str, Any]] = []
    prev_target = ""
    prev_action = ""
    prev_changed: bool | None = None

    # 2. Loop through every requested target, verifying each click and retrying up to max_tries.
    for idx, step in enumerate(steps, 1):
        act = step["action"]
        target = step["target"]
        step_result: dict[str, Any] | None = None

        for attempt in range(1, max_tries + 1):
            retry_note = ""
            if attempt > 1:
                retry_note = f" (retry {attempt}/{max_tries} — previous click did not update the screen, re-check exact center)"
            loc: dict[str, Any] = {}
            # Exact UIA-first snapping on real UI controls (0 px error, < 50 ms) — only on attempt 1
            # and never on vague targets like "screen", "desktop", "homescreen", or "wallpaper".
            if (
                _locate_fn is None
                and attempt == 1
                and act != "right_click"
                and not re.search(r"\b(?:screen|home\s*screen|desktop|wallpaper|blank|empty|area|canvas)\b", target, re.IGNORECASE)
            ):
                try:
                    from tools.system_actions import uia_find_element

                    uia_hit = await asyncio.to_thread(uia_find_element, target, 0, 86)
                    if uia_hit is not None:
                        ux = int(uia_hit["x"])
                        uy = int(uia_hit["y"])
                        left, top, width, height = curr_bounds
                        if left <= ux < left + width and top <= uy < top + height:
                            loc = {
                                "found": True,
                                "x": ((ux - left) / max(1, width - 1)) * 1000.0,
                                "y": ((uy - top) / max(1, height - 1)) * 1000.0,
                                "label": str(uia_hit.get("label") or target),
                                "reason": "uia_exact",
                            }
                except Exception:
                    pass

            if loc.get("found"):
                pass
            elif _locate_fn is None and precise_client is not None:
                try:
                    with Image.open(io.BytesIO(curr_img)) as im_sz:
                        img_w, img_h = im_sz.size
                    hint = " (inside the newly opened context menu)" if prev_action == "right_click" else ""
                    if on_desktop and act == "right_click" and _DESKTOP_RE.search(target):
                        hint += " (empty area on the Windows desktop/homescreen wallpaper, away from icons and taskbar)"
                    elif on_desktop and not hint:
                        hint += " (on the Windows desktop/homescreen)"
                    desc = f"{target}{hint}{retry_note}"
                    found_pt = await precise_client.locate_precise(
                        curr_img,
                        desc,
                        image_size=(img_w, img_h),
                        timeout=20.0,
                    )
                    if found_pt is not None:
                        loc = {
                            "found": True,
                            "x": (float(found_pt["x"]) / max(1, img_w - 1)) * 1000.0,
                            "y": (float(found_pt["y"]) / max(1, img_h - 1)) * 1000.0,
                            "label": str(found_pt.get("label") or target),
                            "reason": "locate_precise",
                        }
                    else:
                        loc = {"found": False, "reason": "Not found on screen"}
                except Exception as exc:
                    log.warning("multiclick locate_precise fallback (try %d/%d): %s", attempt, max_tries, exc)
                    loc = await asyncio.to_thread(
                        locate, curr_img, target, idx, len(steps), prev_target, prev_changed, act, prev_action
                    )
            elif _locate_fn is None:
                loc = await asyncio.to_thread(
                    locate, curr_img, target, idx, len(steps), prev_target, prev_changed, act, prev_action
                )
            else:
                loc = await asyncio.to_thread(locate, curr_img, target, idx, len(steps), prev_target, prev_changed)

            if not loc.get("found"):
                step_result = {
                    "step": idx,
                    "action": act,
                    "target": target,
                    "clicked": False,
                    "screen_changed": False,
                    "attempts": attempt,
                    "reason": loc.get("reason") or "Not found on screen",
                    "reused_screenshot": idx > 1 and attempt == 1,
                }
                if attempt < max_tries:
                    await asyncio.sleep(0.2)
                    continue
                break

            px, py = _norm_to_screen(loc["x"], loc["y"], curr_bounds)
            click_err = ""
            try:
                if _click_fn is None:
                    await asyncio.to_thread(click, px, py, act)
                else:
                    try:
                        await asyncio.to_thread(click, px, py, act)
                    except TypeError:
                        await asyncio.to_thread(click, px, py)
            except Exception as exc:
                click_err = str(exc)
                log.warning("multiclick click error (step %d, try %d/%d): %s", idx, attempt, max_tries, exc)

            # Wait briefly for UI update (slightly longer after right-click so context menu renders)
            wait_s = max(float(settle_sec), 0.65) if (act == "right_click" and settle_sec > 0) else float(settle_sec)
            if wait_s > 0:
                await asyncio.sleep(min(2.5, max(0.0, wait_s)))
            verify_img, verify_bounds = await asyncio.to_thread(grab)
            captures_taken += 1
            diff_pct = _frame_diff_pct(curr_img, verify_img)
            changed = (not click_err) and (diff_pct >= 0.4)

            step_result = {
                "step": idx,
                "action": act,
                "target": target,
                "clicked": not bool(click_err),
                "x": px,
                "y": py,
                "label": loc.get("label") or target,
                "diff_pct": diff_pct,
                "screen_changed": changed,
                "attempts": attempt,
                "reused_screenshot": idx > 1 and attempt == 1,
                **({"reason": click_err} if click_err else {}),
            }

            # Always advance curr_img to the latest verification screenshot
            curr_img = verify_img
            curr_bounds = verify_bounds
            if changed:
                break

        if step_result is not None:
            results.append(step_result)
            if not step_result.get("clicked"):
                break
            prev_target = target
            prev_action = act
            prev_changed = bool(step_result.get("screen_changed"))

    clicked_count = sum(1 for r in results if r.get("clicked"))
    verified_count = sum(1 for r in results if r.get("screen_changed"))
    lines = [
        f"**Multiclick Loop — {clicked_count}/{len(steps)} clicked, {verified_count}/{len(steps)} verified ({captures_taken} screenshots total)**"
    ]
    for r in results:
        act_lbl = r.get("action", "click").replace("_", " ").capitalize()
        tries_lbl = f" [try {r.get('attempts', 1)}/{max_tries}]"
        if r.get("clicked"):
            reuse = " *(reused verify shot)*" if r.get("reused_screenshot") else ""
            if r.get("screen_changed"):
                lines.append(
                    f"- ✅ **Step {r['step']}:** {act_lbl} **{r['label']}** at `({r['x']}, {r['y']})` — verified ({r['diff_pct']}%){tries_lbl}{reuse}"
                )
            else:
                lines.append(
                    f"- ⚠️ **Step {r['step']}:** {act_lbl} **{r['label']}** at `({r['x']}, {r['y']})` — unverified after {r.get('attempts', 1)}/{max_tries} tries ({r['diff_pct']}%){reuse}"
                )
        else:
            lines.append(
                f"- ⚠️ **Step {r['step']}:** Could not execute **{r['target']}** ({act_lbl}){tries_lbl} — {r.get('reason', 'unknown')}"
            )

    return {
        "clicked": clicked_count,
        "verified_count": verified_count,
        "total": len(steps),
        "captures": captures_taken,
        "steps": results,
        "verified": clicked_count == len(steps) and verified_count == len(steps),
        "final_reply": "\n".join(lines),
    }
