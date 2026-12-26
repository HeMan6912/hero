"""Measure resident memory of the Hero stack for a given embedding backend.

Boots the real object graph (config -> memory store -> tools -> router -> HUD)
without the tray or the global hotkey, so it never disturbs a running app.
The API key is read from the user's own ``config.json`` in-process and is
never printed or copied to disk.

    python tests/measure_rss.py --backend onnx
    python tests/measure_rss.py --backend off
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _rss_mb() -> float:
    import psutil  # type: ignore

    return psutil.Process().memory_info().rss / (1024 * 1024)


async def run(backend: str, variant: str) -> None:
    from PyQt6.QtWidgets import QApplication

    from core.config_manager import ConfigManager
    from core.memory_store import MemoryStore
    from tools import create_registry
    from ui.spotlight_window import SpotlightWindow

    if variant == "fp32":
        # Force chroma's fp32 ONNX model instead of the int8 encoder.
        import core.onnx_encoder as oe

        oe.build_quantized_encoder = lambda *a, **k: None  # type: ignore

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    base = _rss_mb()

    cfg_manager = ConfigManager()
    cfg = cfg_manager.config
    cfg.memory.embedding_backend = backend
    data_dir = ConfigManager.data_dir()

    window = SpotlightWindow(cfg.ui)
    after_ui = _rss_mb()

    memory = MemoryStore(cfg.memory, data_dir)
    registry, file_index = create_registry(cfg, data_dir)
    after_stack = _rss_mb()

    # Force the embedding path to actually materialise (or not).
    hits = await memory.recall("memory footprint probe")
    after_recall = _rss_mb()

    try:
        await asyncio.wait_for(memory.warmup(), timeout=60)
    except Exception as exc:  # pragma: no cover - diagnostics only
        print(f"warmup warning: {exc}")
    after_warmup = _rss_mb()

    print(f"backend            : {backend} / {variant}")
    print(f"interpreter+qt base: {base:7.1f} MB")
    print(f"+ spotlight HUD    : {after_ui - base:7.1f} MB  (total {after_ui:.1f} MB)")
    print(f"+ memory + tools   : {after_stack - after_ui:7.1f} MB  (total {after_stack:.1f} MB)")
    print(f"+ recall (vectors) : {after_recall - after_stack:7.1f} MB  (total {after_recall:.1f} MB)")
    print(f"+ warmup (index)   : {after_warmup - after_recall:7.1f} MB  (total {after_warmup:.1f} MB)")
    print(f"recall hits        : {len(hits)}")
    print(f"PEAK RSS          : {after_warmup:7.1f} MB")

    window.deleteLater()
    memory.close()
    file_index.stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="onnx", choices=["onnx", "sbert", "auto", "off"])
    parser.add_argument("--variant", default="int8", choices=["int8", "fp32"])
    args = parser.parse_args()
    asyncio.run(run(args.backend, args.variant))


if __name__ == "__main__":
    main()
