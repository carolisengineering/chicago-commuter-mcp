from datetime import date, datetime

import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound, Unavailable
from commuter_mcp.domain.model import StopUpdate, TimeReading, TripUpdate
from tests.doubles import NOW, TZ, FixedClock, InMemoryFeed, svc, update


def numbers(result):
    return [(d.line_id, d.train_number) for d in result.data["departures"]]


async def test_lists_upcoming_non_terminating_trains_in_time_order():
    r = await svc().next_trains("Central Terminal")
    assert numbers(r) == [("RED", "101"), ("BLUE", "100"), ("RED", "103"), ("RED", "199"), ("RED", "101")]
    assert [d.service_date for d in r.data["departures"]] == [NOW.date()] * 4 + [date(2027, 3, 11)]
    assert all(d.live is None and d.status == "scheduled" for d in r.data["departures"])
    assert [s.name for s in r.sources] == ["schedule", "trip_updates"]


async def test_live_time_applied_and_reorders():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 10),))
    d = (await svc(feed).next_trains("CENTRAL")).data["departures"]
    assert [(x.line_id, x.train_number) for x in d][:2] == [("BLUE", "100"), ("RED", "101")]
    assert d[1].live == TimeReading(datetime(2027, 3, 10, 17, 50, tzinfo=TZ), "live")
    assert d[1].scheduled.source == "scheduled"


async def test_canceled_and_skipped_are_shown_with_status():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 0, canceled=True),
                                      update("BLUE", "100", "CENTRAL", 0, skipped=True)))
    d = (await svc(feed).next_trains("CENTRAL")).data["departures"]
    assert [(x.train_number, x.status, x.live) for x in d[:2]] == [("101", "canceled", None), ("100", "skipped", None)]


async def test_departure_with_a_live_time_is_running():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 10),))
    departures = (await svc(feed).next_trains("CENTRAL")).data["departures"]
    d = next(x for x in departures if x.train_number == "101" and x.service_date == NOW.date())
    assert (d.status, d.live is not None) == ("running", True)


async def test_departure_with_no_data_stop_is_scheduled():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 0, no_data=True),))
    d = (await svc(feed).next_trains("CENTRAL")).data["departures"][0]
    assert (d.train_number, d.status, d.live) == ("101", "scheduled", None)


async def test_departure_with_a_stop_update_but_no_times_is_scheduled():
    empty = TripUpdate(
        line_id="RED",
        train_number="101",
        service_date=NOW.date(),
        canceled=False,
        stops=(StopUpdate(stop_id="CENTRAL", arrival=None, departure=None),),
    )
    d = (await svc(InMemoryFeed(trip_updates=(empty,))).next_trains("CENTRAL")).data["departures"][0]
    assert (d.train_number, d.status, d.live) == ("101", "scheduled", None)


async def test_unavailable_feed_gives_scheduled_departures():
    feed = InMemoryFeed()
    feed.fail = True
    departures = (await svc(feed).next_trains("CENTRAL")).data["departures"]
    assert departures and all(d.status == "scheduled" for d in departures)


async def test_no_data_stop_keeps_scheduled_time():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 0, no_data=True),))
    assert (await svc(feed).next_trains("CENTRAL")).data["departures"][0].live is None


async def test_to_station_direction_limit_and_after():
    s = svc()
    assert set(numbers(await s.next_trains("CENTRAL", to_station="Harbor Point"))) == {("BLUE", "100")}
    assert numbers(await s.next_trains("NORTHGATE", direction="inbound", after="17:00"))[0] == ("RED", "100")
    assert numbers(await s.next_trains("CENTRAL", limit=1)) == [("RED", "101")]
    assert numbers(await s.next_trains("CENTRAL", after="18:30"))[0] == ("RED", "103")


@pytest.mark.parametrize("after", ["24:00", "7:30", "17:60", "noon", "17:00:00", ""])
async def test_after_must_be_24_hour_time(after):
    with pytest.raises(ValueError):
        await svc().next_trains("CENTRAL", after=after)


async def test_feed_down_falls_back_to_scheduled_with_notice():
    feed = InMemoryFeed()
    feed.fail = True
    r = await svc(feed).next_trains("CENTRAL")
    assert numbers(r)[0] == ("RED", "101") and [s.name for s in r.sources] == ["schedule"]
    assert r.notices == ("Live data is unavailable; times are scheduled.",)


async def test_update_for_unscheduled_train_is_ignored():
    feed = InMemoryFeed(trip_updates=(update("RED", "777", "CENTRAL", 5),))
    assert ("RED", "777") not in numbers(await svc(feed).next_trains("CENTRAL"))


async def test_skew_notice_when_most_updates_match_nothing():
    feed = InMemoryFeed(trip_updates=tuple(update("RED", str(n), "CENTRAL", 0) for n in (701, 702, 703, 704, 101)))
    assert "The schedule may have changed; some trains may be missing." in (await svc(feed).next_trains("CENTRAL")).notices


async def test_no_skew_notice_under_five_trips():
    feed = InMemoryFeed(trip_updates=tuple(update("RED", str(n), "CENTRAL", 0) for n in (701, 702, 703, 704)))
    assert (await svc(feed).next_trains("CENTRAL")).notices == ()


@pytest.mark.parametrize("kwargs", [{"direction": "outbound"}, {"to_station": "NORTHFIELD"}])
async def test_no_departures_gives_empty_list_and_notice(kwargs):
    r = await svc().next_trains("HARBOR", **kwargs)  # outbound trains only end at HARBOR
    assert r.data["departures"] == [] and r.notices == ("No departures found.",)


async def test_expired_schedule_is_unavailable():
    with pytest.raises(Unavailable):
        await svc(clock=FixedClock(datetime(2028, 2, 1, 9, 0, tzinfo=TZ))).next_trains("CENTRAL")


async def test_unknown_station_passes_through():
    with pytest.raises(NotFound):
        await svc().next_trains("zzzzqq")


async def test_after_long_past_today_means_tomorrow():
    evening = FixedClock(datetime(2027, 3, 10, 22, 0, tzinfo=TZ))
    first = (await svc(clock=evening).next_trains("CENTRAL", after="17:00")).data["departures"][0]
    assert (first.line_id, first.train_number, first.service_date) == ("RED", "101", date(2027, 3, 11))
    assert first.scheduled.time == datetime(2027, 3, 11, 17, 40, tzinfo=TZ)


async def test_after_just_passed_still_means_today():
    first = (await svc().next_trains("CENTRAL", after="17:00")).data["departures"][0]  # asked at 17:15
    assert (first.line_id, first.train_number, first.service_date) == ("RED", "101", NOW.date())


async def test_skew_notice_when_updates_name_a_number_on_the_wrong_line():
    pairs = (("BLUE", "101"), ("BLUE", "103"), ("BLUE", "199"), ("RED", "102"), ("RED", "101"))
    feed = InMemoryFeed(trip_updates=tuple(update(line, n, "CENTRAL", 0) for line, n in pairs))
    assert "The schedule may have changed; some trains may be missing." in (await svc(feed).next_trains("CENTRAL")).notices


async def test_unknown_station_lists_the_schedule():
    with pytest.raises(NotFound) as e:
        await svc().next_trains("zzzzqq")
    assert [s.name for s in e.value.sources] == ["schedule"]


async def test_unknown_destination_lists_the_schedule():
    with pytest.raises(NotFound) as e:
        await svc().next_trains("CENTRAL", to_station="zzzzqq")
    assert [s.name for s in e.value.sources] == ["schedule"]


async def test_expired_schedule_lists_the_schedule():
    with pytest.raises(Unavailable) as e:
        await svc(clock=FixedClock(datetime(2028, 2, 1, 9, 0, tzinfo=TZ))).next_trains("CENTRAL")
    assert [s.name for s in e.value.sources] == ["schedule"]


async def test_line_keeps_only_that_lines_trains():
    assert numbers(await svc().next_trains("CENTRAL", line="blue")) == [("BLUE", "100"), ("BLUE", "100")]


async def test_limit_counts_only_the_lines_trains():
    assert numbers(await svc().next_trains("CENTRAL", line="Red Line", limit=2)) == [("RED", "101"), ("RED", "103")]


async def test_line_that_does_not_serve_the_station():
    with pytest.raises(NotFound, match="North Gate is not on the Blue Line.") as e:
        await svc().next_trains("NORTHGATE", line="BLUE")
    assert e.value.candidates == ("RED",)
    assert [s.name for s in e.value.sources] == ["schedule"]


async def test_line_with_no_departures_left_gives_the_notice():
    r = await svc().next_trains("HARBOR", line="blue", direction="outbound")
    assert r.data["departures"] == [] and r.notices == ("No departures found.",)


async def test_ambiguous_line_passes_through():
    with pytest.raises(Ambiguous):
        await svc().next_trains("CENTRAL", line="line")
