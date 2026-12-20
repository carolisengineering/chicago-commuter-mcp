import dataclasses
from datetime import datetime, timedelta

import pytest

from commuter_mcp.domain.errors import Ambiguous, DomainError, NotFound, Unavailable
from commuter_mcp.domain.model import Alert, Departure, Line, SourceStamp, StopUpdate, TimeReading, VehiclePosition
from tests.doubles import NOW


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
    assert (d.live, d.status, d.terminates) == (None, "scheduled", False)


def test_value_objects_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        Line("RED", "Red Line").id = "X"


def test_a_single_candidate_given_as_text_stays_whole():
    assert NotFound("x", "North Gate").candidates == ("North Gate",)


def test_time_reading_rejects_an_unknown_source():
    with pytest.raises(ValueError):
        TimeReading(NOW, "guessed")


def test_stop_update_rejects_naive_times():
    naive = NOW.replace(tzinfo=None)
    with pytest.raises(ValueError):
        StopUpdate("CENTRAL", arrival=naive, departure=None)
    with pytest.raises(ValueError):
        StopUpdate("CENTRAL", arrival=None, departure=naive)
    assert StopUpdate("CENTRAL", arrival=None, departure=None).departure is None
    assert StopUpdate("CENTRAL", arrival=NOW, departure=NOW).arrival == NOW


def test_vehicle_position_rejects_a_naive_report_time():
    with pytest.raises(ValueError):
        VehiclePosition("RED", "101", NOW.date(), 41.9, -87.6, None, NOW.replace(tzinfo=None))


@pytest.mark.parametrize("period", [(NOW.replace(tzinfo=None), None), (None, NOW.replace(tzinfo=None)), (NOW, NOW.replace(tzinfo=None))])
def test_alert_rejects_naive_active_period_times(period):
    with pytest.raises(ValueError):
        Alert("1", ("RED",), (), "Header", "Text.", None, (period,))


def test_alert_accepts_aware_and_open_period_times():
    assert Alert("1", ("RED",), (), "Header", "Text.", None, ((NOW, None), (None, NOW))).active_periods[0][0] == NOW
