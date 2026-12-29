"""Context-aware 'Open in Terminal / PowerShell / CMD / VS Code / Antigravity / Cursor' tool.

Reads the exact current folder from the active (or most recent) Windows File
Explorer window via PowerShell Shell.Application COM (zero extra installs),
with optional explicit path override and Desktop fallback.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from tools.tool_registry import ToolContext

log = logging.getLogger(__name__)
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_PS_GET_EXPLORER_DIR = r"""
$ErrorActionPreference = 'SilentlyContinue'
$shell = New-Object -ComObject Shell.Application
$wins = $shell.Windows()
foreach ($w in $wins) {
  try {
    $fn = $w.FullName
    if ($fn -and $fn -match 'explorer\.exe$') {
      $p = $w.Document.Folder.Self.Path
      if ($p -and (Test-Path -LiteralPath $p -PathType Container)) {
        Write-Output $p
        exit 0
      }
    }
  } catch {}
}
"""


def get_active_explorer_dir(timeout: float = 2.5) -> Path | None:
    """Return the current folder path from an open Windows File Explorer window, or None."""
    if os.name != "nt":
        return None
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _PS_GET_EXPLORER_DIR],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        raw = (proc.stdout or "").strip().splitlines()
        if raw:
            p = Path(raw[0].strip())
            if p.is_dir():
                return p
    except Exception as exc:
        log.debug("get_active_explorer_dir failed: %s", exc)
    return None


def _resolve_folder(explicit_path: str = "") -> Path:
    raw = (explicit_path or "").strip().strip('"\'')
    if raw:
        p = Path(os.path.expandvars(os.path.expanduser(raw)))
        if p.is_file():
            return p.parent
        if p.is_dir():
            return p
    exp = get_active_explorer_dir()
    if exp is not None:
        return exp
    # Fallback: user's Desktop (handles OneDrive redirection too)
    for cand in (
        Path.home() / "OneDrive" / "Desktop",
        Path.home() / "Desktop",
        Path.home(),
    ):
        if cand.is_dir():
            return cand
    return Path.cwd()


def _open_in_sync(app: str, path: str = "") -> dict[str, Any]:
    target = (app or "terminal").strip().lower()
    folder = _resolve_folder(path)
    folder_str = str(folder)

    if target == "copy_path":
        try:
            import pyperclip
            pyperclip.copy(folder_str)
        except Exception:
            subprocess.run(["clip.exe"], input=folder_str.encode("utf-16le"), check=False, creationflags=_NO_WINDOW)
        return {
            "path": folder_str,
            "verified": True,
            "final_reply": f"Copied folder path: **`{folder_str}`**",
        }

    if target == "terminal":
        wt = shutil.which("wt") or shutil.which("wt.exe")
        if wt:
            subprocess.Popen([wt, "-d", folder_str], shell=False)
            return {"app": "terminal", "path": folder_str, "verified": True, "final_reply": f"Opened **Windows Terminal** in `{folder_str}`."}
        # Fallback to PowerShell if wt.exe isn't available
        target = "powershell"

    if target == "powershell":
        subprocess.Popen(
            ["powershell.exe", "-NoExit", "-Command", f"Set-Location -LiteralPath '{folder_str.replace(chr(39), chr(39)*2)}'"],
            creationflags=0,
        )
        return {"app": "powershell", "path": folder_str, "verified": True, "final_reply": f"Opened **PowerShell** in `{folder_str}`."}

    if target == "cmd":
        subprocess.Popen(["cmd.exe", "/K", "cd", "/d", folder_str], creationflags=0)
        return {"app": "cmd", "path": folder_str, "verified": True, "final_reply": f"Opened **Command Prompt** in `{folder_str}`."}

    if target in {"vscode", "code", "vs code"}:
        exe = shutil.which("code") or shutil.which("code.cmd")
        if exe:
            subprocess.Popen([exe, folder_str], shell=False)
            return {"app": "vscode", "path": folder_str, "verified": True, "final_reply": f"Opened **VS Code** in `{folder_str}`."}
        return {"error": "VS Code CLI (`code`) was not found on PATH.", "verified": False}

    if target == "antigravity":
        exe = shutil.which("antigravity") or shutil.which("agy")
        if exe:
            subprocess.Popen([exe, folder_str], shell=False)
            return {"app": "antigravity", "path": folder_str, "verified": True, "final_reply": f"Opened **Antigravity** in `{folder_str}`."}
        return {"error": "Antigravity CLI was not found on PATH.", "verified": False}

    if target == "cursor":
        exe = shutil.which("cursor") or shutil.which("cursor.cmd")
        if exe:
            subprocess.Popen([exe, folder_str], shell=False)
            return {"app": "cursor", "path": folder_str, "verified": True, "final_reply": f"Opened **Cursor** in `{folder_str}`."}
        return {"error": "Cursor CLI (`cursor`) was not found on PATH.", "verified": False}

    if target == "explorer":
        subprocess.Popen(["explorer.exe", folder_str], shell=False)
        return {"app": "explorer", "path": folder_str, "verified": True, "final_reply": f"Opened **File Explorer** at `{folder_str}`."}

    return {"error": f"Unsupported target app '{target}'.", "verified": False}


async def open_in_context(
    context: ToolContext | None,
    app: str = "terminal",
    path: str = "",
) -> dict[str, Any]:
    """Open the active File Explorer folder (or explicit path) in Terminal, PowerShell, CMD, VS Code, etc."""
    return await asyncio.to_thread(_open_in_sync, app, path)
