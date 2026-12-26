"""Diagnose which thinking configuration the configured models accept."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
api_key = cfg.get("gemini", {}).get("api_key", "")
client = genai.Client(api_key=api_key)

print("ThinkingConfig fields:", list(types.ThinkingConfig.model_fields))
print()


async def probe(model: str, thinking: types.ThinkingConfig | None) -> tuple[str, float]:
    kwargs: dict = {"temperature": 0.2}
    if thinking is not None:
        kwargs["thinking_config"] = thinking
    start = asyncio.get_event_loop().time()
    try:
        stream = await client.aio.models.generate_content_stream(
            model=model,
            contents=[types.Content(role="user", parts=[types.Part(text="Say hi")])],
            config=types.GenerateContentConfig(**kwargs),
        )
        text = ""
        first = None
        async for chunk in stream:
            for part in (chunk.candidates[0].content.parts if chunk.candidates else []):
                if part.text:
                    if first is None:
                        first = asyncio.get_event_loop().time() - start
                    text += part.text
        total = asyncio.get_event_loop().time() - start
        return f"OK first={first if first is None else round(first,2)}s total={total:.2f}s {text[:40]!r}", total
    except Exception as exc:
        code = getattr(exc, "code", None)
        msg = str(getattr(exc, "message", ""))[:120].replace("\n", " ")
        return f"ERR code={code} {msg}", 0.0


async def main() -> None:
    models = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.7-flash"]
    variants = [
        ("none", None),
        ("budget=0", types.ThinkingConfig(thinking_budget=0)),
        ("budget=-1", types.ThinkingConfig(thinking_budget=-1)),
        ("level=low", types.ThinkingConfig(thinking_level="low")),
        ("level=minimal", types.ThinkingConfig(thinking_level="minimal")),
    ]
    for model in models:
        for label, thinking in variants:
            try:
                result, _ = await asyncio.wait_for(probe(model, thinking), timeout=40)
            except asyncio.TimeoutError:
                result = "TIMEOUT"
            print(f"{model:26s} {label:14s} -> {result}")
        print()


if __name__ == "__main__":
    asyncio.run(main())
