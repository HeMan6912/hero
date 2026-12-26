"""Microphone capture, local wake-word detection and cloud-transcription lifecycle.

All control runs on the Qt thread. The PortAudio callback only copies bounded
PCM and updates levels; a 50 ms timer feeds the local keyword process. Only
post-activation audio is handed to Gemini. Audio is never saved to disk.
"""
from __future__ import annotations

import io
import logging
import threading
import wave
from collections import deque

import keyboard
import numpy as np
import sounddevice as sd
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from audio.wake_word import WakeWordListener
from core.config_manager import VoiceConfig

log = logging.getLogger(__name__)


def _normalize_key(name: str) -> str:
    name = name.lower().strip()
    for prefix in ("left ", "right "):
        if name.startswith(prefix):
            name = name[len(prefix):]
    return name


def microphone_devices() -> list[tuple[str, int]]:
    """Stable names, preferring WASAPI rather than duplicate host-API entries."""
    devices = sd.query_devices()
    hosts = sd.query_hostapis()
    ordered = sorted(enumerate(devices), key=lambda item:
        "WASAPI" not in hosts[item[1]["hostapi"]]["name"])
    selected: list[tuple[str, int]] = []
    preferred_host: dict[str, int] = {}
    occurrences: dict[str, int] = {}
    for index, device in ordered:
        if not device["max_input_channels"]:
            continue
        name, host = device["name"], device["hostapi"]
        preferred_host.setdefault(name, host)
        if preferred_host[name] != host:
            continue  # duplicate host-API view of the same friendly name
        occurrences[name] = occurrences.get(name, 0) + 1
        ordinal = occurrences[name]
        label = name if ordinal == 1 else f"{name} [{hosts[host]['name']} #{ordinal}]"
        selected.append((label, index))
    return selected


def select_microphone(name: str = "") -> tuple[str, int]:
    devices = microphone_devices()
    if name:
        for label, index in devices:
            if label == name:
                return label, index
        raise RuntimeError("The selected microphone is disconnected. Choose another microphone.")
    for label, index in devices:
        if "microphone" in label.lower() or "mic array" in label.lower():
            return label, index
    raise RuntimeError("No microphone was found. Choose a recording device explicitly.")


def pcm_to_wav(audio: np.ndarray, sample_rate: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(audio.astype("<i2", copy=False).tobytes())
    return output.getvalue()


class VoiceInput(QObject):
    recording_started = pyqtSignal()
    recording_stopped = pyqtSignal()
    model_loading = pyqtSignal()  # legacy signal; no local model is loaded
    transcribing = pyqtSignal()
    transcript_ready = pyqtSignal(str)
    audio_ready = pyqtSignal(bytes, int)
    state_changed = pyqtSignal(str)
    level_changed = pyqtSignal(float)
    duration_changed = pyqtSignal(float)
    wake_enabled_changed = pyqtSignal(bool)
    live_silence = pyqtSignal()
    error = pyqtSignal(str)
    _command = pyqtSignal(str)

    def __init__(self, cfg: VoiceConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._combo = {_normalize_key(p) for p in cfg.push_to_talk_hotkey.split("+")}
        self._pressed: set[str] = set()
        self._audio_lock = threading.Lock()
        self._stream = None
        self._chunks: list[np.ndarray] = []
        self._wake_pcm: deque[bytes] = deque(maxlen=25)
        self._samples = 0
        self._last_speech = 0
        self._speech_seen = False
        self._level = 0.0
        self._noise_floor = 0.0
        self._recording = False
        self._mode = "click"
        self._last_mode = "click"
        self._state = "idle"
        self._generation = 0
        self._pending: int | None = None
        self._review = False
        self._blocks: set[str] = set()
        self._wake_enabled = False  # even saved settings require explicit opt-in
        self._closed = False
        self._hook = None
        self._wake = WakeWordListener(cfg, self)
        self._wake.ready.connect(self._on_wake_ready)
        # A bound slot, not a lambda: the helper signals from a worker thread
        # and Qt must deliver the activation on the GUI thread.
        self._wake.detected.connect(self._on_wake_detected)
        self._wake.error.connect(self._on_wake_error)
        self._command.connect(self._handle_command)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    @property
    def state(self) -> str:
        return self._state

    @property
    def last_mode(self) -> str:
        return self._last_mode

    @property
    def wake_enabled(self) -> bool:
        return self._wake_enabled

    def reload_config(self) -> None:
        """Re-read mutable hotkeys/settings without recreating the voice object."""
        self._combo = {_normalize_key(p) for p in self.cfg.push_to_talk_hotkey.split("+") if p.strip()}

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.state_changed.emit(state)

    def start(self) -> None:
        if not self.cfg.enabled or self._closed or self._hook is not None:
            return
        try:
            self._hook = keyboard.hook(self._on_key_event)
        except Exception:
            self.error.emit("Voice hotkey is unavailable. The Mic button still works.")
        # A saved wake flag never opens the microphone on its own: listening
        # starts only from an explicit Wake toggle in this session.

    def _on_key_event(self, event) -> None:
        name = _normalize_key(event.name or "")
        if not name:
            return
        if event.event_type == keyboard.KEY_DOWN:
            already_down = name in self._pressed
            self._pressed.add(name)
            if name == "esc" and not already_down:
                self._command.emit("cancel")
            elif name in self._combo and not already_down and self._combo.issubset(self._pressed):
                self._command.emit("hold")
        elif event.event_type == keyboard.KEY_UP:
            self._pressed.discard(name)
            if name in self._combo:
                self._command.emit("release")

    def _handle_command(self, command: str) -> None:
        if command == "hold":
            self._begin_recording("hold")
        elif command == "release" and self._recording and self._mode == "hold":
            self._end_recording()
        elif command == "cancel" and self._state in ("recording", "transcribing"):
            self.cancel()

    def set_wake_enabled(self, enabled: bool) -> None:
        self._wake_enabled = bool(enabled and self.cfg.enabled and not self._closed)
        self.cfg.wake_word_enabled = self._wake_enabled
        self.wake_enabled_changed.emit(self._wake_enabled)
        if not self._wake_enabled:
            self.cancel(resume=False)
        self._refresh_listening()

    def set_blocked(self, reason: str, blocked: bool) -> None:
        if blocked:
            self._blocks.add(reason)
        else:
            self._blocks.discard(reason)
        self._refresh_listening()

    def set_input_device(self, name: str) -> None:
        if self._recording or self._pending is not None:
            self.cancel(resume=False)
        self._wake.stop()
        self._close_stream()
        self.cfg.input_device = name
        self._refresh_listening()

    def toggle_recording(self) -> None:
        if self._recording:
            self._end_recording()
        elif self._state == "transcribing":
            self.cancel()
        else:
            self._begin_recording("click")

    def start_live_recording(self) -> None:
        if self._recording or self._pending is not None:
            return
        if self._review:
            self.complete_review()
        self._begin_recording("live")

    def _open_stream(self) -> bool:
        if self._stream is not None:
            return True
        candidates = [self.cfg.input_device, ""] if self.cfg.input_device else [""]
        last_exc: Exception | None = None
        for idx_pos, dev_name in enumerate(candidates):
            try:
                _name, index = select_microphone(dev_name)
                extra = {}
                devices, hosts = sd.query_devices(), sd.query_hostapis()
                if "WASAPI" in hosts[devices[index]["hostapi"]]["name"] and hasattr(sd, "WasapiSettings"):
                    # Most laptop arrays use 48kHz; Windows resamples in shared
                    # mode so we can capture inexpensive 16kHz PCM without SciPy.
                    extra["extra_settings"] = sd.WasapiSettings(auto_convert=True)
                sd.check_input_settings(device=index, channels=1, dtype="int16",
                                        samplerate=self.cfg.sample_rate, **extra)
                stream = sd.InputStream(
                    device=index, samplerate=self.cfg.sample_rate, channels=1,
                    dtype="int16", blocksize=max(160, self.cfg.sample_rate // 25),
                    callback=self._audio_callback, **extra,
                )
                self._stream = stream
                stream.start()
                self._timer.start()
                if idx_pos > 0:
                    self.cfg.input_device = ""
                return True
            except Exception as exc:
                last_exc = exc
                self._close_stream()
        if last_exc is not None:
            self.error.emit("Microphone unavailable. Check the selected device and Windows microphone access.")
        return False

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        self._timer.stop()
        with self._audio_lock:
            self._wake_pcm.clear()
            self._level = 0.0
        self.level_changed.emit(0)

    def _audio_callback(self, indata, frames, time_info, status) -> None:
        samples = indata.reshape(-1)
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 32768.0
        with self._audio_lock:
            self._level = rms
            if self._recording:
                cap = int(self.cfg.max_record_seconds * self.cfg.sample_rate)
                remaining = cap - self._samples
                if remaining > 0:
                    chunk = samples[:remaining].copy()
                    self._chunks.append(chunk)
                    self._samples += len(chunk)
                    if not self._speech_seen and rms < 0.025:
                        self._noise_floor = rms if self._noise_floor <= 0 else (self._noise_floor * 0.85 + rms * 0.15)
                    eff_threshold = max(self.cfg.speech_threshold, min(0.032, self._noise_floor * 1.6))
                    if rms >= eff_threshold:
                        self._last_speech = self._samples
                        self._speech_seen = True
            elif self._wake.active:
                self._wake_pcm.append(samples.astype("<i2", copy=False).tobytes())

    def _tick(self) -> None:
        with self._audio_lock:
            level = self._level
            duration = self._samples / self.cfg.sample_rate
            silence = (self._samples - self._last_speech) / self.cfg.sample_rate
            speech_seen = self._speech_seen
            pending = list(self._wake_pcm)
            self._wake_pcm.clear()
        if self._recording:
            self.level_changed.emit(min(1.0, level * 12))
            self.duration_changed.emit(duration)
            no_speech_limit = max(8.5, self.cfg.no_speech_timeout) if self._mode == "live" else self.cfg.no_speech_timeout
            silence_gap = min(self.cfg.silence_seconds, 1.35) if self._mode == "live" else self.cfg.silence_seconds
            if duration >= self.cfg.max_record_seconds:
                self._end_recording()
            elif self._mode != "hold" and not speech_seen and duration >= no_speech_limit:
                was_live = self._mode == "live"
                self.cancel()
                if was_live:
                    self.live_silence.emit()
                else:
                    self.error.emit("No speech detected. Try speaking closer to the microphone.")
            elif self._mode != "hold" and speech_seen and silence >= silence_gap:
                self._end_recording()
        else:
            for chunk in pending:
                self._wake.feed(chunk)

    def _begin_recording(self, mode: str = "click") -> None:
        if self._closed or not self.cfg.enabled or self._recording or self._pending is not None:
            return
        if self._blocks:
            self.error.emit("Wait for the current reply before recording another command.")
            return
        self._wake.stop()
        with self._audio_lock:
            self._chunks.clear()
            self._wake_pcm.clear()
            self._samples = self._last_speech = 0
            self._speech_seen = False
            self._noise_floor = 0.0
        if not self._open_stream():
            self._on_wake_error("")
            return
        self._mode = mode
        self._review = False
        with self._audio_lock:
            self._recording = True
        self._set_state("recording")
        self.recording_started.emit()

    def _end_recording(self) -> None:
        if not self._recording:
            return
        self._last_mode = self._mode
        with self._audio_lock:
            self._recording = False
            chunks, self._chunks = self._chunks, []
            speech_seen = self._speech_seen
        self._close_stream()
        self.recording_stopped.emit()
        if not chunks or not speech_seen:
            self._set_state("idle")
            if self._last_mode == "live":
                self.live_silence.emit()
            else:
                self.error.emit("No speech detected. Nothing was uploaded.")
            self._refresh_listening()
            return
        audio = np.concatenate(chunks)
        if len(audio) < self.cfg.min_record_seconds * self.cfg.sample_rate:
            self._set_state("idle")
            if self._last_mode == "live":
                self.live_silence.emit()
            self._refresh_listening()
            return
        self._generation += 1
        self._pending = self._generation
        self._set_state("transcribing")
        self.transcribing.emit()
        self.audio_ready.emit(pcm_to_wav(audio, self.cfg.sample_rate), self._pending)

    def complete_transcription(self, token: int, text: str = "", error: str = "") -> bool:
        if self._closed or token != self._pending:
            return False
        self._pending = None
        if error or not text.strip():
            self._set_state("idle")
            if not error and self._last_mode == "live":
                self.live_silence.emit()
            else:
                self.error.emit(error or "Didn't catch that. Try again.")
            self._refresh_listening()
            return True
        self._review = True
        self._set_state("review")
        self.transcript_ready.emit(text.strip())
        return True

    def complete_review(self) -> None:
        self._review = False
        self._refresh_listening()

    def cancel(self, resume: bool = True) -> None:
        self._generation += 1
        self._pending = None  # ignore late cloud responses
        self._review = False
        was_recording = self._recording
        with self._audio_lock:
            self._recording = False
            self._chunks.clear()
        self._wake.stop()
        self._close_stream()
        if was_recording:
            self.recording_stopped.emit()
        self._set_state("idle")
        if resume:
            self._refresh_listening()

    def _refresh_listening(self) -> None:
        if self._closed or self._recording or self._pending is not None or self._review:
            return
        if self._blocks or not self._wake_enabled:
            self._wake.stop()
            self._close_stream()
            self._set_state("paused" if self._wake_enabled else "idle")
            return
        if not self._open_stream():
            self._on_wake_error("Wake listening could not open the microphone.")
            return
        if not self._wake.active:
            self._set_state("arming")
            self._wake.start()

    def _on_wake_ready(self) -> None:
        self._set_state("listening")

    def _on_wake_detected(self) -> None:
        self._begin_recording("wake")

    def _on_wake_error(self, message: str) -> None:
        self._wake_enabled = False
        self.cfg.wake_word_enabled = False
        self._wake.stop()
        self._close_stream()
        self._set_state("idle")
        self.wake_enabled_changed.emit(False)
        self.error.emit(message)

    def stop(self) -> None:
        self._closed = True
        self._wake_enabled = False
        self.cfg.wake_word_enabled = False
        self.cancel(resume=False)  # quitting NEVER uploads a partial recording
        if self._hook is not None:
            try:
                keyboard.unhook(self._hook)
            except Exception:
                pass
            self._hook = None
        self._pressed.clear()
