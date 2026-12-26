"""Verify the local wake bridge end to end with synthetic speech only.

Drives the real WakeWordListener (native helper over a plain OS pipe) with
synthetic audio at three delivery patterns. No microphone, no Gemini call and
no configuration file access.

    .venv/Scripts/python.exe tests/probe_qt_wake.py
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
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CHUNK = 640  # 40 ms at 16 kHz, matching the PortAudio block size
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
        assert width == 2, f"expected 16-bit synthesis, got {width * 8}-bit"
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        samples = samples.reshape(-1, channels).mean(axis=1)
    return np.interp(np.arange(int(len(samples) * RATE / rate)) * rate / RATE,
                     np.arange(len(samples)), samples).astype("<i2")


def clip(directory: Path) -> np.ndarray:
    """Silence, the wake phrase, then a long trailing pause."""
    speech = synthesize("hey hero.", directory)
    return np.concatenate([np.zeros(8000, dtype="<i2"), speech,
                           np.zeros(int(3.0 * RATE), dtype="<i2")])


def control_run(exe: Path, audio: np.ndarray) -> list[str]:
    """Same pacing through an ordinary stdin pipe, from a worker thread."""
    lines: list[str] = []
    process = subprocess.Popen([str(exe), "hey hero", "en-US", str(RATE)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)

    def pump() -> None:
        for index in range(0, len(audio), CHUNK):
            process.stdin.write(audio[index:index + CHUNK].tobytes())
            process.stdin.flush()
            time.sleep(CHUNK / RATE)
        process.stdin.close()

    writer = threading.Thread(target=pump, daemon=True)
    started = time.monotonic()
    writer.start()
    while writer.is_alive() and time.monotonic() - started < 14:
        line = process.stdout.readline().decode(errors="replace").strip()
        if not line:
            break
        lines.append(f"{time.monotonic() - started:6.2f}s {line}")
    process.kill()
    process.wait(timeout=5)
    return lines


async def listener_run(listener, audio: np.ndarray, log, mode: str = "chunks") -> list[str]:
    """Drive WakeWordListener through its public feed() path.

    mode="chunks": production pacing, 40 ms writes.
    mode="large":  200 ms writes.
    mode="burst":  one single write of the whole clip.
    """
    events: list[str] = []
    started = time.monotonic()
    listener.ready.connect(lambda: events.append(f"{time.monotonic() - started:6.2f}s READY"))
    listener.detected.connect(lambda: events.append(f"{time.monotonic() - started:6.2f}s WAKE"))
    listener.error.connect(lambda m: events.append(f"{time.monotonic() - started:6.2f}s {m}"))
    listener.start()

    target = time.monotonic() + 25.0
    while not listener._ready and time.monotonic() < target:
        await asyncio.sleep(0.05)
    log(f"listener[{mode}]: ready={listener._ready} alive={listener._process is not None}")
    if not listener._ready:
        return events + [f"listener[{mode}]: helper never reported READY"]

    if mode == "burst":
        listener.feed(audio.tobytes())
    else:
        step = CHUNK if mode == "chunks" else RATE // 5
        for index in range(0, len(audio), step):
            listener.feed(audio[index:index + step].tobytes())
            await asyncio.sleep(len(audio[index:index + step]) * 2 / 2 / RATE)
    # Let the recognizer finish the trailing pause.
    for _ in range(60):
        await asyncio.sleep(0.05)
    listener.stop()
    return events


async def run(app) -> None:
    from core.config_manager import ConfigManager, VoiceConfig
    from audio.wake_word import WakeWordListener, compiler_paths

    def log(message: str) -> None:
        print(message, flush=True)

    with tempfile.TemporaryDirectory(prefix="hero-wake-bridge-") as tmp:
        directory = Path(tmp)
        audio = await asyncio.to_thread(clip, directory)
        log(f"clip: {len(audio) / RATE:.2f}s peak={int(np.abs(audio).max())}")

        # One shared helper executable, so every path tests identical native code.
        compiler, assembly = compiler_paths()
        bin_directory = directory / "bin"
        bin_directory.mkdir(parents=True, exist_ok=True)
        exe = bin_directory / "wake-listener.exe"
        compiled = subprocess.run(
            [str(compiler), "/nologo", "/target:exe", "/platform:anycpu",
             f"/reference:{assembly}", f"/out:{exe}",
             str(ROOT / "audio" / "wake_listener.cs")],
            capture_output=True, timeout=60)
        assert compiled.returncode == 0 and exe.exists(), "wake helper compilation failed"

        control = control_run(exe, audio)
        log("control (thread + stdin): " + "; ".join(control))

        detected = []
        for mode in ("chunks", "large", "burst"):
            with patch.object(ConfigManager, "data_dir", return_value=directory):
                listener = WakeWordListener(VoiceConfig(sample_rate=RATE))
                events = await listener_run(listener, audio, log, mode=mode)
            log(f"listener[{mode}]: " + "; ".join(events))
            detected.extend(line for line in events if "WAKE" in line)

        if detected:
            print("WAKE BRIDGE VERIFIED (synthetic audio)")
        else:
            print("WAKE BRIDGE FAILED")


def main() -> None:
    from PyQt6.QtWidgets import QApplication
    import qasync

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    with loop:
        loop.run_until_complete(run(app))


if __name__ == "__main__":
    main()
