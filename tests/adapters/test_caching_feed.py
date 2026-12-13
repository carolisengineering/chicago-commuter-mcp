import asyncio
from datetime import timedelta

import pytest

from commuter_mcp.adapters.caching_feed import CachingRealtimeFeed
from commuter_mcp.domain.errors import Unavailable
from tests.doubles import NOW, FixedClock, InMemoryFeed


def make(feed, clock):
    return CachingRealtimeFeed(feed, clock, timedelta(seconds=30), timedelta(minutes=5))


async def test_second_call_within_ttl_uses_cache():
    feed, clock = InMemoryFeed(), FixedClock()
    cache = make(feed, clock)
    await cache.trip_updates()
    clock.advance(29)
    await cache.trip_updates()
    assert feed.calls["trip_updates"] == 1


async def test_refetches_after_ttl():
    feed, clock = InMemoryFeed(), FixedClock()
    cache = make(feed, clock)
    await cache.trip_updates()
    clock.advance(30)
    await cache.trip_updates()
    assert feed.calls["trip_updates"] == 2


async def test_concurrent_requests_share_one_fetch():
    feed, clock = InMemoryFeed(), FixedClock()
    feed.gate = asyncio.Event()
    cache = make(feed, clock)
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(10)]
    await asyncio.sleep(0)
    feed.gate.set()
    await asyncio.gather(*tasks)
    assert feed.calls["alerts"] == 1


async def test_feeds_are_cached_separately():
    feed, clock = InMemoryFeed(), FixedClock()
    cache = make(feed, clock)
    await cache.alerts()
    await cache.vehicle_positions()
    assert feed.calls == {"alerts": 1, "vehicle_positions": 1}


async def test_failure_serves_last_good_with_its_own_stamp():
    feed, clock = InMemoryFeed(), FixedClock()
    cache = make(feed, clock)
    first = await cache.trip_updates()
    feed.fail = True
    clock.advance(60)
    assert await cache.trip_updates() is first
    assert feed.calls["trip_updates"] == 2
    clock.advance(10)
    assert await cache.trip_updates() is first
    assert feed.calls["trip_updates"] == 2


async def test_failure_past_max_stale_raises():
    feed, clock = InMemoryFeed(), FixedClock()
    cache = make(feed, clock)
    await cache.trip_updates()
    feed.fail = True
    clock.advance(300)
    with pytest.raises(Unavailable):
        await cache.trip_updates()


async def test_failure_with_empty_cache_raises():
    feed = InMemoryFeed()
    feed.fail = True
    with pytest.raises(Unavailable):
        await make(feed, FixedClock()).alerts()


async def test_no_retry_within_ttl_after_failure():
    feed, clock = InMemoryFeed(), FixedClock()
    feed.fail = True
    cache = make(feed, clock)
    for _ in range(3):
        with pytest.raises(Unavailable):
            await cache.alerts()
        clock.advance(5)
    assert feed.calls["alerts"] == 1
    clock.advance(30)
    feed.fail = False
    await cache.alerts()
    assert feed.calls["alerts"] == 2


async def test_canceled_fetch_counts_toward_the_polling_limit():
    feed, clock = InMemoryFeed(), FixedClock()
    feed.gate = asyncio.Event()
    cache = make(feed, clock)
    task = asyncio.create_task(cache.alerts())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    feed.gate.set()
    clock.advance(5)
    with pytest.raises(Unavailable):
        await cache.alerts()
    assert feed.calls["alerts"] == 1
    clock.advance(30)
    await cache.alerts()
    assert feed.calls["alerts"] == 2


async def test_snapshot_with_an_old_stamp_is_not_served_and_still_counts_as_a_fetch():
    feed, clock = InMemoryFeed(at=NOW - timedelta(minutes=40)), FixedClock()
    cache = make(feed, clock)
    with pytest.raises(Unavailable):
        await cache.alerts()
    clock.advance(5)
    with pytest.raises(Unavailable):
        await cache.alerts()
    assert feed.calls["alerts"] == 1


async def test_snapshot_with_a_slightly_old_stamp_is_served():
    feed, clock = InMemoryFeed(at=NOW - timedelta(seconds=40)), FixedClock()
    snapshot = await make(feed, clock).alerts()
    assert snapshot.stamp.last_updated == NOW - timedelta(seconds=40)


async def test_last_good_past_max_stale_by_its_stamp_is_not_served_on_failure():
    feed, clock = InMemoryFeed(at=NOW - timedelta(minutes=4)), FixedClock()
    cache = make(feed, clock)
    await cache.trip_updates()
    feed.fail = True
    clock.advance(60)
    with pytest.raises(Unavailable):
        await cache.trip_updates()


async def test_concurrent_waiters_share_a_failed_refresh():
    feed, clock = InMemoryFeed(), FixedClock()
    feed.fail = True
    feed.gate = asyncio.Event()
    cache = make(feed, clock)
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(5)]
    await asyncio.sleep(0)
    feed.gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(r, Unavailable) for r in results)
    assert feed.calls["alerts"] == 1


class _BrokenFeed:
    def __init__(self) -> None:
        self.calls = 0

    async def alerts(self):
        self.calls += 1
        raise RuntimeError("boom")


async def test_unexpected_error_propagates_and_counts_toward_the_polling_limit():
    feed, clock = _BrokenFeed(), FixedClock()
    cache = make(feed, clock)
    with pytest.raises(RuntimeError):
        await cache.alerts()
    clock.advance(5)
    with pytest.raises(Unavailable):
        await cache.alerts()
    assert feed.calls == 1
