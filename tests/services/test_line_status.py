from datetime import datetime, timedelta

import pytest

from commuter_mcp.domain.errors import NotFound, Unavailable
from commuter_mcp.domain.model import Alert
from commuter_mcp.services.line_status import LineStatusService
from tests.doubles import NOW, TZ, FixedClock, InMemoryFeed, sample_schedule


def timed(*periods):
    return Alert("T", ("RED",), (), "Timed", "Text.", None, tuple(periods))


async def red_alerts(alert):
    r = await LineStatusService(sample_schedule(), InMemoryFeed(alerts=(alert,)), FixedClock()).line_status("RED")
    return r.data["alerts"]


async def test_line_status_filters_by_line_and_accepts_name():
    feed = InMemoryFeed(alerts=(Alert("1", ("RED",), (), "Track work", "Expect delays.", None),
                            Alert("2", ("BLUE",), (), "Elevator out", "At Harbor Point.", "https://x")))
    r = await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("red line")
    assert r.data["line"].id == "RED"
    assert r.data["alerts"] == [{"header": "Track work", "description": "Expect delays.", "url": None}]
    assert [s.name for s in r.sources] == ["alerts"]


async def test_line_status_no_alerts_gives_notice_not_a_claim():
    r = await LineStatusService(sample_schedule(), InMemoryFeed(), FixedClock()).line_status("BLUE")
    assert r.data["alerts"] == [] and r.notices == ("No alerts are posted for this line.",)


@pytest.mark.parametrize("line", ["green", "", "  "])
async def test_line_status_unknown_or_blank_line(line):
    with pytest.raises(NotFound): await LineStatusService(sample_schedule(), InMemoryFeed(), FixedClock()).line_status(line)


async def test_line_status_feed_down_is_unavailable():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable): await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("RED")


async def test_line_status_validates_the_line_before_fetching():
    feed = InMemoryFeed()
    with pytest.raises(NotFound): await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("green")
    assert feed.calls["alerts"] == 0


async def test_line_status_leaves_out_an_ended_alert():
    assert await red_alerts(timed((NOW - timedelta(hours=2), NOW - timedelta(hours=1)))) == []
    assert await red_alerts(timed((NOW - timedelta(hours=2), NOW))) == []  # the end is exclusive


async def test_line_status_leaves_out_an_alert_not_yet_started():
    assert await red_alerts(timed((NOW + timedelta(hours=1), None))) == []


async def test_line_status_lists_an_alert_in_effect():
    hour = timedelta(hours=1)
    assert len(await red_alerts(timed((NOW - hour, NOW + hour)))) == 1
    assert len(await red_alerts(timed((NOW, None)))) == 1  # the start is inclusive
    assert len(await red_alerts(timed((None, NOW + hour)))) == 1
    assert len(await red_alerts(timed((NOW - 2 * hour, NOW - hour), (NOW - hour, NOW + hour)))) == 1


async def test_alert_with_no_periods_is_always_listed():
    assert len(await red_alerts(timed())) == 1


async def test_line_status_compares_instants_across_the_fall_back_hour():
    ended = datetime(2027, 11, 7, 1, 30, tzinfo=TZ)  # 01:30 CDT, before the clocks go back
    now = datetime(2027, 11, 7, 1, 15, fold=1, tzinfo=TZ)  # 01:15 CST, 45 minutes after the alert ended
    service = LineStatusService(sample_schedule(), InMemoryFeed(alerts=(timed((None, ended)),)), FixedClock(now))
    assert (await service.line_status("RED")).data["alerts"] == []


async def test_unknown_line_lists_the_schedule():
    with pytest.raises(NotFound) as e:
        await LineStatusService(sample_schedule(), InMemoryFeed(), FixedClock()).line_status("green")
    assert [s.name for s in e.value.sources] == ["schedule"]


async def test_feed_down_lists_nothing():
    feed = InMemoryFeed()
    feed.fail = True
    with pytest.raises(Unavailable) as e:
        await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("RED")
    assert e.value.sources == ()
