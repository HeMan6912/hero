"""Comprehensive test for visual screen element detection using the official google-genai client."""
import asyncio
import json
import re
import sys
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from google import genai
from google.genai import types
from core.config_manager import ConfigManager

async def locate_element(object_name: str, image_path: Path, screen_size: tuple[int, int] = (1920, 1080)):
    cfg = ConfigManager().config
    client = genai.Client(api_key=cfg.gemini.api_key)
    
    with Image.open(image_path) as im:
        img_w, img_h = im.size
        
    with open(image_path, "rb") as f:
        img_bytes = f.read()

    prompt = (
        f"You are a computer vision locator for GUI automation on Windows. "
        f"Locate the on-screen element, icon, button, or text '{object_name}' in this screenshot. "
        f"The image resolution is {img_w}x{img_h}. "
        f"Find the exact center pixel coordinates (x, y) of the target '{object_name}'. "
        f"If the target is an icon (e.g. gear/cog for settings, magnifying glass for search, etc.) or a word/label, locate either one. "
        f"Return strictly a JSON object: "
        f'{{"found": true, "x": <int between 0 and {img_w}>, "y": <int between 0 and {img_h}>, "label": "<description>"}} '
        f'or {{"found": false}} if not found. Do not include markdown formatting or explanation.'
    )

    models_to_try = [cfg.gemini.model] + cfg.gemini.fallback_models
    for model in models_to_try:
        try:
            response = await client.aio.models.generate_content(
                model=model,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"),
                ],
            )
            raw = response.text or ""
            # Strip markdown code blocks if any
            clean_text = re.sub(r"```(?:json)?\s*", "", raw)
            clean_text = re.sub(r"```", "", clean_text).strip()
            m = re.search(r"\{[^{}]*\}", clean_text)
            if m:
                data = json.loads(m.group(0))
                if data.get("found"):
                    raw_x = data.get("x")
                    raw_y = data.get("y")
                    if raw_x is not None and raw_y is not None:
                        screen_w, screen_h = screen_size
                        scale_x = screen_w / img_w if img_w else 1.0
                        scale_y = screen_h / img_h if img_h else 1.0
                        final_x = int(round(raw_x * scale_x))
                        final_y = int(round(raw_y * scale_y))
                        return {
                            "found": True,
                            "raw_coords": (raw_x, raw_y),
                            "screen_coords": (final_x, final_y),
                            "label": data.get("label", object_name),
                            "model": model,
                        }
                return {"found": False, "model": model}
        except Exception as exc:
            print(f"Model {model} failed: {exc}")
    return {"found": False, "error": "All models failed"}

async def main():
    sample = ROOT / "assets" / "sample_screen.jpg"
    targets = ["settings", "terminal", "restart to update", "run", "nonexistent_widget_999"]
    for target in targets:
        print(f"\n--- Locating: '{target}' ---")
        res = await locate_element(target, sample)
        print("Result:", res)

if __name__ == "__main__":
    asyncio.run(main())
