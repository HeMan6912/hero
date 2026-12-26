"""Live API turn test: measures first-token latency, tool rounds and total time.

Usage:  .venv\\Scripts\\python.exe tests\\live_turn.py ["question"]
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.ai_router import AIRouter  # noqa: E402
from core.config_manager import ConfigManager  # noqa: E402
from core.memory_store import MemoryStore  # noqa: E402
from tools import create_registry  # noqa: E402

QUESTION = (
    sys.argv[1]
    if len(sys.argv) > 1
    else "Check my PC health: report CPU, RAM and disk usage in one line each."
)


async def main() -> None:
    manager = ConfigManager(ROOT / "config.json")
    cfg = manager.config
    data_dir = ConfigManager.data_dir()
    memory = MemoryStore(cfg.memory, data_dir)
    registry, index = create_registry(cfg, data_dir)

    router = AIRouter(cfg, registry, memory)
    start = time.monotonic()
    first_delta: float | None = None
    tool_rounds: list[str] = []
    chunks: list[str] = []

    router.text_delta.connect(lambda text: chunks.append(text))
    router.tool_call_start.connect(lambda name, summary: tool_rounds.append(f"start {name}"))
    router.tool_call_done.connect(
        lambda name, ok, summary: tool_rounds.append(f"done {name} ok={ok}")
    )
    router.status.connect(lambda text: print(f"  status: {text}"))

    async def confirm(title: str, message: str) -> bool:
        return False

    router.confirm = confirm
    await router.initialize()
    print(f"provider: {router.provider}")

    warm_start = time.monotonic()
    await memory.warmup()
    print(f"warmup  : {time.monotonic() - warm_start:.2f}s")

    recall_start = time.monotonic()
    recalled = await memory.recall(QUESTION)
    print(f"recall  : {time.monotonic() - recall_start:.2f}s ({len(recalled)} hits)")

    first = time.monotonic()
    await router.send(QUESTION, [])
    total = time.monotonic() - start
    if first_delta is None and chunks:
        first_delta = total
    answer = "".join(chunks)

    print(f"\nquestion : {QUESTION}")
    print(f"rounds   : {tool_rounds}")
    print(f"reply    : {answer[:400]}")
    print(f"total    : {total:.2f}s (post-warmup turn: {time.monotonic() - first:.2f}s)")
    index.stop()
    memory.close()


if __name__ == "__main__":
    asyncio.run(main())
