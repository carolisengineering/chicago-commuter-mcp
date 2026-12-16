"""The tool registry: the one place the response envelope is built."""

import dataclasses
import functools
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from commuter_mcp.domain.errors import DomainError
from commuter_mcp.domain.model import SourceStamp, TimeReading, ToolResult

# Words a tool description may not use: they would make an accuracy claim.
BANNED_WORDS = ("accurate", "accuracy", "complete", "timely", "reliable", "guaranteed", "official")


def to_jsonable(value: Any) -> Any:
    """Convert a result to JSON types. A bare datetime raises TypeError: times travel as TimeReading."""
    if isinstance(value, TimeReading):
        return {"time": value.time.isoformat(), "source": value.source}
    if isinstance(value, SourceStamp):
        return {"name": value.name, "last_updated": value.last_updated.isoformat()}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, datetime):
        raise TypeError(f"Unlabeled datetime in a tool result: {value!r}. Wrap it in a TimeReading.")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"Cannot convert {type(value).__name__} to JSON")


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    handler: Callable[..., Awaitable[ToolResult]]
    example: dict[str, Any]


class ToolRegistry:
    def __init__(self, disclaimer: str) -> None:
        self._disclaimer = disclaimer
        self._specs: dict[str, ToolSpec] = {}

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self._specs.values())

    def register(self, name: str, description: str, example: dict[str, Any]) -> Callable:
        """Decorator that records a handler under name and returns it unchanged."""
        if name in self._specs:
            raise ValueError(f"Tool {name!r} is already registered")
        banned = [word for word in BANNED_WORDS if word in description.lower()]
        if banned:
            raise ValueError(f"Description of {name!r} uses banned words: {banned}")

        def decorate(handler: Callable[..., Awaitable[ToolResult]]) -> Callable[..., Awaitable[ToolResult]]:
            self._specs[name] = ToolSpec(name, description, handler, example)
            return handler

        return decorate

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run a tool and return its envelope. Only DomainError becomes an error envelope."""
        spec = self._specs[name]
        try:
            result = await spec.handler(**arguments)
        except DomainError as error:
            return {
                "sources": to_jsonable(error.sources),
                "disclaimer": self._disclaimer,
                "notices": [],
                "error": {"kind": error.kind, "message": error.message, "candidates": list(error.candidates)},
            }
        return {
            "sources": to_jsonable(result.sources),
            "disclaimer": self._disclaimer,
            "notices": list(result.notices),
            "data": to_jsonable(result.data),
        }

    def install(self, server: MCPServer) -> None:
        """Add every registered tool to the server, each returning the envelope."""
        for spec in self._specs.values():
            server.add_tool(
                self._enveloped(spec),
                name=spec.name,
                description=spec.description,
                annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
                structured_output=True,
            )

    def _enveloped(self, spec: ToolSpec) -> Callable[..., Awaitable[dict[str, Any]]]:
        # The wrapper keeps the handler's signature so the SDK builds the input schema from it.
        @functools.wraps(spec.handler)
        async def wrapper(**arguments: Any) -> dict[str, Any]:
            return await self.call(spec.name, arguments)

        # inspect.signature follows __wrapped__ to the handler and would report its ToolResult return,
        # so set the signature explicitly (setting __annotations__ would not change it, and wraps
        # shares the handler's annotations dict, so writing to it would alter the handler).
        signature = inspect.signature(spec.handler, eval_str=True)
        wrapper.__signature__ = signature.replace(return_annotation=dict[str, Any])  # type: ignore[attr-defined]
        return wrapper
