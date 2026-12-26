"""Optional neural readback via edge-tts, played with Qt Multimedia.

Markdown is stripped to speakable prose (code blocks are skipped). Synthesis
is async; playback uses QMediaPlayer so no extra audio decoding dependency is
needed on Windows.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
from pathlib import Path

import edge_tts
from PyQt6.QtCore import QObject, QUrl, pyqtSignal
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

from core.config_manager import VoiceConfig

log = logging.getLogger(__name__)

_FENCE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_HEADING = re.compile(r"^#{1,6}\s*", re.MULTILINE)
_EMPHASIS = re.compile(r"(\*\*|__|\*|_)")
_BULLET = re.compile(r"^\s*[-*+]\s+", re.MULTILINE)
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$", re.MULTILINE)


def markdown_to_speech(text: str) -> str:
    from ui.components.markdown_view import latex_to_readable

    text = _FENCE.sub(" (code block omitted) ", text)
    text = latex_to_readable(text)
    text = _IMAGE.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _HEADING.sub("", text)
    text = _TABLE_SEP.sub("", text)
    text = _BULLET.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = text.replace("|", " ")
    return re.sub(r"\s+", " ", text).strip()


class TTSEngine(QObject):
    speaking_changed = pyqtSignal(bool)
    error = pyqtSignal(str)

    def __init__(self, cfg: VoiceConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._player = QMediaPlayer(self)
        self._audio_output = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_output)
        self._player.playbackStateChanged.connect(self._on_state)
        self._player.errorOccurred.connect(self._on_media_error)
        self._temp_files: list[Path] = []
        self._current: Path | None = None
        self._sapi_speaking = False
        self._sapi_voice = None

    @property
    def speaking(self) -> bool:
        return self._sapi_speaking or (
            self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )

    def _speak_sapi_sync(self, text: str) -> None:
        if os.name != "nt":
            raise RuntimeError("Windows SAPI is only available on Windows.")
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            self._sapi_voice = voice
            rate_str = getattr(self.cfg, "tts_rate", "+0%")
            try:
                pct = int(rate_str.rstrip("%"))
                voice.Rate = max(-10, min(10, int(round(pct / 10))))
            except Exception:
                pass
            # 0 = synchronous inside worker thread so speaking_changed stays accurate
            voice.Speak(text, 0)
        finally:
            self._sapi_voice = None
            pythoncom.CoUninitialize()

    async def _try_offline_fallback(self, spoken: str) -> bool:
        if not getattr(self.cfg, "offline_tts_fallback", False):
            return False
        try:
            self._sapi_speaking = True
            self.speaking_changed.emit(True)
            await asyncio.to_thread(self._speak_sapi_sync, spoken)
            return True
        except asyncio.CancelledError:
            self._stop_sapi()
            raise
        except Exception as exc:
            log.warning("Offline SAPI TTS fallback failed: %s", exc)
            return False
        finally:
            self._sapi_speaking = False
            self.speaking_changed.emit(False)

    def _stop_sapi(self) -> None:
        voice = self._sapi_voice
        if voice is not None:
            try:
                # 2 = SVSFPurgeBeforeSpeak
                voice.Speak("", 2)
            except Exception:
                pass

    async def speak(self, text: str, *, force: bool = False) -> None:
        # ``force`` is for explicit user requests (e.g. "read this aloud"),
        # which speak even when automatic reply readback is switched off.
        if not self.cfg.tts_enabled and not force:
            return
        spoken = markdown_to_speech(text)
        if not spoken:
            return
        self.stop()
        self._retire_current()
        path: Path | None = None
        try:
            handle = tempfile.NamedTemporaryFile(
                prefix="hero-tts-", suffix=".mp3", delete=False
            )
            path = Path(handle.name)
            handle.close()
            # Track immediately: a failed/cancelled synthesis must not orphan it.
            self._temp_files.append(path)
            rate = getattr(self.cfg, "tts_rate", "+0%")
            if rate and rate != "+0%":
                communicate = edge_tts.Communicate(spoken, self.cfg.tts_voice, rate=rate)
            else:
                communicate = edge_tts.Communicate(spoken, self.cfg.tts_voice)
            async with asyncio.timeout(30.0):
                await communicate.save(str(path))
            self._current = path
            self._player.setSource(QUrl.fromLocalFile(str(path)))
            self._player.play()
            # No prune here: playback state changes are queued, so the player
            # may still report "stopped" while it is starting. Pruning now
            # would delete the very file that is about to be played.
        except asyncio.CancelledError:
            self._discard_partial(path)
            raise
        except TimeoutError:
            self._discard_partial(path)
            log.warning("TTS synthesis timed out")
            if not await self._try_offline_fallback(spoken):
                self.error.emit("Voice readback timed out.")
        except Exception as exc:
            self._discard_partial(path)
            log.warning("TTS failed: %s", exc)
            if not await self._try_offline_fallback(spoken):
                self.error.emit(f"Voice readback failed: {exc}")

    def _retire_current(self) -> None:
        """Drop the previous readback's file once playback has been stopped."""
        path, self._current = self._current, None
        if path is None:
            return
        if path in self._temp_files:
            self._temp_files.remove(path)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            # Still held by the player; a later prune will retry.
            self._temp_files.append(path)

    def _discard_partial(self, path: Path | None) -> None:
        if path is None or path == self._current:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        if path in self._temp_files:
            self._temp_files.remove(path)

    def stop(self) -> None:
        self._stop_sapi()
        if self._player.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
            self._player.stop()

    def set_enabled(self, enabled: bool) -> None:
        self.cfg.tts_enabled = enabled
        if not enabled:
            self.stop()

    def _on_state(self, state: QMediaPlayer.PlaybackState) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.speaking_changed.emit(playing)
        if not playing:
            # Never clear the source here: a queued "stopped" signal from a
            # previous readback could arrive after a newer one already set its
            # source, and would kill the new playback. Prune retired files only.
            self._prune_temp_files()

    def _on_media_error(self, error, message: str = "") -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        log.warning("Audio playback error: %s (%s)", message, error)
        self.error.emit("Voice readback could not be played on this PC.")

    def _prune_temp_files(self) -> None:
        keep: list[Path] = []
        for path in self._temp_files:
            # The current file must survive until playback actually ends or a
            # newer readback replaces it — never judge that by the instantaneous
            # player state, which lags behind play()/stop() calls.
            if path == self._current:
                keep.append(path)
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                keep.append(path)
        self._temp_files = keep

    def shutdown(self) -> None:
        self.stop()
        self._player.setSource(QUrl())
        for path in self._temp_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self._temp_files.clear()