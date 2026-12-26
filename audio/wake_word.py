"""Bounded, local-only Windows keyword process; receives PCM, never records it.

The native helper is compiled with Windows' existing .NET Framework compiler.
No PowerShell execution-policy change, network dependency or ML runtime.

Transport note: the helper is driven through a plain OS pipe from
``subprocess`` rather than ``QProcess``. On Windows, .NET's console stdin
reader stops receiving data after roughly 12 kB on a QProcess-created pipe,
which silently starves the recognizer's audio client. A pipe created by
``subprocess`` delivers every byte and is what the native helper expects.
"""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QTimer, pyqtSignal
from core.config_manager import ConfigManager, VoiceConfig

# Keep the helper invisible; it is a console application.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def compiler_paths() -> tuple[Path, Path]:
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    compiler = windows / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.exists():
        compiler = windows / "Microsoft.NET/Framework/v4.0.30319/csc.exe"
    assemblies = windows / "Microsoft.NET/assembly/GAC_MSIL/System.Speech"
    matches = list(assemblies.glob("*/System.Speech.dll"))
    if not compiler.exists() or not matches:
        raise RuntimeError("Windows speech components are missing. Use the Mic button instead.")
    return compiler, matches[0]


class WakeWordListener(QObject):
    ready = pyqtSignal()
    detected = pyqtSignal()
    error = pyqtSignal(str)
    _failed = pyqtSignal(str)  # raised from the worker threads

    def __init__(self, cfg: VoiceConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._source = Path(__file__).with_name("wake_listener.cs")
        self._exe = ConfigManager.data_dir() / "bin" / "wake-listener.exe"
        self._wanted = False
        self._ready = False
        self._ready_at = 0.0
        self._last_detected_at = 0.0
        self._process: subprocess.Popen | None = None
        self._audio: queue.Queue = queue.Queue(maxsize=64)
        self._compiler = QProcess(self)
        self._compiler.finished.connect(self._compiled)
        self._compiler.errorOccurred.connect(self._compile_failed)
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._startup_timeout)
        self._failed.connect(self._handle_failure)

    def _startup_timeout(self) -> None:
        if self._wanted and not self._ready:
            self.stop()
            self.error.emit("Windows wake recognition took too long to start. Use the Mic button.")

    @property
    def active(self) -> bool:
        return self._ready and self._wanted

    def start(self) -> None:
        if self._wanted:
            return
        self._wanted = True
        self._ready = False
        self._audio = queue.Queue(maxsize=64)
        self._watchdog.start(10000)
        try:
            compiler, assembly = compiler_paths()
            self._exe.parent.mkdir(parents=True, exist_ok=True)
            if self._exe.exists() and self._exe.stat().st_mtime >= self._source.stat().st_mtime:
                self._launch()
                return
            self._compiler.start(str(compiler), [
                "/nologo", "/target:exe", "/platform:anycpu",
                f"/reference:{assembly}", f"/out:{self._exe}", str(self._source),
            ])
        except Exception:
            self._wanted = False
            self.error.emit("Windows speech setup is unavailable. Use Mic or push-to-talk.")

    def _compiled(self, code: int, status) -> None:
        if not self._wanted:
            return
        if code != 0:
            self._wanted = False
            self.error.emit("Could not prepare Windows wake recognition. Use the Mic button.")
            return
        self._launch()

    def _compile_failed(self, error) -> None:
        if self._wanted:
            self._wanted = False
            self.error.emit("Could not start the Windows speech compiler.")

    def _launch(self) -> None:
        if not self._wanted:
            return
        try:
            try:
                import psutil
                for p in psutil.process_iter(['name']):
                    if p.info['name'] and 'wake-listener' in p.info['name'].lower():
                        p.kill()
            except Exception:
                pass
            self._process = subprocess.Popen(
                [str(self._exe), self.cfg.wake_phrase, self.cfg.wake_language,
                 str(self.cfg.sample_rate)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0, creationflags=_NO_WINDOW,
            )
        except Exception:
            self._wanted = False
            self.error.emit("Could not start Windows wake recognition. Use the Mic button.")
            return
        process = self._process
        for target, name in ((self._read_output, "wake-reader"),
                             (self._write_audio, "wake-writer"),
                             (self._drain_stderr, "wake-stderr"),
                             (self._watch_process, "wake-monitor")):
            thread = threading.Thread(target=target, args=(process,), name=name, daemon=True)
            thread.start()

    def _read_output(self, process: subprocess.Popen) -> None:
        try:
            for raw in iter(process.stdout.readline, b""):
                line = raw.decode("ascii", errors="ignore").strip()
                if not line:
                    continue
                if line == "READY":
                    self._ready = True
                    self._ready_at = time.monotonic()
                    self.ready.emit()
                elif line.startswith("WAKE:"):
                    try:
                        confidence = float(line.split(":", 1)[1])
                    except ValueError:
                        continue
                    now = time.monotonic()
                    # Ignore mic-pop false triggers right after stream start and rapid repeats.
                    if (now - self._ready_at) < 1.2 or (now - self._last_detected_at) < 3.0:
                        continue
                    if confidence >= self.cfg.wake_confidence:
                        self._last_detected_at = now
                        self.detected.emit()
                elif line.startswith("ERROR:"):
                    self._failed.emit(
                        "No compatible Windows speech recognizer is available. "
                        "Use Mic or push-to-talk.")
                    return
        except Exception:
            self._failed.emit("Wake recognition stopped. Use Mic or push-to-talk.")

    def _write_audio(self, process: subprocess.Popen) -> None:
        while self._wanted and self._process is process:
            try:
                chunk = self._audio.get(timeout=0.2)
            except queue.Empty:
                continue
            if chunk is None:
                return
            try:
                if process.poll() is not None:
                    return
                process.stdin.write(chunk)
            except Exception:
                return

    def _drain_stderr(self, process: subprocess.Popen) -> None:
        # Keep the child's error pipe empty so it never blocks on a full buffer.
        try:
            for _ in iter(process.stderr.readline, b""):
                pass
        except Exception:
            pass

    def _watch_process(self, process: subprocess.Popen) -> None:
        try:
            process.wait()
        except Exception:
            return
        if self._wanted and self._process is process:
            self._failed.emit("Wake recognition stopped. Toggle Wake to try again.")

    def _handle_failure(self, message: str) -> None:
        if not self._wanted:
            return
        self.stop()
        self.error.emit(message)

    def feed(self, pcm: bytes) -> None:
        if not self.active:
            return
        try:
            self._audio.put_nowait(pcm)
        except queue.Full:
            # Keep the newest audio; stale audio is worthless for a keyword.
            try:
                self._audio.get_nowait()
                self._audio.put_nowait(pcm)
            except (queue.Empty, queue.Full):
                pass

    def stop(self) -> None:
        self._wanted = False
        self._ready = False
        self._watchdog.stop()
        try:
            self._audio.put_nowait(None)
        except queue.Full:
            pass
        process, self._process = self._process, None
        if process is not None:
            for handle in (process.stdin,):
                try:
                    handle.close()
                except Exception:
                    pass
            try:
                process.kill()
            except Exception:
                pass
            try:
                process.wait(timeout=2)
            except Exception:
                pass
