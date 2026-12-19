from datetime import date, datetime

import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import TimeReading
from tests.doubles import NOW, TZ, FixedClock, InMemoryFeed, svc, update


async def test_reports_scheduled_and_live_time():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "NORTHGATE", 6),))
    r = await svc(feed).train_status("101", "North Gate")
    t = r.data["train"]
    assert (t.line_id, t.service_date, t.status) == ("RED", NOW.date(), "running")
    assert t.scheduled == TimeReading(datetime(2027, 3, 10, 18, 0, tzinfo=TZ), "scheduled")
    assert t.live == TimeReading(datetime(2027, 3, 10, 18, 6, tzinfo=TZ), "live")


async def test_station_narrows_a_number_used_on_two_lines():
    assert (await svc().train_status("100", "Northgate")).data["train"].line_id == "RED"


async def test_number_on_two_lines_at_shared_station_is_ambiguous():
    with pytest.raises(Ambiguous) as e:
        await svc().train_status("100", "Central Terminal")
    assert e.value.candidates == ("BLUE", "RED")


async def test_line_parameter_resolves_ambiguity_and_includes_terminating_train():
    t = (await svc().train_status(" #100 ", "CENTRAL", line="red line")).data["train"]
    assert (t.line_id, t.terminates) == ("RED", True)


async def test_line_given_with_extra_words():
    t = (await svc().train_status("100", "CENTRAL", line="the Red Line train")).data["train"]
    assert t.line_id == "RED"


async def test_picks_next_run_once_todays_is_long_past():
    late = FixedClock(datetime(2027, 3, 10, 23, 0, tzinfo=TZ))
    assert (await svc(clock=late).train_status("101", "CENTRAL")).data["train"].service_date == date(2027, 3, 11)


async def test_keeps_todays_run_when_it_left_under_30_minutes_ago():
    just_after = FixedClock(datetime(2027, 3, 10, 18, 0, tzinfo=TZ))
    assert (await svc(clock=just_after).train_status("101", "CENTRAL")).data["train"].service_date == NOW.date()


@pytest.mark.parametrize(
    "number, station, text",
    [
        ("101", "Harbor Point", "does not stop at Harbor Point"),
        ("4242", "CENTRAL", "No train 4242"),
        ("  ", "CENTRAL", "No train number"),
    ],
)
async def test_not_found_messages(number, station, text):
    with pytest.raises(NotFound, match=text):
        await svc().train_status(number, station)


async def test_unknown_line_lists_lines():
    with pytest.raises(NotFound) as e:
        await svc().train_status("101", "CENTRAL", line="green")
    assert set(e.value.candidates) == {"RED", "BLUE"}


async def test_keeps_todays_run_exactly_30_minutes_after_it_left():
    at_edge = FixedClock(datetime(2027, 3, 10, 18, 10, tzinfo=TZ))
    assert (await svc(clock=at_edge).train_status("101", "CENTRAL")).data["train"].service_date == NOW.date()


async def test_picks_tomorrows_run_31_minutes_after_todays_left():
    past_edge = FixedClock(datetime(2027, 3, 10, 18, 11, tzinfo=TZ))
    assert (await svc(clock=past_edge).train_status("101", "CENTRAL")).data["train"].service_date == date(2027, 3, 11)


async def test_number_not_on_the_given_line_today_lists_its_lines():
    with pytest.raises(NotFound, match="Train 102 does not run on the Red Line today.") as e:
        await svc().train_status("102", "CENTRAL", line="RED")
    assert e.value.candidates == ("BLUE",)


async def test_weekend_train_on_a_weekday_does_not_run_today():
    with pytest.raises(NotFound, match="No train 901 runs today."):
        await svc().train_status("901", "CENTRAL")


def names(error):
    return [s.name for s in error.value.sources]


async def test_blank_train_number_lists_nothing():
    with pytest.raises(NotFound) as e:
        await svc().train_status("  ", "CENTRAL")
    assert e.value.sources == ()


async def test_unknown_line_lists_the_schedule():
    with pytest.raises(NotFound) as e:
        await svc().train_status("101", "CENTRAL", line="green")
    assert names(e) == ["schedule"]


async def test_does_not_stop_lists_what_merged_read():
    with pytest.raises(NotFound) as e:
        await svc().train_status("101", "Harbor Point")
    assert names(e) == ["schedule", "trip_updates"]


async def test_does_not_stop_with_feed_down_lists_the_schedule():
    feed = InMemoryFeed()
    feed.fail = True
    with pytest.raises(NotFound) as e:
        await svc(feed).train_status("101", "Harbor Point")
    assert names(e) == ["schedule"]


async def test_two_lines_at_a_station_lists_what_merged_read():
    with pytest.raises(Ambiguous) as e:
        await svc().train_status("100", "Central Terminal")
    assert names(e) == ["schedule", "trip_updates"]


async def test_train_not_running_lists_what_merged_read():
    with pytest.raises(NotFound, match="No train 901 runs today.") as e:
        await svc().train_status("901", "CENTRAL")
    assert names(e) == ["schedule", "trip_updates"]


async def test_train_not_on_the_line_lists_what_merged_read():
    with pytest.raises(NotFound, match="does not run on") as e:
        await svc().train_status("102", "CENTRAL", line="RED")
    assert names(e) == ["schedule", "trip_updates"]
