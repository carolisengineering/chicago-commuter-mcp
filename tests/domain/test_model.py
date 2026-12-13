import dataclasses
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from commuter_mcp.domain.errors import Ambiguous, DomainError, NotFound, Unavailable
from commuter_mcp.domain.model import Departure, Line, SourceStamp, TimeReading

NOW = datetime(2027, 3, 10, 17, 15, tzinfo=ZoneInfo("America/Chicago"))


def test_error_kinds_and_candidates():
    e = Ambiguous("which one?", ["RED", "BLUE"])
    assert isinstance(e, DomainError) and e.kind == "ambiguous"
    assert e.candidates == ("RED", "BLUE") and str(e) == "which one?"
    assert e.message == "which one?"
    assert NotFound("x").kind == "not_found" and Unavailable("x").kind == "unavailable"
    assert NotFound("x").candidates == ()


def test_time_reading_rejects_naive_datetime():
    with pytest.raises(ValueError):
        TimeReading(datetime(2027, 3, 10, 17, 0), "live")


def test_source_stamp_rejects_naive_datetime():
    with pytest.raises(ValueError):
        SourceStamp("schedule", datetime(2027, 3, 10, 17, 0))


def test_departure_effective_time_prefers_live():
    sched = TimeReading(NOW, "scheduled")
    live = TimeReading(NOW + timedelta(minutes=4), "live")
    d = Departure("RED", "101", "outbound", "Northfield", "CENTRAL", NOW.date(), sched)
    assert d.effective_time == NOW
    assert dataclasses.replace(d, live=live).effective_time == live.time


def test_departure_defaults():
    d = Departure("RED", "101", "outbound", "Northfield", "CENTRAL", NOW.date(), TimeReading(NOW, "scheduled"))
    assert (d.live, d.status, d.terminates) == (None, "running", False)


def test_value_objects_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        Line("RED", "Red Line").id = "X"
