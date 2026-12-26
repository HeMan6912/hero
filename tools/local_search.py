"""High-speed recursive file indexing over user folders, backed by SQLite.

A daemon thread builds/refreshes the index in the background so searches stay
instant. Queries match all whitespace-separated tokens against file names.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from core.config_manager import ToolsConfig
from tools.tool_registry import ToolContext, safety_guards_enabled

log = logging.getLogger(__name__)

SKIP_DIRS = {
    "$recycle.bin",
    "system volume information",
    "node_modules",
    ".git",
    "__pycache__",
    "venv",
    ".venv",
    ".idea",
    ".vscode",
    "appdata",
}


def default_search_roots() -> list[Path]:
    home = Path.home()
    roots = [home / "Documents", home / "Downloads", home / "Desktop"]
    return [root for root in roots if root.is_dir()]


def _dedupe_roots(roots: list[Path]) -> list[Path]:
    """Drop roots already covered by an ancestor root to avoid double-walking."""
    resolved: list[Path] = []
    for root in sorted((r.resolve() for r in roots), key=lambda p: len(p.parts)):
        if any(parent in root.parents or parent == root for parent in resolved):
            continue
        resolved.append(root)
    return resolved


class LocalFileIndex:
    def __init__(self, cfg: ToolsConfig, data_dir: Path) -> None:
        self.cfg = cfg
        raw_roots = (
            [Path(p).expanduser() for p in cfg.search_roots if Path(p).expanduser().is_dir()]
            or default_search_roots()
        )
        self.roots = _dedupe_roots(raw_roots)
        self._db_path = data_dir / "file_index.db"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._closed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._scanning = False
        with self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA temp_store=MEMORY")
            self._conn.execute("PRAGMA cache_size=-4000")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    name_lower TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_files_name ON files(name_lower);
                CREATE TABLE IF NOT EXISTS index_state (
                    root TEXT PRIMARY KEY,
                    scanned_at REAL NOT NULL,
                    file_count INTEGER NOT NULL
                );
                """
            )

    @property
    def scanning(self) -> bool:
        return self._scanning

    def start_background_index(self, max_age_seconds: float = 900.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            rows = self._conn.execute(
                "SELECT root, scanned_at FROM index_state"
            ).fetchall()
        scanned = {root: ts for root, ts in rows}
        now = time.time()
        stale = [
            root for root in self.roots if now - scanned.get(str(root), 0) > max_age_seconds
        ]
        if not stale:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._scan_roots, args=(stale,), daemon=True, name="hero-index"
        )
        self._thread.start()

    def _walk_scandir(self, directory: Path, batch: list[tuple], counter: list[int]) -> None:
        """Recursively scan via os.scandir so Windows reuses directory-entry stat info."""
        if self._stop.is_set() or counter[1] >= self.cfg.max_index_files:
            return
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError:
            return
        subdirs: list[Path] = []
        for entry in entries:
            if self._stop.is_set() or counter[1] >= self.cfg.max_index_files:
                break
            name = entry.name
            if name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if name.lower() not in SKIP_DIRS:
                    subdirs.append(Path(entry.path))
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            ext = Path(name).suffix.lower().lstrip(".")
            batch.append((entry.path, name, name.lower(), ext, st.st_size, st.st_mtime))
            counter[0] += 1
            counter[1] += 1
            if len(batch) >= 500:
                self._write_batch(batch)
                batch.clear()
        for sub in subdirs:
            if self._stop.is_set() or counter[1] >= self.cfg.max_index_files:
                break
            self._walk_scandir(sub, batch, counter)

    def _scan_roots(self, roots: list[Path]) -> None:
        self._scanning = True
        total_box = [0, 0]  # [per-root count, overall total]
        try:
            for root in roots:
                if self._stop.is_set() or total_box[1] >= self.cfg.max_index_files:
                    break
                total_box[0] = 0
                batch: list[tuple] = []
                self._walk_scandir(root, batch, total_box)
                if batch:
                    self._write_batch(batch)
                if not self._closed:
                    with self._lock, self._conn:
                        self._conn.execute(
                            "INSERT INTO index_state(root, scanned_at, file_count) "
                            "VALUES (?, ?, ?) ON CONFLICT(root) DO UPDATE SET "
                            "scanned_at=excluded.scanned_at, file_count=excluded.file_count",
                            (str(root), time.time(), total_box[0]),
                        )
                log.info("Indexed %d files under %s", total_box[0], root)
        except Exception:
            log.exception("Background indexing failed")
        finally:
            self._scanning = False

    def _write_batch(self, batch: list[tuple]) -> None:
        if self._closed:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO files(path, name, name_lower, ext, size, mtime) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                batch,
            )

    def search_sync(
        self, query: str, extension: str | None = None, limit: int | None = None
    ) -> dict:
        if self._closed:
            return {"matches": [], "match_count": 0, "indexed_files": 0, "indexing_in_progress": False}
        tokens = [token.lower() for token in query.split() if token.strip()]
        if not tokens:
            return {"matches": [], "note": "Empty query."}
        limit = limit or self.cfg.max_search_results
        clauses = ["name_lower LIKE ?" for _ in tokens]
        params: list = [f"%{token}%" for token in tokens]
        if extension:
            clauses.append("ext = ?")
            params.append(extension.lower().lstrip("."))
        sql = (
            "SELECT path, name, size, mtime FROM files WHERE "
            + " AND ".join(clauses)
            + " ORDER BY CASE WHEN name_lower = ? THEN 0 "
            "WHEN name_lower LIKE ? THEN 1 ELSE 2 END, mtime DESC LIMIT ?"
        )
        params.extend([query.lower(), f"{query.lower()}%", limit * 2])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            indexed = self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]

        matches = []
        stale_paths: list[tuple[str]] = []
        for path, name, size, mtime in rows:
            if not Path(path).exists():
                stale_paths.append((path,))
                continue
            matches.append(
                {
                    "name": name,
                    "path": path,
                    "size_kb": round(size / 1024, 1),
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)),
                }
            )
            if len(matches) >= limit:
                break
        if stale_paths and not self._closed:
            with self._lock, self._conn:
                self._conn.executemany("DELETE FROM files WHERE path = ?", stale_paths)
        return {
            "matches": matches,
            "match_count": len(matches),
            "indexed_files": max(0, indexed - len(stale_paths)),
            "indexing_in_progress": self._scanning,
            "search_roots": [str(root) for root in self.roots],
        }

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()


def _search_reply(query: str, result: dict) -> str:
    if not query.strip():
        return "Give me a file name or a few words to search for."
    matches = result.get("matches", [])
    building = " (the file index is still building, so results may be incomplete)" if result.get("indexing_in_progress") else ""
    if not matches:
        return f"No indexed files match \"{query}\"{building}."
    names = "; ".join(m["name"] for m in matches[:3])
    extra = len(matches) - min(3, len(matches))
    return (f"Found {len(matches)} file(s) for \"{query}\": {names}"
            + (f"; and {extra} more" if extra > 0 else "") + building + ".")


def make_search_handler(index: LocalFileIndex):
    async def search_local_files(
        context: ToolContext, query: str, extension: str | None = None
    ) -> dict:
        index.start_background_index()
        result = await asyncio.to_thread(index.search_sync, query, extension)
        result["final_reply"] = _search_reply(query, result)
        return result

    return search_local_files


_BLOCKED_FILE_TOKENS = {
    ".env", ".pem", ".key", ".pfx", ".p12", "id_rsa", "id_ed25519",
    "cookies", "login data", "web data", "sam", "system",
}


def _extract_docx_lines(resolved: Path) -> list[str]:
    import xml.etree.ElementTree as ET
    import zipfile

    with zipfile.ZipFile(resolved, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return []
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    lines: list[str] = []
    for para in root.iter():
        if para.tag.endswith("}p"):
            chunks = [el.text for el in para.iter() if el.tag.endswith("}t") and el.text]
            joined = "".join(chunks).strip()
            if joined:
                lines.append(joined)
    return lines


def _extract_pdf_lines(resolved: Path) -> list[str]:
    import zlib

    raw = resolved.read_bytes()
    texts: list[str] = []
    # Collect both raw streams and zlib-compressed FlateDecode streams cleanly.
    chunks: list[bytes] = [raw]
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", raw, flags=re.DOTALL):
        stream_data = match.group(1)
        chunks.append(stream_data)
        try:
            chunks.append(zlib.decompress(stream_data))
        except Exception:
            pass
    for chunk in chunks:
        decoded = chunk.decode("latin-1", errors="ignore")
        for obj in re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", decoded):
            cleaned = re.sub(r"\\([()\\])", r"\1", obj).strip()
            if cleaned and any(c.isalnum() for c in cleaned):
                texts.append(cleaned)
    return " ".join(texts).splitlines() if texts else []


def _read_local_file_sync(
    path_str: str,
    start_line: int,
    max_lines: int,
    doc_reader_enabled: bool = True,
    allow_sensitive: bool = False,
) -> dict:
    raw = (path_str or "").strip().strip('"').strip("'")
    if not raw:
        return {"error": "Provide a file path to read."}
    target = Path(os.path.expandvars(raw)).expanduser()
    if not target.is_absolute():
        target = Path.home() / target
    try:
        resolved = target.resolve()
    except OSError as exc:
        return {"error": f"Invalid file path: {exc}"}

    low_name = resolved.name.lower()
    if not allow_sensitive and (
        low_name in _BLOCKED_FILE_TOKENS or any(low_name.endswith(ext) for ext in (".pem", ".key", ".pfx", ".p12"))
    ):
        return {"error": f"Blocked reading potentially sensitive file: {resolved.name}"}
    if not resolved.exists() or not resolved.is_file():
        return {"error": f"File not found: {resolved}"}

    start = max(1, int(start_line or 1))
    count = max(1, min(200, int(max_lines or 120)))
    ext = resolved.suffix.lower()
    try:
        if ext in {".docx", ".pdf"}:
            if not doc_reader_enabled:
                return {"error": "Document reader (.docx/.pdf) is disabled in Settings -> Features."}
            lines = _extract_docx_lines(resolved) if ext == ".docx" else _extract_pdf_lines(resolved)
            if not lines:
                return {
                    "error": (
                        f"Could not extract embedded text from {resolved.name}. "
                        "If it is a scanned PDF, open it and say 'read screen' or 'explain screen'."
                    )
                }
        else:
            with resolved.open("rb") as fh:
                head = fh.read(2048)
            if b"\x00" in head:
                return {"error": f"{resolved.name} appears to be a binary file ({resolved.stat().st_size} bytes)."}
            lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"error": f"Could not read file: {exc}"}
    except Exception as exc:
        return {"error": f"Could not parse {resolved.name}: {exc}"}

    total = len(lines)
    slice_lines = lines[start - 1 : start - 1 + count]
    numbered = "\n".join(f"{idx}: {ln}" for idx, ln in enumerate(slice_lines, start))
    truncated = len(numbered) > 12000 or (start - 1 + len(slice_lines)) < total
    if len(numbered) > 12000:
        numbered = numbered[:12000] + "\n... [truncated]"
    return {
        "path": str(resolved),
        "start_line": start,
        "end_line": start + len(slice_lines) - 1 if slice_lines else start - 1,
        "total_lines": total,
        "truncated": truncated,
        "content": numbered,
        "final_reply": (
            f"**{resolved.name}** (lines {start}–{start + max(0, len(slice_lines) - 1)} of {total}):\n"
            f"```\n{numbered}\n```"
        ),
    }


async def read_local_file(
    context: ToolContext, path: str, start_line: int = 1, max_lines: int = 120
) -> dict:
    """Safely read numbered text/code/DOCX/PDF lines from a local file without running anything."""
    features = getattr(context, "features", None)
    doc_enabled = bool(getattr(features, "doc_reader", True))
    allow_sensitive = not safety_guards_enabled(context)
    return await asyncio.to_thread(
        _read_local_file_sync, path, start_line, max_lines, doc_enabled, allow_sensitive
    )