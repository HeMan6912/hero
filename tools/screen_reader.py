"""Screen reader: snip a region, extract its text, show it and speak it.

Extraction prefers local Tesseract (private, offline, instant). When it is not
installed or finds nothing, the shared Gemini client transcribes the image.
The HUD/controller owns the snip overlay and the readback; this module only
orchestrates extraction and exposes the chat-facing tool.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from tools.tool_registry import ToolContext
from tools.vision_tools import ocr_image

log = logging.getLogger(__name__)

_MAX_IMAGE_BYTES = 6 * 1024 * 1024


async def extract_image_text(
    path: str | Path,
    *,
    gemini: object | None = None,
    tesseract_cmd: str = "",
) -> str:
    """Return the text visible in an image, or raise with an honest reason.

    An empty string means the reader ran but found no readable text.
    """
    image_path = Path(path)
    if not image_path.is_file():
        raise RuntimeError("The snipped image is no longer available.")

    # 1) Local OCR first: no network, no data leaves the PC.
    try:
        text = await asyncio.to_thread(ocr_image, str(image_path), tesseract_cmd)
        if text.strip():
            return text.strip()
    except Exception as exc:
        log.info("Local OCR unavailable or failed (%s); trying the cloud reader.", exc)

    # 2) Cloud vision fallback through the shared, failover-aware client.
    if gemini is None or not getattr(gemini, "configured", False):
        raise RuntimeError(
            "No text reader is available. Install Tesseract OCR for offline reading, "
            "or configure a Gemini API key."
        )
    try:
        data = await asyncio.to_thread(image_path.read_bytes)
    except OSError as exc:
        raise RuntimeError(f"Could not read the snipped image: {exc}") from None
    if len(data) > _MAX_IMAGE_BYTES:
        raise RuntimeError("The snipped region is too large to read. Snip a smaller area.")
    mime = "image/jpeg" if image_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
    text = await gemini.extract_text(data, mime_type=mime)
    return text.strip()


async def read_screen_text(context: ToolContext) -> dict:
    """Chat/voice entry point: 'read screen', 'spell it', 'read this text'.

    The controller supplies ``context.read_screen``: it runs the snip overlay,
    extracts the text and speaks it aloud, then reports the outcome here.
    """
    if context.read_screen is None:
        return {
            "error": "Screen reading is not available in this session.",
            "verified": False,
            "final_reply": "Screen reading is not available right now. Use the Read button in the HUD.",
        }
    result = await context.read_screen()
    if not isinstance(result, dict):
        return {"error": "Screen reading returned an invalid result.", "verified": False,
                "final_reply": "Screen reading returned an invalid result."}
    return result