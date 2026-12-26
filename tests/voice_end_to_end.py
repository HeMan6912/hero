"""Live Gemini + local native wake + HUD check, with synthetic audio only.

No physical microphone or keyboard hook is opened. Recognition must end in
editable review, not a chat/tool invocation. Screenshots are explicitly test
fixtures, not recordings from the user.
"""
from __future__ import annotations
import asyncio
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from unittest.mock import patch
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def synthesize(phrase: str, directory: Path) -> np.ndarray:
    output = directory / "synthetic.wav"
    path_literal = str(output).replace("'", "''")
    phrase_literal = phrase.replace("'", "''")
    command = ("Add-Type -AssemblyName System.Speech; "
               "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
               f"$s.SetOutputToWaveFile('{path_literal}'); "
               f"$s.Speak('{phrase_literal}'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", command],
                   check=True, capture_output=True, timeout=25)
    with wave.open(str(output), "rb") as wav:
        rate, width, channels = wav.getframerate(), wav.getsampwidth(), wav.getnchannels()
        assert width == 2
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        samples = samples.reshape(-1, channels).mean(axis=1)
    return np.interp(np.arange(int(len(samples) * 16000 / rate)) * rate / 16000,
                     np.arange(len(samples)), samples).astype(np.int16)


async def wait_state(voice, desired: str, seconds: float = 12) -> None:
    async with asyncio.timeout(seconds):
        while voice.state != desired:
            await asyncio.sleep(0.025)


async def feed(voice, data: np.ndarray) -> None:
    for index in range(0, len(data), 640):
        chunk = data[index:index + 640].reshape(-1, 1)
        voice._audio_callback(chunk, len(chunk), None, None)
        await asyncio.sleep(len(chunk) / 16000)


async def run(app) -> None:
    from core.config_manager import ConfigManager
    from main import HeroApp
    cfg = ConfigManager()  # read key in-process; never prints or writes it
    cfg.config.memory.enabled = False
    cfg.config.voice.tts_enabled = False
    cfg.config.voice.auto_submit = False
    cfg.config.voice.wake_word_enabled = False
    cfg.config.ollama.enabled = False
    with tempfile.TemporaryDirectory(prefix="hero-voice-e2e-") as tmp:
        directory = Path(tmp)
        wake_audio = await asyncio.to_thread(synthesize, "hey hero.", directory)
        command_audio = await asyncio.to_thread(synthesize, "The blue notebook is on the desk.", directory)
        with patch.object(ConfigManager, "data_dir", return_value=directory):
            controller = HeroApp(cfg)
            voice = controller.voice
            def fake_open() -> bool:
                voice._timer.start()
                return True
            voice._open_stream = fake_open
            events = []
            voice.state_changed.connect(events.append)
            errors = []
            voice.error.connect(errors.append)
            sent = []
            controller.window.submitted.connect(lambda text, files: sent.append(text))
            try:
                voice.set_wake_enabled(True)
                await wait_state(voice, "listening")
                await feed(voice, np.zeros(8000, dtype=np.int16))
                await feed(voice, wake_audio)
                # Local recognizer needs a trailing pause to finalize keyword.
                async with asyncio.timeout(8):
                    while voice.state != "recording":
                        await feed(voice, np.zeros(1600, dtype=np.int16))
                await feed(voice, command_audio)
                while voice.state == "recording":
                    await feed(voice, np.zeros(1600, dtype=np.int16))
                await wait_state(voice, "review", seconds=40)
                draft = controller.window.draft_text()
                assert "blue notebook" in draft.lower(), "Unexpected synthetic transcript"
                assert not sent and not controller.router.history, "Voice auto-executed without review"
                assert not errors, errors
                controller.window.show()
                controller.window._sync_height()
                app.processEvents()
                screenshot = ROOT / "tests" / "voice-review-preview.png"
                controller.window.grab().save(str(screenshot))
                print("state path:", " -> ".join(events))
                print("synthetic transcript:", draft)
                print("automatic chat submissions:", len(sent))
                print("screenshot:", screenshot)
                print("VOICE END-TO-END VERIFIED (synthetic audio)")
            except Exception:
                print("failed state path:", " -> ".join(events))
                print("voice errors:", errors)
                print("wake process active:", voice._wake.active,
                      "queued chunks:", voice._wake._audio.qsize())
                raise
            finally:
                voice.stop()
                controller.tts.shutdown()
                controller.file_index.stop()
                controller.memory.close()
                controller.window.close()
                if controller.router._gemini:
                    await controller.router._gemini._client.aio.aclose()
                    controller.router._gemini._client.close()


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
