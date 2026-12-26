"""Verify native wake grammar using synthetic speech, never a microphone."""
from __future__ import annotations
import io
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from audio.wake_word import compiler_paths


def main() -> None:
    compiler, assembly = compiler_paths()
    source = Path(__file__).resolve().parent.parent / "audio/wake_listener.cs"
    with tempfile.TemporaryDirectory(prefix="hero-wake-probe-") as tmp:
        exe = Path(tmp) / "wake.exe"
        compiled = subprocess.run([str(compiler), "/nologo", "/target:exe",
            f"/reference:{assembly}", f"/out:{exe}", str(source)],
            capture_output=True, timeout=30)
        if compiled.returncode:
            print(compiled.stdout.decode(errors="replace"))
            raise SystemExit("Wake helper compilation failed")
        probe = subprocess.run([str(exe), "hey hero", "en-US", "16000", "probe"],
                               capture_output=True, timeout=10)
        print("grammar:", probe.stdout.decode().strip())
        assert probe.returncode == 0
        wav_path = Path(tmp) / "synthetic.wav"
        path_literal = str(wav_path).replace("'", "''")
        script = ("Add-Type -AssemblyName System.Speech; "
                  "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SetOutputToWaveFile('{path_literal}'); "
                  "$s.Speak('hey hero.'); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       check=True, capture_output=True, timeout=20)
        with wave.open(str(wav_path), "rb") as wav:
            rate = wav.getframerate()
            width = wav.getsampwidth()
            assert width == 2
            audio = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
            audio = audio.reshape(-1, wav.getnchannels()).mean(axis=1)
        resampled = np.interp(np.arange(int(len(audio) * 16000 / rate)) * rate / 16000,
                              np.arange(len(audio)), audio).astype("<i2")
        pcm = b"\x00\x00" * 8000 + resampled.tobytes() + b"\x00\x00" * 48000
        recognized = subprocess.run([str(exe), "hey hero", "en-US", "16000"],
            input=pcm, capture_output=True, timeout=20)
        output = recognized.stdout.decode(errors="replace")
        print("native events:", output.strip().replace("\n", "; "))
        assert "WAKE:" in output, "Native recognizer did not detect synthetic wake phrase"
        print("WAKE PIPE VERIFIED (synthetic speech)")

if __name__ == "__main__":
    main()
