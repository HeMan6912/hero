"""Unified streaming protocol shared by the Gemini and Ollama providers.

Clients yield these events so the router never cares which backend produced
them. ``Message`` is the provider-neutral conversation representation.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class TextDelta:
    text: str


@dataclass(slots=True)
class ToolCall:
    name: str
    args: dict
    call_id: str = ""
    thought_signature: bytes | None = None


@dataclass(slots=True)
class StreamDone:
    model: str = ""
    finish_reason: str = "stop"


StreamEvent = TextDelta | ToolCall | StreamDone


@dataclass
class Message:
    """One turn of conversation history.

    role: "user" | "assistant" | "tool"
    images: local file paths attached to a user turn
    tool_calls: populated on assistant turns that invoke tools
    tool_name / tool_call_id: populated on tool-result turns
    """

    role: str
    text: str = ""
    images: list[str] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_name: str = ""
    tool_call_id: str = ""


class ProviderError(RuntimeError):
    """Raised when a backend cannot serve a request at all."""

    def __init__(
        self,
        message: str,
        *,
        offline_hint: str = "",
        retryable: bool = False,
        skip_model: bool = False,
        code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.offline_hint = offline_hint
        self.retryable = retryable
        self.skip_model = skip_model
        self.code = code