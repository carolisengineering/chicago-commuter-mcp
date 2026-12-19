import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from commuter_mcp.tools.handlers import register_tools
from commuter_mcp.tools.registry import ToolRegistry
from tests.doubles import sample_feed, sample_services


@pytest.fixture
def registry():
    reg = ToolRegistry("Not affiliated.")
    register_tools(reg, sample_services(sample_feed()))
    return reg


def test_registers_exactly_the_five_tools(registry):
    assert {s.name for s in registry.specs} == {"next_trains", "train_status", "line_status", "train_location", "find_station"}


async def test_limit_and_after_are_validated_by_the_server(registry):
    server = MCPServer("t")
    registry.install(server)
    for bad in ({"station": "CENTRAL", "limit": 0}, {"station": "CENTRAL", "limit": 21},
                {"station": "CENTRAL", "after": "5:40"}, {"station": "CENTRAL", "direction": "north"}):
        with pytest.raises(ToolError, match="validation error"):
            await server.call_tool("next_trains", bad)


async def test_next_trains_accepts_a_line(registry):
    env = await registry.call("next_trains", {"station": "CENTRAL", "line": "blue"})
    assert env["data"]["departures"] and {d["line_id"] for d in env["data"]["departures"]} == {"BLUE"}
