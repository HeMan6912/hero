"""Measure first-token latency for the app's exact request shape."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config_manager import ConfigManager  # noqa: E402
from tools import create_registry  # noqa: E402

cfg = ConfigManager(ROOT / "config.json").config
client = genai.Client(api_key=cfg.gemini.api_key)
MODEL = "gemini-3.5-flash-lite"

registry, index = create_registry(cfg, Path(os.environ.get("HERO_DATA_DIR", ".")))
DECLS = registry.gemini_declarations()

SYSTEM = (
    "You are Hero, a fast, native desktop AI assistant running on Windows 11.\n"
    "Be concise and direct. Format answers in Markdown."
)


async def run(label: str, **kwargs) -> None:
    start = time.monotonic()
    try:
        stream = await client.aio.models.generate_content_stream(
            model=MODEL,
            contents=[types.Content(role="user", parts=[types.Part(text="In one short sentence: what is a ray tracer?")])],
            config=types.GenerateContentConfig(**kwargs),
        )
        first = None
        text = ""
        async for chunk in stream:
            for part in (chunk.candidates[0].content.parts if chunk.candidates else []):
                if part.text and first is None:
                    first = time.monotonic() - start
                if part.text:
                    text += part.text
        total = time.monotonic() - start
        print(f"{label:38s} first={first if first is None else round(first,2)}s total={total:.2f}s len={len(text)}")
    except Exception as exc:
        print(f"{label:38s} ERR {getattr(exc, 'code', None)} {str(exc)[:90]}")


async def main() -> None:
    thinking_low = types.ThinkingConfig(thinking_level="low")
    for _ in range(3):
        await run("plain, no thinking", temperature=0.7)
    for _ in range(2):
        await run(
            "app shape (system + tools, no thinking)",
            temperature=0.7,
            system_instruction=SYSTEM,
            tools=[types.Tool(function_declarations=DECLS)],
        )
    index.stop()


if __name__ == "__main__":
    asyncio.run(main())
