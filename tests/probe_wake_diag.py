"""Compare what the native recognizer requests on a trickled vs. bursty pipe.

Uses the helper's opt-in "diag" mode, which reports every Read() the
recognizer performs. No microphone, no Gemini, no configuration access.

    .venv/Scripts/python.exe tests/probe_wake_diag.py
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CHUNK = 640
RATE = 16000


def synthesize(phrase: str, directory: Path) -> np.ndarray:
    output = directory / "synthetic.wav"
    quote = chr(39)
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(output).replace(quote, quote * 2)}'); "
        f"$s.Speak('{phrase.replace(quote, quote * 2)}'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script],
                   check=True, capture_output=True, timeout=30)
    with wave.open(str(output), "rb") as wav:
        rate, width, channels = wav.getframerate(), wav.getsampwidth(), wav.getnchannels()
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        samples = samples.reshape(-1, channels).mean(axis=1)
    return np.interp(np.arange(int(len(samples) * RATE / rate)) * rate / RATE,
                     np.arange(len(samples)), samples).astype("<i2")


def clip(directory: Path) -> np.ndarray:
    speech = synthesize("hey hero.", directory)
    return np.concatenate([np.zeros(8000, dtype="<i2"), speech,
                           np.zeros(int(3.0 * RATE), dtype="<i2")])


def trickle_run(exe: Path, audio: np.ndarray) -> tuple[list[str], list[str]]:
    """Plain pipe, real-time trickle."""
    process = subprocess.Popen([str(exe), "hey hero", "en-US", str(RATE), "diag"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)
    out: list[str] = []
    err: list[str] = []

    def reader(stream, sink):
        for raw in iter(stream.readline, b""):
            sink.append(raw.decode(errors="replace").rstrip())

    threading.Thread(target=reader, args=(process.stdout, out), daemon=True).start()
    threading.Thread(target=reader, args=(process.stderr, err), daemon=True).start()
    for index in range(0, len(audio), CHUNK):
        process.stdin.write(audio[index:index + CHUNK].tobytes())
        process.stdin.flush()
        time.sleep(CHUNK / RATE)
    time.sleep(1.0)
    process.kill()
    process.wait(timeout=5)
    return out, err


async def qprocess_run(exe: Path, audio: np.ndarray) -> tuple[list[str], list[str]]:
    """Qt QProcess, real-time trickle."""
    from PyQt6.QtCore import QProcess

    process = QProcess()
    out: list[str] = []
    err: list[str] = []

    def collect(channel: str) -> None:
        sink = out if channel == "out" else err
        data = bytes(process.readAllStandardOutput() if channel == "out"
                     else process.readAllStandardError())
        for line in data.decode(errors="replace").splitlines():
            if line.strip():
                sink.append(line.strip())

    process.readyReadStandardOutput.connect(lambda: collect("out"))
    process.readyReadStandardError.connect(lambda: collect("err"))
    process.start(str(exe), ["hey hero", "en-US", str(RATE), "diag"])
    while process.state() != QProcess.ProcessState.Running:
        await asyncio.sleep(0.02)
    accepted = 0
    for index in range(0, len(audio), CHUNK):
        accepted += process.write(audio[index:index + CHUNK].tobytes())
        if index and index % (RATE * 2) == 0:
            print(f"  qprocess +{index / RATE:4.1f}s accepted={accepted} "
                  f"queued={process.bytesToWrite()}")
        await asyncio.sleep(CHUNK / RATE)
    for _ in range(40):
        await asyncio.sleep(0.05)
    print(f"  qprocess final accepted={accepted} queued={process.bytesToWrite()}")
    collect("out")
    collect("err")
    process.kill()
    process.waitForFinished(500)
    return out, err


async def qprocess_raw_run(exe: Path, audio: np.ndarray) -> tuple[list[str], list[str]]:
    """Qt QProcess feeding the helper's raw stdin reader (no SAPI)."""
    from PyQt6.QtCore import QProcess

    process = QProcess()
    out: list[str] = []

    def collect() -> None:
        data = bytes(process.readAllStandardOutput())
        for line in data.decode(errors="replace").splitlines():
            if line.strip():
                out.append(line.strip())

    process.readyReadStandardOutput.connect(collect)
    process.start(str(exe), ["hey hero", "en-US", str(RATE), "raw"])
    while process.state() != QProcess.ProcessState.Running:
        await asyncio.sleep(0.02)
    for index in range(0, len(audio), CHUNK):
        process.write(audio[index:index + CHUNK].tobytes())
        await asyncio.sleep(CHUNK / RATE)
    for _ in range(20):
        await asyncio.sleep(0.05)
    collect()
    process.kill()
    process.waitForFinished(500)
    return out, []


def raw_pipe_run(exe: Path, audio: np.ndarray) -> list[str]:
    """The helper's raw stdin reader over a Python-created pipe."""
    process = subprocess.Popen([str(exe), "hey hero", "en-US", str(RATE), "raw"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)
    out: list[str] = []

    def reader():
        for raw in iter(process.stdout.readline, b""):
            out.append(raw.decode(errors="replace").strip())

    threading.Thread(target=reader, daemon=True).start()
    for index in range(0, len(audio), CHUNK):
        process.stdin.write(audio[index:index + CHUNK].tobytes())
        process.stdin.flush()
        time.sleep(CHUNK / RATE)
    time.sleep(1.5)
    process.kill()
    process.wait(timeout=5)
    return out


def burst_run(exe: Path, audio: np.ndarray) -> tuple[list[str], list[str]]:
    """Everything written at once, with the recognizer's own diagnostics."""
    process = subprocess.Popen([str(exe), "hey hero", "en-US", str(RATE), "diag"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)
    out: list[str] = []
    err: list[str] = []

    def reader(stream, sink):
        for raw in iter(stream.readline, b""):
            sink.append(raw.decode(errors="replace").rstrip())

    threading.Thread(target=reader, args=(process.stdout, out), daemon=True).start()
    threading.Thread(target=reader, args=(process.stderr, err), daemon=True).start()
    process.stdin.write(audio.tobytes())
    process.stdin.close()
    process.wait(timeout=30)
    return out, err


async def run() -> None:
    from audio.wake_word import compiler_paths

    with tempfile.TemporaryDirectory(prefix="hero-wake-diag-") as tmp:
        directory = Path(tmp)
        audio = await asyncio.to_thread(clip, directory)
        compiler, assembly = compiler_paths()
        exe = directory / "wake-listener.exe"
        compiled = subprocess.run(
            [str(compiler), "/nologo", "/target:exe", "/platform:anycpu",
             f"/reference:{assembly}", f"/out:{exe}",
             str(ROOT / "audio" / "wake_listener.cs")],
            capture_output=True, timeout=60)
        assert compiled.returncode == 0, compiled.stdout.decode(errors="replace")

        out, err = await asyncio.to_thread(trickle_run, exe, audio)
        print("TRICKLE stdout:", out)
        print(f"TRICKLE reads ({len(err)}):")
        for line in err[:30]:
            print("   ", line)

        out, err = await qprocess_run(exe, audio)
        print("QPROCESS stdout:", out)
        print(f"QPROCESS reads ({len(err)}):")
        for line in err[:30]:
            print("   ", line)

        raw_out, _ = await qprocess_raw_run(exe, audio)
        totals = [int(line.split()[1]) for line in raw_out if line.startswith("READ ")]
        print(f"QPROCESS raw reader: {len(totals)} reads, last total={totals[-1] if totals else 0}"
              f" of {len(audio) * 2}")
        print("   ", raw_out[:3], "...", raw_out[-2:])

        pipe_raw = await asyncio.to_thread(raw_pipe_run, exe, audio)
        pipe_totals = [int(line.split()[1]) for line in pipe_raw if line.startswith("READ ")]
        print(f"PYTHON-PIPE raw reader: {len(pipe_totals)} reads, "
              f"last total={pipe_totals[-1] if pipe_totals else 0} of {len(audio) * 2}")
        print("   ", pipe_raw[:3], "...", pipe_raw[-2:])

        burst_out, burst_err = await asyncio.to_thread(burst_run, exe, audio)
        print("BURST stdout:", burst_out)
        print(f"BURST reads ({len(burst_err)}): first/last")
        for line in burst_err[:8]:
            print("   ", line)
        print("    ...")
        for line in burst_err[-6:]:
            print("   ", line)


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
