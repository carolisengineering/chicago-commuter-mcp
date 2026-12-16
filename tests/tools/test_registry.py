import pytest
from mcp.server.mcpserver import MCPServer

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import SourceStamp, TimeReading, ToolResult
from commuter_mcp.tools.registry import ToolRegistry
from tests.doubles import NOW

STAMP = SourceStamp("schedule", NOW)


def registry_with(handler, example=None):
    reg = ToolRegistry("Not affiliated.")
    reg.register("demo", "Demo tool.", example or {"x": 1})(handler)
    return reg


async def test_success_envelope():
    async def demo(x: int) -> ToolResult:
        return ToolResult({"when": TimeReading(NOW, "live"), "day": NOW.date()}, (STAMP,), ("note",))

    env = await registry_with(demo).call("demo", {"x": 1})
    assert list(env) == ["sources", "disclaimer", "notices", "data"]
    assert env["sources"] == [{"name": "schedule", "last_updated": NOW.isoformat()}]
    assert env["disclaimer"] == "Not affiliated." and env["notices"] == ["note"]
    assert env["data"] == {"when": {"time": NOW.isoformat(), "source": "live"}, "day": "2027-03-10"}


async def test_domain_error_envelope():
    async def demo(x: int) -> ToolResult:
        raise Ambiguous("Which line?", ["BLUE", "RED"], sources=(STAMP,))

    env = await registry_with(demo).call("demo", {"x": 1})
    assert list(env) == ["sources", "disclaimer", "notices", "error"]
    assert env["sources"] == [{"name": "schedule", "last_updated": NOW.isoformat()}]
    assert env["error"] == {"kind": "ambiguous", "message": "Which line?", "candidates": ["BLUE", "RED"]}


async def test_error_that_read_nothing_has_no_sources():
    async def demo(x: int) -> ToolResult:
        raise NotFound("No train number given.")

    assert (await registry_with(demo).call("demo", {"x": 1}))["sources"] == []


async def test_other_exceptions_are_not_swallowed():
    async def demo(x: int) -> ToolResult:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        await registry_with(demo).call("demo", {"x": 1})


async def test_unlabeled_datetime_is_rejected():
    async def demo(x: int) -> ToolResult:
        return ToolResult({"when": NOW}, (STAMP,))

    with pytest.raises(TypeError):
        await registry_with(demo).call("demo", {"x": 1})


def test_register_rejects_duplicates_and_banned_words():
    async def demo(x: int) -> ToolResult: ...

    reg = registry_with(demo)
    with pytest.raises(ValueError):
        reg.register("demo", "Again.", {})(demo)
    with pytest.raises(ValueError):
        reg.register("other", "Accurate train times.", {})(demo)


async def test_install_sets_annotations_schema_and_structured_output():
    async def demo(x: int) -> ToolResult:
        return ToolResult({"x": x}, (STAMP,))

    server = MCPServer("t")
    registry_with(demo).install(server)
    tool = (await server.list_tools())[0]
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is True
    assert tool.input_schema["required"] == ["x"]
    result = await server.call_tool("demo", {"x": 7})
    assert result.structured_content["data"] == {"x": 7}
