import subprocess
import tempfile
import wave
from pathlib import Path
import numpy as np

exe = Path.home() / ".hero/bin/wake-listener.exe"

for phrase in ["hero", "ok hero", "hey hero"]:
    with tempfile.TemporaryDirectory(prefix="wake-test-") as tmp:
        wav_path = Path(tmp) / "synth.wav"
        ps_cmd = f"Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile('{wav_path}'); $s.Speak('{phrase}.'); $s.Dispose()"
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True, capture_output=True)
        with wave.open(str(wav_path), "rb") as wav:
            rate = wav.getframerate()
            audio = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, wav.getnchannels()).mean(axis=1)
        resampled = np.interp(np.arange(int(len(audio) * 16000 / rate)) * rate / 16000, np.arange(len(audio)), audio).astype("<i2")
        pcm = b"\x00\x00" * 8000 + resampled.tobytes() + b"\x00\x00" * 48000
        p = subprocess.run([str(exe), "hey hero", "en-US", "16000"], input=pcm, capture_output=True, timeout=15)
        out = p.stdout.decode(errors="replace").strip().replace("\n", "; ")
        print(f"Phrase '{phrase}': {out}")

