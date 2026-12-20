import asyncio
from datetime import date, datetime, timedelta

import pytest

from commuter_mcp.adapters.system_clock import SystemClock
from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import SourceStamp, TimeReading
from commuter_mcp.domain.service_day import ServiceDay
from tests.doubles import NOW, TZ, InMemoryFeed, InMemorySchedule, TripTemplate, FixedClock, dep, sample_schedule


def test_sample_schedule_departures_at_central():
    got = sample_schedule().departures("CENTRAL", ServiceDay(NOW.date(), TZ))
    assert [(d.line_id, d.train_number) for d in got] == [
        ("RED", "100"), ("RED", "101"), ("BLUE", "100"), ("BLUE", "102"), ("RED", "103"), ("RED", "199"),
    ]
    assert [d.terminates for d in got] == [True, False, False, True, False, False]
    assert got[1].scheduled == TimeReading(datetime(2027, 3, 10, 17, 40, tzinfo=TZ), "scheduled")
    assert (got[0].direction, got[0].headsign) == ("inbound", "Central Terminal")
    assert (got[1].direction, got[1].headsign) == ("outbound", "Northfield")
    assert all(d.live is None and d.status == "scheduled" for d in got)


def test_sample_schedule_to_station_filter():
    got = sample_schedule().departures("CENTRAL", ServiceDay(NOW.date(), TZ), "HARBOR")
    assert [(d.line_id, d.train_number) for d in got] == [("BLUE", "100")]


def test_to_station_must_come_later_on_the_trip():
    assert sample_schedule().departures("NORTHFIELD", ServiceDay(NOW.date(), TZ), "CENTRAL")[0].train_number == "100"
    assert sample_schedule().departures("CENTRAL", ServiceDay(NOW.date(), TZ), "CENTRAL") == []


def test_sample_schedule_respects_calendar():
    saturday = ServiceDay(date(2027, 3, 13), TZ)
    assert [d.train_number for d in sample_schedule().departures("CENTRAL", saturday)] == ["901"]
    holiday = ServiceDay(date(2027, 7, 5), TZ)  # a Monday running the weekend service
    assert [d.train_number for d in sample_schedule().departures("CENTRAL", holiday)] == ["901"]


def test_late_night_departure_keeps_its_service_date():
    last = sample_schedule().departures("NORTHFIELD", ServiceDay(NOW.date(), TZ))[-1]
    assert last.scheduled.time == datetime(2027, 3, 11, 1, 10, tzinfo=TZ)
    assert last.service_date == date(2027, 3, 10)


def test_lines_for_train():
    schedule = sample_schedule()
    assert sorted(schedule.lines_for_train("100", ServiceDay(NOW.date(), TZ))) == ["BLUE", "RED"]
    assert list(schedule.lines_for_train("100", ServiceDay(date(2027, 3, 13), TZ))) == []
    assert list(schedule.lines_for_train("4242", ServiceDay(NOW.date(), TZ))) == []


def test_stations_lines_and_stamp():
    schedule = sample_schedule()
    central = next(s for s in schedule.stations() if s.id == "CENTRAL")
    assert (central.name, central.line_ids) == ("Central Terminal", ("BLUE", "RED"))
    assert len(schedule.stations()) == 5 and {l.id for l in schedule.lines()} == {"RED", "BLUE"}
    assert schedule.stamp().name == "schedule"
    assert schedule.calendar().services_on(NOW.date()) == {"WK"}


def test_dep_builds_a_scheduled_departure():
    d = dep("RED", "101", "CENTRAL", "17:40")
    assert d.scheduled == TimeReading(datetime(2027, 3, 10, 17, 40, tzinfo=TZ), "scheduled")
    assert (d.direction, d.service_date, d.terminates) == ("outbound", NOW.date(), False)


def test_fixed_clock_advances():
    clock = FixedClock()
    assert clock.now() == NOW
    clock.advance(30)
    assert clock.now() == NOW + timedelta(seconds=30)


async def test_in_memory_feed_counts_and_fails():
    feed = InMemoryFeed()
    snapshot = await feed.alerts()
    assert feed.calls["alerts"] == 1
    assert snapshot.items == () and snapshot.stamp == SourceStamp("alerts", NOW)
    assert (await feed.trip_updates()).stamp.name == "trip_updates"
    assert (await feed.vehicle_positions()).stamp.name == "vehicle_positions"
    feed.fail = True
    with pytest.raises(Unavailable):
        await feed.alerts()
    assert feed.calls["alerts"] == 2


async def test_in_memory_feed_waits_on_its_gate():
    feed = InMemoryFeed()
    feed.gate = asyncio.Event()
    task = asyncio.create_task(feed.alerts())
    await asyncio.sleep(0)
    assert not task.done()
    feed.gate.set()
    await task


def test_system_clock_reports_time_in_its_zone():
    now = SystemClock(TZ).now()
    assert now.tzinfo == TZ
    assert abs(now - datetime.now(TZ)) < timedelta(seconds=5)


def test_departures_at_the_same_time_are_ordered_by_line_then_train_number():
    base = sample_schedule()
    same_time = [
        TripTemplate("WK", line, number, "outbound", "Somewhere", (("CENTRAL", "09:00:00"), ("LAKESIDE", "09:30:00")))
        for line, number in (("RED", "7"), ("BLUE", "9"), ("BLUE", "8"))
    ]
    schedule = InMemorySchedule(base.stations(), base.lines(), base.calendar(), same_time)
    got = schedule.departures("CENTRAL", ServiceDay(NOW.date(), TZ))
    assert [(d.line_id, d.train_number) for d in got] == [("BLUE", "8"), ("BLUE", "9"), ("RED", "7")]
