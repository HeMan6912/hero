"""OpenAI-compatible & OpenRouter / LM Studio / vLLM / DeepSeek client using httpx."""

from __future__ import annotations

import base64
import json
import logging
import os
import uuid
from typing import Any, AsyncIterator

import httpx

from core.config_manager import CompatAIConfig
from core.events import Message, ProviderError, StreamDone, StreamEvent, TextDelta, ToolCall

log = logging.getLogger(__name__)

COMPAT_PROVIDER_PRESETS: tuple[dict[str, str], ...] = (
    {
        "id": "groq",
        "name": "Groq (Free Tier · Fast Llama)",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile, llama-3.1-8b-instant",
        "hint": "Free API key at console.groq.com (generous daily free quota)",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter (Free :free Models)",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openrouter/free",
        "hint": "Free API key at openrouter.ai/keys (routes free-tier models)",
    },
    {
        "id": "cerebras",
        "name": "Cerebras (Free Tier · Ultra-Fast)",
        "base_url": "https://api.cerebras.ai/v1",
        "model": "llama3.1-8b",
        "hint": "Free API key at cloud.cerebras.ai",
    },
    {
        "id": "sambanova",
        "name": "SambaNova (Free Cloud Tier)",
        "base_url": "https://api.sambanova.ai/v1",
        "model": "Meta-Llama-3.3-70B-Instruct",
        "hint": "Free API key at cloud.sambanova.ai",
    },
    {
        "id": "mistral",
        "name": "Mistral AI (Free Experiment Tier)",
        "base_url": "https://api.mistral.ai/v1",
        "model": "mistral-small-latest",
        "hint": "Free tier API key at console.mistral.ai",
    },
    {
        "id": "github",
        "name": "GitHub Models (Free with GitHub PAT)",
        "base_url": "https://models.inference.ai.azure.com",
        "model": "gpt-4o-mini",
        "hint": "Free with any GitHub Personal Access Token (github.com/marketplace/models)",
    },
    {
        "id": "nvidia",
        "name": "NVIDIA NIM (Free Developer Credits)",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "model": "meta/llama-3.3-70b-instruct",
        "hint": "Free developer credits at build.nvidia.com",
    },
    {
        "id": "lmstudio",
        "name": "LM Studio / Local Server (No Key)",
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "local-model",
        "hint": "100% offline & free — no API key needed",
    },
)


class OpenAICompatClient:
    """Async streaming + vision client for Groq, OpenRouter, Cerebras, Mistral, GitHub Models, LM Studio, etc."""

    def __init__(self, cfg: CompatAIConfig) -> None:
        self.cfg = cfg

    @property
    def configured(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.base_url.strip() and self.cfg.model.strip())

    def _model_candidates(self) -> list[str]:
        parts = [m.strip() for m in (self.cfg.model or "").split(",") if m.strip()]
        return list(dict.fromkeys(parts)) or ["openrouter/free"]

    def _key_candidates(self) -> list[str]:
        raw = (self.cfg.api_key or "").strip() or os.environ.get("COMPAT_API_KEY", "").strip()
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        return list(dict.fromkeys(keys)) or [""]

    def _headers(self, api_key: str | None = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = (api_key if api_key is not None else self._key_candidates()[0]).strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if "openrouter.ai" in (self.cfg.base_url or "").lower():
            headers.setdefault("HTTP-Referer", "https://hero.local")
            headers.setdefault("X-Title", "Hero Assistant")
        return headers

    def _endpoint(self, suffix: str = "/chat/completions") -> str:
        base = self.cfg.base_url.strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}{suffix}"

    @staticmethod
    def _to_openai_tools(ollama_tools: list[dict]) -> list[dict]:
        out = []
        for t in ollama_tools or []:
            fn = t.get("function") if isinstance(t, dict) else None
            if fn:
                out.append({"type": "function", "function": fn})
        return out

    @staticmethod
    def _to_openai_messages(messages: list[Message], system: str) -> list[dict]:
        from pathlib import Path

        out: list[dict] = []
        if system:
            out.append({"role": "system", "content": system})
        for msg in messages:
            if msg.role == "user":
                if msg.images:
                    parts: list[dict] = [{"type": "text", "text": msg.text or "See attached image."}]
                    for p in msg.images:
                        fp = Path(p)
                        if fp.exists():
                            b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                            mime = "image/png" if fp.suffix.lower() == ".png" else "image/jpeg"
                            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                    out.append({"role": "user", "content": parts})
                else:
                    out.append({"role": "user", "content": msg.text})
            elif msg.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.text or None}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": c.call_id or f"call_{i}",
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.args)},
                        }
                        for i, c in enumerate(msg.tool_calls)
                    ]
                out.append(entry)
            elif msg.role == "tool":
                out.append({
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id or "call_0",
                    "content": msg.text,
                })
        return out

    async def stream(
        self,
        messages: list[Message],
        system: str,
        tools: list[dict],
    ) -> AsyncIterator[StreamEvent]:
        if not self.configured:
            raise ProviderError("OpenAI-compatible API is not configured.")
        oa_tools = self._to_openai_tools(tools)
        oa_messages = self._to_openai_messages(messages, system)
        models = self._model_candidates()
        keys = self._key_candidates()
        attempts = [(m, k) for k in keys for m in models]
        last_err: ProviderError | None = None

        for idx_att, (model_name, api_key) in enumerate(attempts):
            body: dict[str, Any] = {
                "model": model_name,
                "messages": oa_messages,
                "stream": True,
            }
            if oa_tools:
                body["tools"] = oa_tools

            tc_buf: dict[int, dict[str, str]] = {}
            emitted_any = False
            try:
                async with httpx.AsyncClient(timeout=self.cfg.request_timeout) as client:
                    async with client.stream("POST", self._endpoint(), headers=self._headers(api_key), json=body) as resp:
                        if resp.status_code >= 400:
                            err_txt = (await resp.aread()).decode("utf-8", errors="replace")[:200]
                            retryable = resp.status_code in (429, 500, 502, 503, 504)
                            err = ProviderError(
                                f"API error {resp.status_code}: {err_txt}",
                                retryable=retryable,
                                skip_model=resp.status_code in (404, 429, 503),
                                code=resp.status_code,
                            )
                            if (resp.status_code in (404, 429, 500, 502, 503, 504)) and idx_att + 1 < len(attempts):
                                last_err = err
                                continue
                            raise err
                        async for raw_line in resp.aiter_lines():
                            line = raw_line.strip()
                            if not line or not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except json.JSONDecodeError:
                                continue
                            choices = chunk.get("choices") or []
                            if not choices:
                                continue
                            delta = choices[0].get("delta") or {}
                            content = delta.get("content")
                            if content:
                                emitted_any = True
                                yield TextDelta(content)
                            for tc in delta.get("tool_calls") or []:
                                idx = int(tc.get("index", 0))
                                slot = tc_buf.setdefault(idx, {"id": "", "name": "", "args": ""})
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] += fn["name"]
                                if fn.get("arguments"):
                                    slot["args"] += fn["arguments"]
                for idx in sorted(tc_buf):
                    slot = tc_buf[idx]
                    if not slot["name"]:
                        continue
                    try:
                        args = json.loads(slot["args"]) if slot["args"].strip() else {}
                    except json.JSONDecodeError:
                        args = {}
                    yield ToolCall(
                        name=slot["name"],
                        args=args if isinstance(args, dict) else {},
                        call_id=slot["id"] or f"compat-{uuid.uuid4().hex[:10]}",
                    )
                yield StreamDone(model=model_name)
                return
            except ProviderError as exc:
                last_err = exc
                if not emitted_any and idx_att + 1 < len(attempts) and (exc.retryable or exc.skip_model):
                    continue
                raise
            except Exception as exc:
                last_err = ProviderError(f"API stream failed: {exc}", retryable=True)
                if not emitted_any and idx_att + 1 < len(attempts):
                    continue
                raise last_err from exc
        if last_err is not None:
            raise last_err

    async def plan_screen_step(
        self,
        image_bytes: bytes,
        goal: str,
        history: list[str] | None = None,
        *,
        image_size: tuple[int, int],
        timeout: float = 25.0,
    ) -> dict:
        if not self.configured:
            raise ProviderError("OpenAI-compatible API is not configured.")
        width, height = image_size
        b64 = base64.b64encode(image_bytes).decode("ascii")
        prior = "\n".join(f"- {h}" for h in (history or [])[-6:]) or "None yet"
        sys_txt = (
            f"You control a Windows window/screen ({width}x{height} px). Reply ONLY valid JSON with: "
            "{status: 'act'|'done'|'stuck'|'need_user', action: 'click'|'double_click'|'right_click'|'move'|'type'|'key'|'hotkey'|'scroll'|'wait', "
            "x: int, y: int, x1: int, y1: int, x2: int, y2: int, text: str, reason: str}."
        )
        model_name = self._model_candidates()[0]
        body = {
            "model": model_name,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": sys_txt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Goal: {goal}\nSteps done:\n{prior}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(self._endpoint(), headers=self._headers(), json=body)
            if resp.status_code >= 400:
                raise ProviderError(f"Vision API error {resp.status_code}", code=resp.status_code, retryable=resp.status_code in (429, 503))
            data = resp.json()
        raw = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "{}").strip()
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not payload.get("status"):
            raise ProviderError("Vision planner returned an invalid JSON response.")
        return payload
