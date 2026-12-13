"""Every adapter and test double must offer what its port declares, with the same parameters."""

import inspect

import pytest

from commuter_mcp.adapters.sqlite_schedule import SqliteScheduleRepository
from commuter_mcp.adapters.system_clock import SystemClock
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from tests.doubles import FixedClock, InMemoryFeed, InMemorySchedule


def port_methods(port: type) -> dict[str, inspect.Signature]:
    return {
        name: inspect.signature(member)
        for name, member in vars(port).items()
        if inspect.isfunction(member) and not name.startswith("_")
    }


@pytest.mark.parametrize(
    "implementation, port",
    [
        (SystemClock, Clock),
        (FixedClock, Clock),
        (InMemoryFeed, RealtimeFeed),
        (InMemorySchedule, ScheduleRepository),
        (SqliteScheduleRepository, ScheduleRepository),
    ],
)
def test_implements_its_port(implementation, port):
    methods = port_methods(port)
    assert methods, f"{port.__name__} declares no methods"
    for name, declared in methods.items():
        offered = getattr(implementation, name, None)
        assert offered is not None, f"{implementation.__name__} has no {name}()"
        got = inspect.signature(offered)
        assert list(got.parameters) == list(declared.parameters), f"{implementation.__name__}.{name}"
        assert [p.default for p in got.parameters.values()] == [p.default for p in declared.parameters.values()]
        assert inspect.iscoroutinefunction(offered) == inspect.iscoroutinefunction(getattr(port, name))


def test_the_check_notices_a_missing_method():
    class HalfAClock:
        pass

    assert getattr(HalfAClock, "now", None) is None and "now" in port_methods(Clock)
