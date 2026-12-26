"""Persistent local memory: SQLite session log + ChromaDB semantic recall.

The embedding stack (sentence-transformers / chromadb) is heavy, so it is
initialized lazily on a worker thread the first time recall is needed. If it
is unavailable, recall degrades to a SQLite keyword search instead of failing.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from core.config_manager import MemoryConfig

log = logging.getLogger(__name__)

_ENCODER_CACHE: dict = {}
_ENCODER_LOCK = threading.Lock()


def _get_encoder(model_name: str):
    """One SentenceTransformer per model name, shared with Chroma callbacks."""
    with _ENCODER_LOCK:
        if model_name not in _ENCODER_CACHE:
            from sentence_transformers import SentenceTransformer

            _ENCODER_CACHE[model_name] = SentenceTransformer(model_name, device="cpu")
        return _ENCODER_CACHE[model_name]


class MemoryStore:
    def __init__(self, cfg: MemoryConfig, data_dir: Path) -> None:
        self.cfg = cfg
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = data_dir / "hero.db"
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._db_lock = threading.Lock()
        self._closed = False
        self._init_schema()
        self.session_id = ""
        self.new_session()
        self._vector_lock = threading.RLock()
        self._collection = None
        self._client = None
        self._ef = None
        self._vector_failed = False

    def _init_schema(self) -> None:
        with self._db_lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA temp_store=MEMORY")
            self._conn.execute("PRAGMA cache_size=-4000")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    started_at REAL NOT NULL,
                    title TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session
                    ON messages(session_id);
                CREATE TABLE IF NOT EXISTS facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL DEFAULT 'note',
                    text TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clipboard_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS macros (
                    trigger TEXT PRIMARY KEY,
                    command TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS learned_patterns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    phrase TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL DEFAULT '{}',
                    sequence_json TEXT NOT NULL DEFAULT '',
                    app_context TEXT NOT NULL DEFAULT '',
                    hits INTEGER NOT NULL DEFAULT 1,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    last_ok INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL,
                    UNIQUE(phrase, app_context)
                );
                """
            )
            cols = {
                row[1]
                for row in self._conn.execute("PRAGMA table_info(learned_patterns)").fetchall()
            }
            if "sequence_json" not in cols:
                self._conn.execute(
                    "ALTER TABLE learned_patterns ADD COLUMN sequence_json TEXT NOT NULL DEFAULT ''"
                )
            if "confidence" not in cols:
                self._conn.execute(
                    "ALTER TABLE learned_patterns ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0"
                )

    def new_session(self) -> str:
        self.session_id = uuid.uuid4().hex
        with self._db_lock, self._conn:
            self._conn.execute(
                "INSERT INTO sessions(id, started_at) VALUES (?, ?)",
                (self.session_id, time.time()),
            )
        return self.session_id

    def store_message(self, role: str, content: str) -> None:
        if not content or self._closed:
            return
        with self._db_lock:
            if self._closed:
                return
            now = time.time()
            with self._conn:
                self._conn.execute(
                    "INSERT INTO messages(session_id, role, content, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (self.session_id, role, content, now),
                )
                if role == "user":
                    snippet = " ".join(content.split())[:80]
                    self._conn.execute(
                        "UPDATE sessions SET title = ? WHERE id = ? AND title = ''",
                        (snippet, self.session_id),
                    )

    def list_sessions(self, limit: int = 30) -> list[dict]:
        """Return recent non-empty chat sessions ordered by latest activity."""
        if self._closed:
            return []
        with self._db_lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                """
                SELECT s.id, s.title, s.started_at,
                       MAX(m.created_at) AS last_at,
                       COUNT(m.id) AS msg_count
                FROM sessions s
                JOIN messages m ON m.session_id = s.id
                WHERE m.role IN ('user', 'assistant')
                GROUP BY s.id
                ORDER BY last_at DESC, MAX(m.id) DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        out: list[dict] = []
        for sid, title, started_at, last_at, msg_count in rows:
            clean_title = (title or "").strip()
            if not clean_title:
                first = self.get_session_messages(sid, limit=1)
                clean_title = " ".join((first[0]["content"] if first else "Chat").split())[:80]
            out.append(
                {
                    "id": sid,
                    "title": clean_title or "Untitled chat",
                    "started_at": started_at,
                    "last_at": last_at,
                    "message_count": msg_count,
                    "active": sid == self.session_id,
                }
            )
        return out

    def get_session_messages(self, session_id: str, limit: int = 200) -> list[dict]:
        """Return ordered user/assistant messages for a given session."""
        if self._closed or not session_id:
            return []
        with self._db_lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                """
                SELECT role, content, created_at
                FROM messages
                WHERE session_id = ? AND role IN ('user', 'assistant')
                ORDER BY id ASC
                LIMIT ?
                """,
                (session_id, max(1, limit)),
            ).fetchall()
        return [
            {"role": role, "content": content, "created_at": created_at}
            for role, content, created_at in rows
        ]

    def load_session(self, session_id: str) -> list[dict]:
        """Switch the active session_id and return its stored messages."""
        if self._closed or not session_id:
            return []
        with self._db_lock:
            if self._closed:
                return []
            exists = self._conn.execute(
                "SELECT 1 FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if exists is None:
                return []
            self.session_id = session_id
        return self.get_session_messages(session_id)

    def delete_session(self, session_id: str) -> bool:
        """Delete a stored session and its messages."""
        if self._closed or not session_id:
            return False
        deleted_active = False
        with self._db_lock:
            if self._closed:
                return False
            with self._conn:
                self._conn.execute(
                    "DELETE FROM messages WHERE session_id = ?", (session_id,)
                )
                cur = self._conn.execute(
                    "DELETE FROM sessions WHERE id = ?", (session_id,)
                )
                removed = cur.rowcount > 0
                deleted_active = removed and (session_id == self.session_id)
        if deleted_active:
            self.new_session()
        return removed

    def clear_chat_history(self) -> int:
        """Delete all saved chat sessions and messages while keeping permanent facts."""
        if self._closed:
            return 0
        with self._db_lock:
            if self._closed:
                return 0
            with self._conn:
                cur = self._conn.execute("DELETE FROM messages")
                self._conn.execute("DELETE FROM sessions")
                count = cur.rowcount or 0
        self.new_session()
        return count

    def remember_fact(self, key: str, value: str) -> None:
        if self._closed:
            return
        with self._db_lock:
            if self._closed:
                return
            with self._conn:
                self._conn.execute(
                    "INSERT INTO facts(key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (key, value, time.time()),
                )

    def get_facts(self) -> dict[str, str]:
        if self._closed:
            return {}
        with self._db_lock:
            if self._closed:
                return {}
            rows = self._conn.execute("SELECT key, value FROM facts").fetchall()
        return {key: value for key, value in rows}

    def forget_fact(self, key: str) -> bool:
        if self._closed:
            return False
        with self._db_lock:
            if self._closed:
                return False
            with self._conn:
                cur = self._conn.execute("DELETE FROM facts WHERE key = ?", (key,))
                return cur.rowcount > 0

    def add_note(self, text: str, kind: str = "note") -> dict:
        clean = " ".join((text or "").split())
        if not clean or self._closed:
            return {}
        norm_kind = "todo" if kind == "todo" else "note"
        now = time.time()
        with self._db_lock:
            if self._closed:
                return {}
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO notes(kind, text, done, created_at) VALUES (?, ?, 0, ?)",
                    (norm_kind, clean, now),
                )
                nid = int(cur.lastrowid)
        return {"id": nid, "kind": norm_kind, "text": clean, "done": False, "created_at": now}

    def list_notes(self, include_done: bool = True) -> list[dict]:
        if self._closed:
            return []
        with self._db_lock:
            if self._closed:
                return []
            sql = "SELECT id, kind, text, done, created_at FROM notes"
            if not include_done:
                sql += " WHERE done = 0"
            sql += " ORDER BY done ASC, id DESC LIMIT 50"
            rows = self._conn.execute(sql).fetchall()
        return [
            {"id": nid, "kind": kind, "text": txt, "done": bool(done), "created_at": ts}
            for nid, kind, txt, done, ts in rows
        ]

    def mark_note_done(self, item: str) -> dict | None:
        if self._closed or not (item or "").strip():
            return None
        key = item.strip()
        with self._db_lock:
            if self._closed:
                return None
            row = (
                self._conn.execute(
                    "SELECT id, kind, text FROM notes WHERE id = ?", (int(key),)
                ).fetchone()
                if key.isdigit()
                else self._conn.execute(
                    "SELECT id, kind, text FROM notes WHERE done = 0 AND LOWER(text) LIKE ? ORDER BY id DESC LIMIT 1",
                    (f"%{key.lower()}%",),
                ).fetchone()
            )
            if row is None:
                return None
            nid, kind, txt = row
            with self._conn:
                self._conn.execute("UPDATE notes SET done = 1 WHERE id = ?", (nid,))
        return {"id": nid, "kind": kind, "text": txt, "done": True}

    def delete_note(self, item: str) -> bool:
        if self._closed or not (item or "").strip():
            return False
        key = item.strip()
        with self._db_lock:
            if self._closed:
                return False
            row = (
                self._conn.execute("SELECT id FROM notes WHERE id = ?", (int(key),)).fetchone()
                if key.isdigit()
                else self._conn.execute(
                    "SELECT id FROM notes WHERE LOWER(text) LIKE ? ORDER BY id DESC LIMIT 1",
                    (f"%{key.lower()}%",),
                ).fetchone()
            )
            if row is None:
                return False
            with self._conn:
                cur = self._conn.execute("DELETE FROM notes WHERE id = ?", (row[0],))
                return cur.rowcount > 0

    def clear_done_notes(self) -> int:
        if self._closed:
            return 0
        with self._db_lock:
            if self._closed:
                return 0
            with self._conn:
                cur = self._conn.execute("DELETE FROM notes WHERE done = 1")
                return cur.rowcount or 0

    def record_clipboard(self, text: str, max_items: int = 30) -> bool:
        clean = (text or "")[:8000]
        if not clean.strip() or self._closed:
            return False
        with self._db_lock:
            if self._closed:
                return False
            last = self._conn.execute(
                "SELECT text FROM clipboard_history ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if last is not None and last[0] == clean:
                return False
            with self._conn:
                self._conn.execute(
                    "INSERT INTO clipboard_history(text, created_at) VALUES (?, ?)",
                    (clean, time.time()),
                )
                self._conn.execute(
                    "DELETE FROM clipboard_history WHERE id NOT IN "
                    "(SELECT id FROM clipboard_history ORDER BY id DESC LIMIT ?)",
                    (max(5, max_items),),
                )
        return True

    def list_clipboard(self, limit: int = 20) -> list[dict]:
        if self._closed:
            return []
        with self._db_lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                "SELECT id, text, created_at FROM clipboard_history ORDER BY id DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
        return [
            {"index": i + 1, "id": cid, "text": txt, "created_at": ts}
            for i, (cid, txt, ts) in enumerate(rows)
        ]

    def clear_clipboard_history(self) -> int:
        if self._closed:
            return 0
        with self._db_lock:
            if self._closed:
                return 0
            with self._conn:
                cur = self._conn.execute("DELETE FROM clipboard_history")
                return cur.rowcount or 0

    def save_macro(self, trigger: str, command: str) -> bool:
        trig = " ".join((trigger or "").split()).lower()
        cmd = (command or "").strip()
        if not trig or not cmd or self._closed:
            return False
        with self._db_lock:
            if self._closed:
                return False
            with self._conn:
                self._conn.execute(
                    "INSERT INTO macros(trigger, command, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(trigger) DO UPDATE SET command=excluded.command, updated_at=excluded.updated_at",
                    (trig, cmd, time.time()),
                )
        return True

    def list_macros(self) -> dict[str, str]:
        if self._closed:
            return {}
        with self._db_lock:
            if self._closed:
                return {}
            rows = self._conn.execute("SELECT trigger, command FROM macros ORDER BY trigger ASC").fetchall()
        return {trig: cmd for trig, cmd in rows}

    def delete_macro(self, trigger: str) -> bool:
        trig = " ".join((trigger or "").split()).lower()
        if not trig or self._closed:
            return False
        with self._db_lock:
            if self._closed:
                return False
            with self._conn:
                cur = self._conn.execute("DELETE FROM macros WHERE trigger = ?", (trig,))
                return cur.rowcount > 0

    def match_macro(self, text: str) -> tuple[str, str] | None:
        trig = " ".join((text or "").split()).lower()
        if not trig or self._closed:
            return None
        with self._db_lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT trigger, command FROM macros WHERE trigger = ?", (trig,)
            ).fetchone()
        return (row[0], row[1]) if row else None

    def schedule_exchange(self, user_text: str, assistant_text: str) -> None:
        """Persist an exchange and index it for semantic recall (fire-and-forget)."""
        if not self.cfg.enabled:
            return
        self.store_message("user", user_text)
        self.store_message("assistant", assistant_text)

        async def _index() -> None:
            try:
                await asyncio.to_thread(
                    self._add_vector_sync,
                    f"User: {user_text}\nAssistant: {assistant_text}",
                )
            except Exception as exc:
                log.debug("Vector indexing skipped: %s", exc)

        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(_index())
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        except RuntimeError:
            pass

    async def recall(self, query: str) -> list[str]:
        if not self.cfg.enabled or self.cfg.recall_top_k == 0 or not query.strip():
            return []
        if self.cfg.embedding_backend == "off":
            return self._keyword_recall(query)
        if not self._has_history():
            # Nothing stored yet - skip the embedding model entirely (it costs
            # ~110 MB of RAM) instead of paying for an empty lookup.
            return []
        try:
            return await asyncio.to_thread(self._recall_sync, query)
        except Exception as exc:
            log.warning("Memory recall failed: %s", exc)
            return []

    def _has_history(self) -> bool:
        with self._db_lock:
            row = self._conn.execute("SELECT 1 FROM messages LIMIT 1").fetchone()
        return row is not None

    async def warmup(self) -> None:
        """Pre-load the embedding stack at startup so the first reply is fast."""
        if not self.cfg.enabled or self.cfg.embedding_backend == "off":
            return
        if not self._has_history():
            return
        try:
            await asyncio.to_thread(self._ensure_vectors)
            if self._collection is not None:
                # Force the HNSW index to load now instead of on the first
                # real query (that cost ~1 s of the first turn).
                await asyncio.to_thread(
                    self._collection.query, query_texts=["warmup"], n_results=1
                )
        except Exception as exc:
            log.debug("Memory warmup skipped: %s", exc)

    def _ensure_vectors(self) -> None:
        if self._collection is not None or self._vector_failed:
            return
        if self.cfg.embedding_backend == "off":
            self._vector_failed = True
            return
        with self._vector_lock:
            if self._collection is not None or self._vector_failed:
                return
            try:
                import chromadb

                client = chromadb.PersistentClient(
                    path=str(self.data_dir / "chroma"),
                    settings=chromadb.config.Settings(anonymized_telemetry=False),
                )
                backend = self.cfg.embedding_backend
                ef = None
                collection_name = "hero_memory"
                legacy_name = ""
                if backend in ("onnx", "auto"):
                    # int8 MiniLM first (~23MB weights, ~30MB RSS); chroma's
                    # fp32 ONNX model stays as a fallback.
                    try:
                        from core.onnx_encoder import build_quantized_encoder

                        ef = build_quantized_encoder(
                            self.data_dir / "models" / "all-MiniLM-L6-v2"
                        )
                    except Exception as exc:
                        log.warning("Quantized ONNX encoder unavailable (%s)", exc)
                        ef = None
                    if ef is not None:
                        # Separate collection: chroma refuses to swap the
                        # embedding function of an existing collection.
                        collection_name = "hero_memory_int8"
                        legacy_name = "hero_memory_onnx"
                    else:
                        try:
                            from chromadb.utils.embedding_functions import (
                                ONNXMiniLM_L6_V2,
                            )

                            ef = ONNXMiniLM_L6_V2()
                            collection_name = "hero_memory_onnx"
                        except Exception as exc:
                            log.warning("ONNX embeddings unavailable (%s)", exc)
                if ef is None and backend != "onnx":
                    try:
                        from chromadb.api.types import EmbeddingFunction as _EFBase
                    except ImportError:
                        _EFBase = object

                    model_name = self.cfg.embedding_model
                    model = _get_encoder(model_name)

                    class _EmbeddingFunction(_EFBase):
                        def __init__(self, encoder, encoder_name: str) -> None:
                            self._encoder = encoder
                            self._encoder_name = encoder_name

                        def __call__(self, input: list[str]) -> list[list[float]]:
                            return self._encoder.encode(
                                list(input), normalize_embeddings=True
                            ).tolist()

                        @staticmethod
                        def name() -> str:
                            return "hero_sbert"

                        def default_space(self) -> str:
                            return "cosine"

                        def get_config(self) -> dict:
                            return {"model_name": self._encoder_name}

                        @staticmethod
                        def build_from_config(config: dict) -> "_EmbeddingFunction":
                            return _EmbeddingFunction(
                                _get_encoder(config["model_name"]),
                                config["model_name"],
                            )

                    ef = _EmbeddingFunction(model, model_name)
                if ef is None:
                    raise RuntimeError("no embedding backend available")
                self._client = client
                self._ef = ef
                self._collection = client.get_or_create_collection(
                    collection_name,
                    embedding_function=ef,
                    metadata={"hnsw:space": "cosine"},
                )
                if legacy_name and self._collection.count() == 0:
                    self._migrate_legacy(client, legacy_name)
                log.info("Semantic memory ready (%s)", collection_name)
            except Exception as exc:
                log.warning(
                    "Semantic memory unavailable (%s); using keyword fallback", exc
                )
                self._vector_failed = True

    def _migrate_legacy(self, client, legacy_name: str) -> None:
        """Re-embed documents from the fp32 collection into the int8 one."""
        try:
            legacy = client.get_collection(legacy_name)
            payload = legacy.get(include=["documents"])
            documents = payload.get("documents") or []
            ids = payload.get("ids") or []
            if not documents:
                return
            self._collection.add(
                ids=[f"migrated-{i}" for i in range(len(documents))],
                documents=documents,
            )
            log.info(
                "Migrated %d legacy memories into the int8 collection", len(documents)
            )
        except Exception as exc:
            log.info("No legacy memories to migrate (%s)", exc)

    def _add_vector_sync(self, document: str) -> None:
        self._ensure_vectors()
        if self._collection is None:
            return
        self._collection.add(
            ids=[uuid.uuid4().hex],
            documents=[document],
            metadatas=[{"session": self.session_id, "ts": time.time()}],
        )

    def _recall_sync(self, query: str) -> list[str]:
        if self._collection is None and not self._vector_failed:
            # Don't make the user wait for a cold embedding import mid-reply.
            if not self._vector_lock.acquire(timeout=2.0):
                log.info("Semantic memory still warming up; keyword fallback this turn")
                return self._keyword_recall(query)
            try:
                self._ensure_vectors()
            finally:
                self._vector_lock.release()
        if self._collection is not None:
            try:
                result = self._collection.query(
                    query_texts=[query], n_results=self.cfg.recall_top_k
                )
                docs = (result.get("documents") or [[]])[0]
                distances = (result.get("distances") or [[]])[0]
                out = [
                    doc
                    for doc, dist in zip(docs, distances)
                    if doc and (dist is None or dist < 0.6)
                ]
                if out:
                    return out
            except Exception as exc:
                log.debug("Chroma query failed, keyword fallback: %s", exc)
        return self._keyword_recall(query)

    def _keyword_recall(self, query: str) -> list[str]:
        import re

        stopwords = {
            "the", "and", "for", "with", "that", "this", "from", "what", "when",
            "where", "which", "who", "how", "why", "did", "was", "are", "you",
            "your", "about", "into", "have", "has", "had", "can", "could",
        }
        tokens = [
            tok for tok in dict.fromkeys(re.findall(r"[A-Za-z0-9_]{3,}", query.lower()))
            if tok not in stopwords
        ][:8]
        with self._db_lock:
            if not tokens:
                like = f"%{query[:80]}%"
                rows = self._conn.execute(
                    "SELECT content FROM messages WHERE role='user' AND content LIKE ? "
                    "ORDER BY id DESC LIMIT ?",
                    (like, self.cfg.recall_top_k),
                ).fetchall()
                return [row[0] for row in rows]
            rows = self._conn.execute(
                "SELECT content FROM messages WHERE role='user' ORDER BY id DESC LIMIT 200"
            ).fetchall()

        scored: list[tuple[int, int, str]] = []
        for idx, (content,) in enumerate(rows):
            low = content.lower()
            hits = sum(1 for tok in tokens if tok in low)
            if hits > 0:
                scored.append((hits, -idx, content))
        scored.sort(reverse=True)
        return [item[2] for item in scored[: self.cfg.recall_top_k]]

    def unload_vectors(self) -> bool:
        """Release Chroma client and ONNX encoder memory during idle periods."""
        import gc

        released = False
        if not self._vector_lock.acquire(blocking=False):
            return False
        try:
            if self._collection is not None or self._client is not None or self._ef is not None:
                released = True
            self._collection = None
            self._client = None
            if self._ef is not None:
                for attr in ("_session", "_tokenizer", "_encoder"):
                    if hasattr(self._ef, attr):
                        setattr(self._ef, attr, None)
                self._ef = None
        finally:
            self._vector_lock.release()
        if released:
            gc.collect()
            log.info("Unloaded semantic memory vector engine for idle RAM savings")
        return released

    def close(self) -> None:
        self.unload_vectors()
        with self._db_lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    # ------------------------------------------------------------ self-training
    _PATTERN_FILLERS = frozenset({
        "please", "pls", "can", "could", "would", "will", "hey", "hero",
        "just", "now", "the", "a", "an", "my", "to", "for", "me", "right",
    })
    _UNSAFE_TRAIN_TOOLS = frozenset({
        "execute_safe_command", "manage_files", "schedule_action", "timer_reminder",
    })

    @staticmethod
    def _norm_phrase(text: str) -> str:
        return " ".join((text or "").strip().lower().split())[:140]

    @classmethod
    def _core_tokens(cls, text: str) -> list[str]:
        import re

        words = re.findall(r"[a-z0-9_]+", (text or "").casefold())
        return [w for w in words if w not in cls._PATTERN_FILLERS]

    @staticmethod
    def _digits(text: str) -> list[str]:
        import re

        return re.findall(r"\d+", text or "")

    @classmethod
    def _is_safe_train_step(cls, tool_name: str, args: dict | None) -> bool:
        if tool_name in cls._UNSAFE_TRAIN_TOOLS:
            return False
        if tool_name == "control_system" and str((args or {}).get("action", "")) in {
            "shutdown", "restart", "sleep", "hibernate", "lock",
        }:
            return False
        return True

    def record_learned_pattern(
        self,
        phrase: str,
        tool_name: str,
        args: dict | None = None,
        app_context: str = "",
        ok: bool = True,
    ) -> None:
        """Self-train from a single verified command outcome."""
        self.record_learned_sequence(phrase, [(tool_name, args or {})], app_context=app_context, ok=ok)

    def record_learned_sequence(
        self,
        phrase: str,
        calls: list[tuple[str, dict]],
        app_context: str = "",
        ok: bool = True,
    ) -> None:
        """Self-train from verified single or multi-step tool habits."""
        import json

        norm = self._norm_phrase(phrase)
        if not norm or len(norm) < 3 or not calls or len(calls) > 5 or self._closed:
            return
        if not all(self._is_safe_train_step(name, args) for name, args in calls):
            return
        ctx = (app_context or "").strip().lower()[:40]
        seq_payload = json.dumps([[str(n), dict(a or {})] for n, a in calls], sort_keys=True, default=str)
        primary_tool = str(calls[0][0]) if len(calls) == 1 else "__seq__"
        primary_args = json.dumps(dict(calls[0][1] or {}), sort_keys=True, default=str) if len(calls) == 1 else "{}"
        now = time.time()
        with self._db_lock:
            if self._closed:
                return
            with self._conn:
                if ok:
                    self._conn.execute(
                        """
                        INSERT INTO learned_patterns(
                            phrase, tool_name, args_json, sequence_json, app_context, hits, confidence, last_ok, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, 1, 1.0, 1, ?)
                        ON CONFLICT(phrase, app_context) DO UPDATE SET
                            tool_name = excluded.tool_name,
                            args_json = excluded.args_json,
                            sequence_json = excluded.sequence_json,
                            hits = CASE
                                WHEN learned_patterns.sequence_json = excluded.sequence_json
                                THEN learned_patterns.hits + 1
                                ELSE 1
                            END,
                            confidence = CASE
                                WHEN learned_patterns.sequence_json = excluded.sequence_json
                                THEN MIN(5.0, learned_patterns.confidence + 0.35)
                                ELSE 1.0
                            END,
                            last_ok = 1,
                            updated_at = excluded.updated_at
                        """,
                        (norm, primary_tool, primary_args, seq_payload, ctx, now),
                    )
                else:
                    self._conn.execute(
                        "UPDATE learned_patterns SET last_ok = 0, confidence = MAX(0.0, confidence - 0.6), updated_at = ? WHERE phrase = ?",
                        (now, norm),
                    )

    def _decode_sequence_row(self, tool_name: str, args_json: str, seq_json: str) -> list[tuple[str, dict]] | None:
        import json

        try:
            if seq_json:
                raw_seq = json.loads(seq_json)
                if isinstance(raw_seq, list) and raw_seq:
                    out: list[tuple[str, dict]] = []
                    for item in raw_seq:
                        if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str):
                            out.append((item[0], dict(item[1] or {}) if isinstance(item[1], dict) else {}))
                    if out:
                        return out
            if tool_name and tool_name != "__seq__":
                args = json.loads(args_json) if args_json else {}
                return [(str(tool_name), args if isinstance(args, dict) else {})]
        except Exception:
            return None
        return None

    def match_learned_sequence(
        self, phrase: str, app_context: str = "", min_hits: int = 2
    ) -> list[tuple[str, dict]] | None:
        """Recall an exact or filler-tolerant self-trained single or multi-step habit."""
        norm = self._norm_phrase(phrase)
        if not norm or self._closed:
            return None
        ctx = (app_context or "").strip().lower()[:40]
        threshold = max(1, min_hits)
        with self._db_lock:
            if self._closed:
                return None
            row = self._conn.execute(
                """
                SELECT tool_name, args_json, sequence_json
                FROM learned_patterns
                WHERE phrase = ? AND last_ok = 1 AND hits >= ? AND confidence >= 0.5
                  AND (app_context = ? OR app_context = '')
                ORDER BY CASE WHEN app_context = ? AND app_context != '' THEN 0 ELSE 1 END,
                         confidence DESC, hits DESC, updated_at DESC
                LIMIT 1
                """,
                (norm, threshold, ctx, ctx),
            ).fetchone()
            if row:
                return self._decode_sequence_row(row[0], row[1], row[2])

            query_core = self._core_tokens(norm)
            if len(query_core) < 2:
                return None
            if any(neg in norm.split() for neg in ("not", "no", "never", "don't", "dont", "without", "cancel", "stop")):
                return None
            query_digits = self._digits(norm)
            query_set = set(query_core)
            candidates = self._conn.execute(
                """
                SELECT phrase, tool_name, args_json, sequence_json, app_context, confidence, hits
                FROM learned_patterns
                WHERE last_ok = 1 AND hits >= ? AND confidence >= 0.9
                  AND (app_context = ? OR app_context = '')
                ORDER BY CASE WHEN app_context = ? AND app_context != '' THEN 0 ELSE 1 END,
                         confidence DESC, hits DESC, updated_at DESC
                LIMIT 60
                """,
                (threshold, ctx, ctx),
            ).fetchall()

        best_score = 0.0
        best_row = None
        for c_phrase, c_tool, c_args, c_seq, c_ctx, c_conf, _c_hits in candidates:
            if self._digits(c_phrase) != query_digits:
                continue
            cand_core = self._core_tokens(c_phrase)
            if not cand_core:
                continue
            if cand_core == query_core:
                return self._decode_sequence_row(c_tool, c_args, c_seq)
            cand_set = set(cand_core)
            if len(query_core) >= 3 and len(cand_core) >= 3:
                union = query_set | cand_set
                jaccard = len(query_set & cand_set) / len(union) if union else 0.0
                all_cand_present = cand_set.issubset(query_set) and len(query_set) - len(cand_set) <= 1
                if (cand_core[0] == query_core[0] and jaccard >= 0.80) or (all_cand_present and jaccard >= 0.75):
                    score = jaccard + (0.05 if c_ctx == ctx and ctx else 0.0)
                    if score > best_score:
                        best_score = score
                        best_row = (c_tool, c_args, c_seq)
        if best_row is not None:
            return self._decode_sequence_row(*best_row)
        return None

    def match_learned_pattern(
        self, phrase: str, app_context: str = "", min_hits: int = 2
    ) -> tuple[str, dict] | None:
        """Recall a single-step self-trained tool mapping once reinforced cleanly."""
        seq = self.match_learned_sequence(phrase, app_context=app_context, min_hits=min_hits)
        if seq and len(seq) == 1:
            return seq[0]
        return None

    def record_user_correction(self, previous_phrase: str, correction_text: str) -> None:
        """Invalidate misbehaving learned habit and save user feedback cleanly."""
        prev = self._norm_phrase(previous_phrase)
        corr = " ".join((correction_text or "").strip().split())[:160]
        if self._closed:
            return
        with self._db_lock:
            if self._closed:
                return
            with self._conn:
                if prev:
                    self._conn.execute(
                        "UPDATE learned_patterns SET last_ok = 0, hits = 0, confidence = 0.0, updated_at = ? WHERE phrase = ?",
                        (time.time(), prev),
                    )
                if corr:
                    key = f"learned_pref_{int(time.time() * 1000) % 1000000}"
                    note = f"When user said '{prev}': {corr}" if prev else corr
                    self._conn.execute(
                        "INSERT INTO facts(key, value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                        (key, note[:240], time.time()),
                    )

    def get_learned_summary(self, limit: int = 8) -> str:
        if self._closed:
            return ""
        with self._db_lock:
            if self._closed:
                return ""
            rows = self._conn.execute(
                """
                SELECT phrase, tool_name, sequence_json, app_context, hits
                FROM learned_patterns
                WHERE last_ok = 1
                ORDER BY hits DESC, confidence DESC, updated_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        if not rows:
            return ""
        lines: list[str] = []
        for p, t, s_json, ctx, h in rows:
            seq = self._decode_sequence_row(t, "{}", s_json)
            label = " -> ".join(step[0] for step in seq) if seq and len(seq) > 1 else t
            lines.append(f"- \"{p}\" -> {label}" + (f" (in {ctx})" if ctx else "") + f" [{h}x]")
        return "Self-trained user habits (learned automatically from usage):\n" + "\n".join(lines)