"""design.md section 2, checked for every registered tool."""

import json
from datetime import datetime

import pytest
from mcp.server.mcpserver import MCPServer

from commuter_mcp.tools.handlers import register_tools
from commuter_mcp.tools.registry import ToolRegistry
from tests.doubles import TZ, FixedClock, InMemoryFeed, sample_feed, sample_services

BANNED = ("accurate", "accuracy", "complete", "timely", "reliable", "guaranteed", "official")


def build_registry(feed=None, expired=False):
    clock = FixedClock(datetime(2028, 2, 1, 12, 0, tzinfo=TZ)) if expired else None
    registry = ToolRegistry("Not affiliated.")
    register_tools(registry, sample_services(feed or sample_feed(), clock))
    return registry


REGISTRY = build_registry()
SERVER = MCPServer("requirements")
REGISTRY.install(SERVER)
SPECS = REGISTRY.specs


def _is_timestamp(text: str) -> bool:
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return len(text) > 10 and ("T" in text or " " in text)


def times_are_labeled(node) -> bool:
    """True when every ISO date-time string in node sits in a {"time", "source"} or {"name", "last_updated"} object."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str) and _is_timestamp(value):
                allowed = (key == "time" and node.get("source") in ("live", "scheduled")) or key == "last_updated"
                if not allowed:
                    return False
            elif not times_are_labeled(value):
                return False
        return True
    if isinstance(node, list):
        return all(times_are_labeled(item) for item in node)
    if isinstance(node, str):
        return not _is_timestamp(node)
    return True


def test_times_are_labeled_accepts_labeled_and_date_only():
    assert times_are_labeled({"time": "2027-03-10T17:15:00-06:00", "source": "live"})
    assert times_are_labeled({"service_date": "2027-03-10"})


@pytest.mark.parametrize("node", [
    {"at": "2027-03-10T17:15:00-06:00"},
    ["2027-03-10T17:15:00-06:00"],
    {"time": "2027-03-10T17:15:00-06:00", "source": "guess"},
])
def test_times_are_labeled_rejects_unlabeled_times(node):
    assert not times_are_labeled(node)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
async def test_envelope_rules(spec):
    env = await REGISTRY.call(spec.name, spec.example)
    assert "error" not in env, env
    assert env["disclaimer"] == "Not affiliated."
    assert env["sources"] and all(s["last_updated"] for s in env["sources"])
    assert isinstance(env["notices"], list)
    assert times_are_labeled(env["data"])


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
async def test_annotations(spec):
    tool = next(t for t in await SERVER.list_tools() if t.name == spec.name)
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is True


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
def test_description_makes_no_accuracy_claims(spec):
    assert not any(word in spec.description.lower() for word in BANNED)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
async def test_error_results_keep_the_envelope(spec):
    feed = InMemoryFeed()
    feed.fail = True
    env = await build_registry(feed, expired=True).call(spec.name, spec.example)
    assert env["disclaimer"] == "Not affiliated." and ("data" in env) != ("error" in env)


async def test_unknown_station_error_lists_the_schedule():
    env = await REGISTRY.call("next_trains", {"station": "zzzzqq"})
    assert env["error"]["kind"] == "not_found" and [s["name"] for s in env["sources"]] == ["schedule"]


async def test_result_stays_small():
    env = await REGISTRY.call("next_trains", {"station": "CENTRAL", "limit": 20})
    assert len(json.dumps(env)) < 20_000
