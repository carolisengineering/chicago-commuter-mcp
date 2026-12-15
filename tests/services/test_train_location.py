from dataclasses import replace
from datetime import timedelta

import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound, Unavailable
from commuter_mcp.services.train_location import TrainLocationService
from tests.doubles import NOW, FixedClock, InMemoryFeed, loc, pos, sample_schedule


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
