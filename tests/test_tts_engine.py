"""TTS readback: speech cleanup, bounded synthesis, no orphaned temp files."""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import QApplication

from audio import tts_engine
from audio.tts_engine import TTSEngine, markdown_to_speech
from core.config_manager import VoiceConfig


class MarkdownToSpeechTest(unittest.TestCase):
    def test_code_and_markup_are_stripped(self):
        text = "# Title\n\n- item **bold** and `code`\n\n```py\nprint('x')\n```\n[link](https://x)"
        spoken = markdown_to_speech(text)
        self.assertEqual(spoken, "Title item bold and code (code block omitted) link")

    def test_empty_input(self):
        self.assertEqual(markdown_to_speech("   \n "), "")


class TTSEngineTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _engine(self, enabled=True):
        engine = TTSEngine(VoiceConfig(tts_enabled=enabled))
        # Replace the multimedia player so tests never touch audio hardware.
        engine._player = Mock()
        engine._player.playbackState.return_value = QMediaPlayer.PlaybackState.PlayingState
        self.addCleanup(engine.shutdown)
        return engine

    def _communicate(self, save):
        fake = Mock()
        fake.save = save
        return patch.object(tts_engine.edge_tts, "Communicate", return_value=fake)

    async def test_disabled_engine_does_nothing(self):
        engine = self._engine(enabled=False)
        with self._communicate(AsyncMock()) as comm:
            await engine.speak("hello")
        comm.assert_not_called()
        self.assertEqual(engine._temp_files, [])

    async def test_success_keeps_file_until_shutdown(self):
        engine = self._engine()
        written = []

        async def save(path):
            Path(path).write_bytes(b"mp3")
            written.append(Path(path))

        with self._communicate(AsyncMock(side_effect=save)):
            await engine.speak("hello world")
        self.assertEqual(len(written), 1)
        self.assertTrue(written[0].exists())
        self.assertEqual(engine._current, written[0])
        engine.shutdown()
        self.assertFalse(written[0].exists())
        self.assertEqual(engine._temp_files, [])

    async def test_failed_synthesis_removes_temp_file(self):
        engine = self._engine()
        errors = []
        engine.error.connect(errors.append)
        attempted = []

        async def save(path):
            attempted.append(Path(path))
            raise RuntimeError("network down")

        with self._communicate(AsyncMock(side_effect=save)):
            await engine.speak("hello")
        self.assertEqual(len(attempted), 1)
        self.assertFalse(attempted[0].exists())
        self.assertEqual(engine._temp_files, [])
        self.assertIsNone(engine._current)
        self.assertEqual(len(errors), 1)
        self.assertIn("Voice readback failed", errors[0])

    async def test_timeout_removes_temp_file_and_reports(self):
        engine = self._engine()
        errors = []
        engine.error.connect(errors.append)
        attempted = []

        async def save(path):
            attempted.append(Path(path))
            raise TimeoutError

        with self._communicate(AsyncMock(side_effect=save)):
            await engine.speak("hello")
        self.assertFalse(attempted[0].exists())
        self.assertEqual(engine._temp_files, [])
        self.assertEqual(errors, ["Voice readback timed out."])

    async def test_cancellation_removes_temp_file_and_propagates(self):
        engine = self._engine()
        attempted = []

        async def save(path):
            attempted.append(Path(path))
            raise asyncio.CancelledError

        with self._communicate(AsyncMock(side_effect=save)):
            with self.assertRaises(asyncio.CancelledError):
                await engine.speak("hello")
        self.assertFalse(attempted[0].exists())
        self.assertEqual(engine._temp_files, [])

    async def test_synthesis_runs_under_a_deadline(self):
        engine = self._engine()
        seen = []

        async def save(path):
            Path(path).write_bytes(b"mp3")

        real_timeout = asyncio.timeout

        def spy_timeout(delay):
            seen.append(delay)
            return real_timeout(delay)

        with self._communicate(AsyncMock(side_effect=save)), \
             patch.object(tts_engine.asyncio, "timeout", spy_timeout):
            await engine.speak("hello")
        self.assertTrue(seen and all(0 < d <= 60 for d in seen))

    async def test_lagging_stopped_state_does_not_delete_playing_file(self):
        # Regression: playbackState() still reports Stopped right after play()
        # because Qt state signals are queued. The file must survive.
        engine = self._engine()
        engine._player.playbackState.return_value = QMediaPlayer.PlaybackState.StoppedState
        written = []

        async def save(path):
            Path(path).write_bytes(b"mp3")
            written.append(Path(path))

        with self._communicate(AsyncMock(side_effect=save)):
            await engine.speak("hello")
        self.assertTrue(written[0].exists())
        self.assertEqual(engine._current, written[0])
        # A queued "stopped" signal arriving now must also keep the file and
        # must not clear the player's source.
        engine._on_state(QMediaPlayer.PlaybackState.StoppedState)
        self.assertTrue(written[0].exists())
        engine._player.setSource.assert_called_once()
        engine._player.play.assert_called_once()

    async def test_second_speak_retires_previous_file(self):
        engine = self._engine()
        written = []

        async def save(path):
            Path(path).write_bytes(b"mp3")
            written.append(Path(path))

        with self._communicate(AsyncMock(side_effect=save)):
            await engine.speak("first")
            await engine.speak("second")
        self.assertEqual(len(written), 2)
        self.assertFalse(written[0].exists())
        self.assertTrue(written[1].exists())
        self.assertEqual(engine._current, written[1])
        self.assertEqual(engine._temp_files, [written[1]])

    async def test_force_speaks_even_when_readback_disabled(self):
        engine = self._engine(enabled=False)
        written = []

        async def save(path):
            Path(path).write_bytes(b"mp3")
            written.append(Path(path))

        with self._communicate(AsyncMock(side_effect=save)) as comm:
            await engine.speak("hello", force=True)
        comm.assert_called_once()
        self.assertTrue(written[0].exists())

    async def test_media_error_reports_toast_but_noerror_is_silent(self):
        engine = self._engine()
        errors = []
        engine.error.connect(errors.append)
        engine._on_media_error(QMediaPlayer.Error.NoError, "")
        self.assertEqual(errors, [])
        engine._on_media_error(QMediaPlayer.Error.FormatError, "bad codec")
        self.assertEqual(errors, ["Voice readback could not be played on this PC."])

    async def test_offline_sapi_fallback_speaks_without_error(self):
        engine = TTSEngine(VoiceConfig(tts_enabled=True, offline_tts_fallback=True, tts_rate="+15%"))
        engine._player = Mock()
        engine._player.playbackState.return_value = QMediaPlayer.PlaybackState.StoppedState
        self.addCleanup(engine.shutdown)
        errors = []
        engine.error.connect(errors.append)

        with self._communicate(AsyncMock(side_effect=RuntimeError("offline"))), \
             patch.object(engine, "_speak_sapi_sync") as sapi_mock:
            await engine.speak("Hello offline world")
        sapi_mock.assert_called_once_with("Hello offline world")
        self.assertEqual(errors, [])

    async def test_custom_rate_forwarded_to_edge_tts(self):
        engine = TTSEngine(VoiceConfig(tts_enabled=True, tts_rate="+15%"))
        engine._player = Mock()
        engine._player.playbackState.return_value = QMediaPlayer.PlaybackState.PlayingState
        self.addCleanup(engine.shutdown)

        async def save(path):
            Path(path).write_bytes(b"mp3")

        with self._communicate(AsyncMock(side_effect=save)) as comm:
            await engine.speak("hello faster")
        comm.assert_called_once_with("hello faster", engine.cfg.tts_voice, rate="+15%")


if __name__ == "__main__":
    unittest.main()