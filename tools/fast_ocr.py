"""Zero-download Local Fast-OCR label finder using Windows 11 built-in Windows.Media.Ocr.

Provides fast offline text-to-coordinate lookup so Hero can click labeled UI
elements even when UIA doesn't expose them — BEFORE falling back to cloud
Gemini Vision (zero downloads, zero API cost).
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import mss
from PIL import Image

log = logging.getLogger(__name__)

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_PS_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ImgPath = $env:HERO_OCR_IMG
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

function Await($Op, [Type]$Type) {
  $m = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } |
    Select-Object -First 1
  $task = $m.MakeGenericMethod($Type).Invoke($null, @($Op))
  $task.Wait()
  return $task.Result
}

$lang = [Windows.Globalization.Language]::new('en-US')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
if (-not $engine) { Write-Output '[]'; exit 0 }

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

$items = @()
foreach ($line in $result.Lines) {
  foreach ($w in $line.Words) {
    $r = $w.BoundingRect
    $items += [pscustomobject]@{
      t = [string]$w.Text
      x = [int][math]::Round($r.X)
      y = [int][math]::Round($r.Y)
      w = [int][math]::Round($r.Width)
      h = [int][math]::Round($r.Height)
    }
  }
}
$items | ConvertTo-Json -Compress
"""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def read_ocr_words(image_path: str | Path, timeout: float = 4.0) -> list[dict[str, Any]]:
    """Run Windows built-in OCR on an image file and return [{t, x, y, w, h}, ...]."""
    if os.name != "nt":
        return []
    p = Path(image_path)
    if not p.is_file():
        return []
    try:
        env = dict(os.environ)
        env["HERO_OCR_IMG"] = str(p.resolve())
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _PS_OCR_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode != 0:
            return []
        raw = (proc.stdout or "").strip()
        if not raw or raw == "[]":
            return []
        data = json.loads(raw, strict=False)
        if isinstance(data, dict):
            return [data]
        return [d for d in data if isinstance(d, dict) and d.get("t")]
    except Exception as exc:
        log.debug("Windows OCR failed: %s", exc)
        return []


def match_ocr_words(words: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    """Find the unambiguous exact/phrase center for ``query`` in OCR word boxes."""
    q = _norm(query)
    if not q or not words:
        return None
    q_tokens = q.split()
    hits: list[dict[str, Any]] = []

    if len(q_tokens) == 1:
        tok = q_tokens[0]
        for w in words:
            wt = _norm(str(w.get("t") or ""))
            if wt == tok:
                cx = int(w["x"]) + int(w["w"]) // 2
                cy = int(w["y"]) + int(w["h"]) // 2
                hits.append({"x": cx, "y": cy, "label": str(w["t"]), "source": "win_ocr"})
    else:
        norm_words = [_norm(str(w.get("t") or "")) for w in words]
        n = len(q_tokens)
        for i in range(len(norm_words) - n + 1):
            if norm_words[i : i + n] == q_tokens:
                group = words[i : i + n]
                x0 = min(int(g["x"]) for g in group)
                y0 = min(int(g["y"]) for g in group)
                x1 = max(int(g["x"]) + int(g["w"]) for g in group)
                y1 = max(int(g["y"]) + int(g["h"]) for g in group)
                hits.append({
                    "x": (x0 + x1) // 2,
                    "y": (y0 + y1) // 2,
                    "label": " ".join(str(g["t"]) for g in group),
                    "source": "win_ocr",
                })

    # Only accept unambiguous single match (or if exact match is unique) to avoid misclicks.
    if len(hits) == 1:
        return hits[0]
    return None


def find_ocr_label(query: str, timeout: float = 4.0) -> dict[str, Any] | None:
    """Capture the virtual desktop into a temp PNG, run Windows OCR, and return {x, y, label}."""
    if os.name != "nt" or not (query or "").strip():
        return None
    from tools.native_win32 import ensure_dpi_aware

    ensure_dpi_aware()
    tmp_path: Path | None = None
    try:
        with mss.MSS() as sct:
            mon = sct.monitors[0]
            left, top = int(mon["left"]), int(mon["top"])
            shot = sct.grab(mon)
            im = Image.frombytes("RGB", shot.size, shot.rgb)
        fd, name = tempfile.mkstemp(prefix="hero_ocr_", suffix=".png")
        os.close(fd)
        tmp_path = Path(name)
        im.save(tmp_path, format="PNG")
        words = read_ocr_words(tmp_path, timeout=timeout)
        hit = match_ocr_words(words, query)
        if hit is not None:
            hit["x"] += left
            hit["y"] += top
            return hit
        return None
    except Exception as exc:
        log.debug("find_ocr_label failed: %s", exc)
        return None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
