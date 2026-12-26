"""Tool registry: canonical JSON schemas, provider adapters, safe dispatch."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from google.genai import types as genai_types

from core.config_manager import ToolsConfig

log = logging.getLogger(__name__)


@dataclass
class ToolContext:
    """Ambient services handed to every tool invocation."""

    config: ToolsConfig
    confirm: Callable[[str, str], Awaitable[bool]] | None = None
    target_hwnd: int | None = None
    set_target: Callable[[int], None] | None = None
    # Shared provider client for visual grounding. Tools must reuse it rather
    # than constructing their own client or re-reading configuration per call.
    gemini: object | None = None
    # Controller-supplied interactive screen reader (snip + extract + speak).
    read_screen: Callable[[], Awaitable[dict]] | None = None
    # Persistent local memory store and non-blocking UI/tray notification hook.
    memory: Any = None
    notify: Callable[[str, str], None] | None = None
    features: Any = None
    config_manager: Any = None
    schedule_run: Callable[[str], Awaitable[dict]] | None = None
    overlay_control: Any = None
    vision_planner: Any = None

    async def ask_confirmation(self, title: str, message: str) -> bool:
        if self.confirm is None:
            return False
        return await self.confirm(title, message)


def safety_guards_enabled(context: Any) -> bool:
    """Return True when strict safety guards apply (legacy contexts without features stay strict)."""
    features = getattr(context, "features", None)
    if features is None:
        return True
    return bool(getattr(features, "safety_guards", False))


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., Awaitable[dict]]


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    async def execute(self, name: str, args: dict, context: ToolContext) -> dict:
        spec = self._tools.get(name)
        if spec is None:
            return {"error": f"Unknown tool: {name}"}
        if not isinstance(args, dict):
            return {"error": "Tool arguments must be an object."}
        for required in spec.parameters.get("required", []):
            if required not in args or args[required] in (None, ""):
                return {"error": f"Missing required argument: {required}"}
        properties = spec.parameters.get("properties", {})
        for key, value in args.items():
            if key not in properties:
                return {"error": f"Unknown argument: {key}"}
            node = properties[key]
            kind = node.get("type")
            valid = {
                "string": isinstance(value, str),
                "integer": type(value) is int,
                "number": type(value) in (int, float),
                "boolean": type(value) is bool,
                "array": isinstance(value, list),
                "object": isinstance(value, dict),
            }.get(kind, True)
            if not valid:
                return {"error": f"Invalid type for {key}; expected {kind}."}
            if "enum" in node and value not in node["enum"]:
                return {"error": f"Unsupported value for {key}: {value}"}
            if kind in ("integer", "number"):
                if "minimum" in node and value < node["minimum"]:
                    return {"error": f"{key} must be at least {node['minimum']}."}
                if "maximum" in node and value > node["maximum"]:
                    return {"error": f"{key} must be at most {node['maximum']}."}
        try:
            return await spec.handler(context, **args)
        except TypeError as exc:
            return {"error": f"Invalid arguments for {name}: {exc}"}

    def ollama_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in self._tools.values()
        ]

    def gemini_declarations(self) -> list[genai_types.FunctionDeclaration]:
        return [
            genai_types.FunctionDeclaration(
                name=spec.name,
                description=spec.description,
                parameters=_to_gemini_schema(spec.parameters),
            )
            for spec in self._tools.values()
        ]


_TYPE_MAP = {
    "object": genai_types.Type.OBJECT,
    "string": genai_types.Type.STRING,
    "integer": genai_types.Type.INTEGER,
    "number": genai_types.Type.NUMBER,
    "boolean": genai_types.Type.BOOLEAN,
    "array": genai_types.Type.ARRAY,
}


def _to_gemini_schema(node: dict[str, Any]) -> genai_types.Schema:
    kwargs: dict[str, Any] = {"type": _TYPE_MAP.get(node.get("type", "string"), genai_types.Type.STRING)}
    if node.get("description"):
        kwargs["description"] = node["description"]
    if node.get("enum"):
        kwargs["enum"] = [str(v) for v in node["enum"]]
    if node.get("properties"):
        kwargs["properties"] = {
            key: _to_gemini_schema(value) for key, value in node["properties"].items()
        }
    if node.get("required"):
        kwargs["required"] = list(node["required"])
    if node.get("items"):
        kwargs["items"] = _to_gemini_schema(node["items"])
    for bound in ("minimum", "maximum"):
        if bound in node:
            kwargs[bound] = node[bound]
    return genai_types.Schema(**kwargs)