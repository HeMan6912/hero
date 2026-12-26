"""A/B the burst delivery variants against the trickle control.

    .venv/Scripts/python.exe tests/probe_wake_ab.py
"""
from __future__ import annotations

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
from audio.wake_word import compiler_paths

RATE = 16000
CHUNK = 640


def synthesize(directory: Path) -> np.ndarray:
    output = directory / "synthetic.wav"
    script = ("Add-Type -AssemblyName System.Speech; "
              "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.SetOutputToWaveFile('{str(output)}'); "
              "$s.Speak('hey hero.'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script],
                   check=True, capture_output=True, timeout=30)
    with wave.open(str(output), "rb") as wav:
        rate, width, channels = wav.getframerate(), wav.getsampwidth(), wav.getnchannels()
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        samples = samples.reshape(-1, channels).mean(axis=1)
    return np.interp(np.arange(int(len(samples) * RATE / rate)) * rate / RATE,
                     np.arange(len(samples)), samples).astype("<i2")


def clip(directory: Path) -> np.ndarray:
    speech = synthesize(directory)
    return np.concatenate([np.zeros(8000, dtype="<i2"), speech,
                           np.zeros(int(3.0 * RATE), dtype="<i2")])


def run(exe: Path, audio: np.ndarray, mode: str) -> list[str]:
    process = subprocess.Popen([str(exe), "hey hero", "en-US", str(RATE)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, bufsize=0)
    out: list[str] = []
    threading.Thread(target=lambda: [out.append(r.decode(errors="replace").strip())
                                     for r in iter(process.stdout.readline, b"")],
                     daemon=True).start()
    threading.Thread(target=lambda: iter(process.stderr.readline, b""), daemon=True).start()
    payload = audio.tobytes()
    if mode == "burst_close":
        process.stdin.write(payload)
        process.stdin.close()
    elif mode == "burst_open":
        process.stdin.write(payload)
        time.sleep(8.0)
        process.stdin.close()
    elif mode == "burst_half":
        half = len(payload) // 2
        process.stdin.write(payload[:half])
        time.sleep(2.0)
        process.stdin.write(payload[half:])
        time.sleep(4.0)
        process.stdin.close()
    elif mode == "trickle":
        for index in range(0, len(audio), CHUNK):
            process.stdin.write(audio[index:index + CHUNK].tobytes())
            process.stdin.flush()
            time.sleep(CHUNK / RATE)
        time.sleep(2.0)
        process.stdin.close()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    return out


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="hero-wake-ab-") as tmp:
        directory = Path(tmp)
        audio = clip(directory)
        compiler, assembly = compiler_paths()
        exe = directory / "wake-listener.exe"
        compiled = subprocess.run(
            [str(compiler), "/nologo", "/target:exe", "/platform:anycpu",
             f"/reference:{assembly}", f"/out:{exe}",
             str(ROOT / "audio" / "wake_listener.cs")],
            capture_output=True, timeout=60)
        assert compiled.returncode == 0, compiled.stdout.decode(errors="replace")
        for mode in ("trickle", "burst_close", "burst_open", "burst_half"):
            started = time.time()
            out = run(exe, audio, mode)
            print(f"{mode:12s} {time.time() - started:5.1f}s  {out}")


if __name__ == "__main__":
    main()
