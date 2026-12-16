from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound, Unavailable
from commuter_mcp.domain.model import Line
from commuter_mcp.services.train_location import TrainLocationService
from tests.doubles import NOW, TZ, FixedClock, InMemoryFeed, loc, pos, sample_schedule


async def test_location_reports_position_with_live_label():
    r = await loc(positions=(pos("RED", "101", 41.9, -87.7),)).train_location("101")
    assert (r.data["line"].id, r.data["latitude"], r.data["longitude"]) == ("RED", 41.9, -87.7)
    assert r.data["train_number"] == "101" and r.data["bearing"] is None
    assert r.data["reported_at"].source == "live" and [s.name for s in r.sources] == ["vehicle_positions"]


async def test_location_ambiguous_across_lines_then_resolved_by_line():
    service = loc(positions=(pos("RED", "100", 1.0, 1.0), pos("BLUE", "100", 2.0, 2.0)))
    with pytest.raises(Ambiguous) as e: await service.train_location("100")
    assert e.value.candidates == ("BLUE", "RED")
    assert (await service.train_location("100", line="blue")).data["latitude"] == 2.0


@pytest.mark.parametrize("number, text", [("4242", "No train 4242"), ("103", "not reporting a position"), (" ", "No train number")])
async def test_location_not_found(number, text):
    with pytest.raises(NotFound, match=text): await loc().train_location(number)


async def test_location_accepts_a_hash_prefix():
    r = await loc(positions=(pos("RED", "101", 1.0, 2.0),)).train_location("#101")
    assert r.data["train_number"] == "101"


async def test_location_takes_the_latest_of_several_reports_on_one_line():
    older = replace(pos("RED", "101", 1.0, 1.0), reported_at=NOW - timedelta(minutes=5))
    r = await loc(positions=(older, pos("RED", "101", 2.0, 2.0))).train_location("101")
    assert r.data["latitude"] == 2.0


async def test_location_validates_before_fetching():
    feed = InMemoryFeed()
    service = TrainLocationService(sample_schedule(), feed, FixedClock())
    with pytest.raises(NotFound): await service.train_location(" ")
    with pytest.raises(NotFound): await service.train_location("101", line="green")
    assert feed.calls["vehicle_positions"] == 0


async def test_location_feed_down_is_unavailable():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable): await TrainLocationService(sample_schedule(), feed, FixedClock()).train_location("101")


async def test_location_number_on_two_lines_today_is_ambiguous_before_fetching():
    feed = InMemoryFeed(positions=(pos("RED", "100", 1.0, 1.0),))
    with pytest.raises(Ambiguous, match="Train 100 runs on more than one line today.") as e:
        await TrainLocationService(sample_schedule(), feed, FixedClock()).train_location("100")
    assert e.value.candidates == ("BLUE", "RED")
    assert feed.calls["vehicle_positions"] == 0


async def test_location_unscheduled_number_reporting_on_two_lines_is_ambiguous():
    service = loc(positions=(pos("RED", "555", 1.0, 1.0), pos("BLUE", "555", 2.0, 2.0)))
    with pytest.raises(Ambiguous, match="reporting positions on more than one line") as e:
        await service.train_location("555")
    assert e.value.candidates == ("BLUE", "RED")


async def test_location_number_not_on_the_given_line_today_lists_its_lines():
    with pytest.raises(NotFound, match="Train 102 does not run on the Red Line today.") as e:
        await loc().train_location("102", line="RED")
    assert e.value.candidates == ("BLUE",)


async def test_location_weekend_train_on_a_weekday_does_not_run_today():
    with pytest.raises(NotFound, match="No train 901 runs today."):
        await loc().train_location("901")


async def test_location_reports_a_line_the_schedule_does_not_know():
    r = await loc(positions=(pos("GREEN", "555", 3.0, 4.0),)).train_location("555")
    assert r.data["line"] == Line("GREEN", "GREEN") and r.data["latitude"] == 3.0


async def test_location_latest_report_is_by_instant_across_the_fall_back_hour():
    cdt_0150 = datetime(2027, 11, 7, 1, 50, tzinfo=TZ)  # 01:50 CDT, before the clocks go back
    cst_0110 = datetime(2027, 11, 7, 1, 10, fold=1, tzinfo=TZ)  # 01:10 CST, 20 minutes later
    early = replace(pos("RED", "101", 1.0, 1.0), service_date=date(2027, 11, 7), reported_at=cdt_0150)
    later = replace(pos("RED", "101", 2.0, 2.0), service_date=date(2027, 11, 7), reported_at=cst_0110)
    service = TrainLocationService(sample_schedule(), InMemoryFeed(positions=(early, later)), FixedClock(cst_0110))
    assert (await service.train_location("101")).data["latitude"] == 2.0


def names(error):
    return [s.name for s in error.value.sources]


async def test_blank_train_number_lists_nothing():
    with pytest.raises(NotFound) as e: await loc().train_location("  ")
    assert e.value.sources == ()


async def test_unknown_line_lists_the_schedule():
    with pytest.raises(NotFound) as e: await loc().train_location("101", line="green")
    assert names(e) == ["schedule"]


async def test_two_lines_today_lists_the_schedule():
    with pytest.raises(Ambiguous) as e: await loc().train_location("100")
    assert names(e) == ["schedule"]


async def test_not_reporting_lists_schedule_and_positions():
    with pytest.raises(NotFound) as e: await loc().train_location("103")
    assert names(e) == ["schedule", "vehicle_positions"]


async def test_not_running_today_lists_schedule_and_positions():
    with pytest.raises(NotFound, match="No train 901 runs today.") as e: await loc().train_location("901")
    assert names(e) == ["schedule", "vehicle_positions"]


async def test_not_on_the_line_lists_schedule_and_positions():
    with pytest.raises(NotFound, match="does not run on") as e: await loc().train_location("102", line="RED")
    assert names(e) == ["schedule", "vehicle_positions"]


async def test_reporting_on_two_lines_lists_schedule_and_positions():
    service = loc(positions=(pos("RED", "555", 1.0, 1.0), pos("BLUE", "555", 2.0, 2.0)))
    with pytest.raises(Ambiguous) as e: await service.train_location("555")
    assert names(e) == ["schedule", "vehicle_positions"]


async def test_feed_down_lists_nothing():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable) as e: await TrainLocationService(sample_schedule(), feed, FixedClock()).train_location("101")
    assert e.value.sources == ()
