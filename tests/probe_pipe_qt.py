"""Is the Qt QProcess stdin pipe delivering every byte?

Runs a tiny Python child under QProcess that simply counts the bytes it reads
from stdin. Separates a broken Qt pipe from a SAPI-side problem. No microphone,
no speech engine, no configuration access.

    .venv/Scripts/python.exe tests/probe_pipe_qt.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CHUNK = 1280
TOTAL = 173_000

CHILD = (
    "import sys,time\n"
    "total=0\n"
    "start=time.time()\n"
    "while True:\n"
    "    data=sys.stdin.buffer.read(1280)\n"
    "    if not data:\n"
    "        break\n"
    "    total+=len(data)\n"
    "    print('READ', total, flush=True)\n"
    "print('DONE', total, flush=True)\n"
)


async def run() -> None:
    from PyQt6.QtCore import QProcess

    process = QProcess()
    lines: list[str] = []
    process.readyReadStandardOutput.connect(
        lambda: lines.extend(bytes(process.readAllStandardOutput())
                              .decode(errors="replace").split()))
    process.start(sys.executable, ["-c", CHILD])
    while process.state() != QProcess.ProcessState.Running:
        await asyncio.sleep(0.02)

    accepted = 0
    for index in range(0, TOTAL, CHUNK):
        accepted += process.write(b"\x01" * CHUNK)
        if index and index % 25_600 == 0:
            print(f"parent +{index / 1280 * 0.04:4.1f}s accepted={accepted} "
                  f"queued={process.bytesToWrite()}")
        await asyncio.sleep(0.04)
    for _ in range(40):
        await asyncio.sleep(0.05)
    print(f"parent final accepted={accepted} queued={process.bytesToWrite()}")
    print("child lines:", lines[:6], "...", lines[-3:] if len(lines) > 6 else "")
    print("child read bytes:", sum(int(line) for line in lines if line.isdigit()))
    process.kill()
    process.waitForFinished(500)


def main() -> None:
    from PyQt6.QtWidgets import QApplication
    import qasync

    app = QApplication(sys.argv)
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    with loop:
        loop.run_until_complete(run())


if __name__ == "__main__":
    main()
