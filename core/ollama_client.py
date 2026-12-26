"""Local Ollama fallback provider.

Probes the daemon for an installed model (preferring the configured one, then
the fallback list), then streams chat completions with native tool calling.
Works with both dict-style and object-style responses across SDK versions.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

from core.config_manager import OllamaConfig
from core.events import Message, ProviderError, StreamDone, StreamEvent, TextDelta, ToolCall

log = logging.getLogger(__name__)
_SDK_ENV_LOCK = threading.RLock()


def _normalize_no_proxy(value: str) -> str:
    """Unbracket bare IPv6 literals; leave every other bypass token untouched."""
    tokens = value.split(",")
    for index, token in enumerate(tokens):
        host = token.strip()
        if host.startswith("[") and host.endswith("]"):
            try:
                ipaddress.IPv6Address(host[1:-1])
            except ValueError:
                continue
            tokens[index] = token.replace(host, host[1:-1], 1)
    return ",".join(tokens)


@contextmanager
def _normalized_proxy_environment():
    """Serialize SDK construction and restore just the temporarily changed keys."""
    with _SDK_ENV_LOCK:
        originals: dict[str, str] = {}
        try:
            for key in ("NO_PROXY", "no_proxy"):
                value = os.environ.get(key)
                if value is not None:
                    normalized = _normalize_no_proxy(value)
                    if normalized != value:
                        originals[key] = value
                        os.environ[key] = normalized
            yield
        finally:
            for key, value in originals.items():
                os.environ[key] = value


def _is_local_host(host: str) -> bool:
    try:
        # Bare IPv6 hosts are accepted by Ollama as well as URL-style hosts.
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            hostname = urlsplit(host if "://" in host else "//" + host).hostname or ""
        if hostname.lower().rstrip(".") == "localhost":
            return True
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


class OllamaClient:
    def __init__(self, cfg: OllamaConfig) -> None:
        self.cfg = cfg
        # The optional SDK eagerly constructs global HTTP clients on import.
        # A broken proxy environment must not prevent cloud/local-command startup.
        self._client = None
        self._probe_cache: tuple[float, str | None] = (0.0, None)

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        # The SDK's module-level Client() reads proxies before AsyncClient exists.
        # Keep normalization active through both import and client construction.
        with _normalized_proxy_environment():
            if self._client is None:
                import ollama

                host = self.cfg.host or os.environ.get(
                    "OLLAMA_HOST", "http://127.0.0.1:11434"
                )
                self._client = ollama.AsyncClient(
                    host=self.cfg.host, trust_env=not _is_local_host(host)
                )
        return self._client

    async def probe(self, force: bool = False) -> str | None:
        """Return the best installed model name, or None if unreachable."""
        now = time.monotonic()
        if not force and now - self._probe_cache[0] < 10.0:
            return self._probe_cache[1]
        model: str | None = None
        try:
            client = self._ensure_client()
            listing = await asyncio.wait_for(client.list(), timeout=5.0)
            names = [
                _get(m, "model") or _get(m, "name") or ""
                for m in (_get(listing, "models") or [])
            ]
            names = [n for n in names if n]
            candidates = [self.cfg.model] + [
                m for m in self.cfg.fallback_models if m != self.cfg.model
            ]
            for candidate in candidates:
                if candidate in names:
                    model = candidate
                    break
                base = candidate.split(":")[0]
                match = next((n for n in names if n.split(":")[0] == base), None)
                if match:
                    model = match
                    break
        except Exception as exc:
            log.info("Ollama probe failed: %s", exc)
        self._probe_cache = (now, model)
        return model

    async def stream(
        self,
        messages: list[Message],
        system: str,
        tools: list[dict],
    ) -> AsyncIterator[StreamEvent]:
        model = await self.probe()
        if model is None:
            raise ProviderError(
                "Ollama is not reachable or has no installed model.",
                offline_hint=(
                    "Start Ollama and run: ollama pull " + self.cfg.model
                ),
            )
        payload = self._build_messages(messages, system)
        try:
            stream = await asyncio.wait_for(
                self._client.chat(
                    model=model,
                    messages=payload,
                    stream=True,
                    tools=tools or None,
                    keep_alive=self.cfg.keep_alive,
                    options={"temperature": 0.7},
                ),
                timeout=self.cfg.request_timeout,
            )
        except asyncio.TimeoutError as exc:
            raise ProviderError("Ollama did not respond in time.") from exc
        except Exception as exc:
            raise ProviderError(f"Ollama request failed: {exc}") from exc

        try:
            while True:
                try:
                    part = await asyncio.wait_for(
                        stream.__anext__(), timeout=self.cfg.request_timeout
                    )
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError as exc:
                    raise ProviderError("Ollama stream stalled (chunk timeout).") from exc
                message = _get(part, "message") or {}
                text = _get(message, "content")
                if text:
                    yield TextDelta(text)
                for call in _get(message, "tool_calls") or []:
                    fn = _get(call, "function") or {}
                    name = _get(fn, "name")
                    if not name:
                        continue
                    args = _get(fn, "arguments") or {}
                    if isinstance(args, str):
                        import json

                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {"raw": args}
                    yield ToolCall(
                        name=name,
                        args=dict(args),
                        call_id=_get(call, "id") or f"ollama-{uuid.uuid4().hex[:10]}",
                    )
                if _get(part, "done"):
                    break
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"Ollama stream failed: {exc}") from exc
        yield StreamDone(model=model)

    async def plan_screen_step(
        self,
        image_bytes: bytes,
        goal: str,
        history: list[str] | None = None,
        *,
        image_size: tuple[int, int],
        timeout: float = 35.0,
    ) -> dict:
        """Offline local vision step planner via Ollama (requires a vision model like qwen2.5vl / llava)."""
        model = await self.probe()
        if model is None:
            raise ProviderError("Ollama is not reachable for local vision.")
        width, height = image_size
        b64 = base64.b64encode(image_bytes).decode("ascii")
        prior = "\n".join(f"- {h}" for h in (history or [])[-6:]) or "None yet"
        sys_txt = (
            f"You control a Windows window/screen ({width}x{height} px). Reply ONLY valid JSON with: "
            "{status: 'act'|'done'|'stuck'|'need_user', action: 'click'|'double_click'|'right_click'|'move'|'type'|'key'|'hotkey'|'scroll'|'wait', "
            "x: int, y: int, text: str, reason: str}."
        )
        client = self._ensure_client()
        resp = await asyncio.wait_for(
            client.chat(
                model=model,
                format="json",
                messages=[
                    {"role": "system", "content": sys_txt},
                    {"role": "user", "content": f"Goal: {goal}\nSteps done:\n{prior}", "images": [b64]},
                ],
                keep_alive=self.cfg.keep_alive,
                options={"temperature": 0},
            ),
            timeout=timeout,
        )
        raw = str(_get(_get(resp, "message") or {}, "content") or "{}").strip()
        import json as _json

        payload = _json.loads(raw)
        if not isinstance(payload, dict) or not payload.get("status"):
            raise ProviderError("Ollama vision returned an invalid response.")
        return payload

    def _build_messages(self, messages: list[Message], system: str) -> list[dict]:
        payload: list[dict] = []
        if system:
            payload.append({"role": "system", "content": system})
        for msg in messages:
            if msg.role == "user":
                entry: dict = {"role": "user", "content": msg.text}
                if msg.images:
                    entry["images"] = [
                        base64.b64encode(Path(p).read_bytes()).decode("ascii")
                        for p in msg.images
                        if Path(p).exists()
                    ]
                payload.append(entry)
            elif msg.role == "assistant":
                entry = {"role": "assistant", "content": msg.text}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {"function": {"name": c.name, "arguments": c.args}}
                        for c in msg.tool_calls
                    ]
                payload.append(entry)
            elif msg.role == "tool":
                payload.append(
                    {
                        "role": "tool",
                        "tool_name": msg.tool_name,
                        "content": msg.text,
                    }
                )
        return payload