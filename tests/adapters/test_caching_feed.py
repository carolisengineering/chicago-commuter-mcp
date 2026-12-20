import asyncio
import gc
import logging
import weakref
from datetime import timedelta

import pytest

from commuter_mcp.adapters import caching_feed
from commuter_mcp.adapters.caching_feed import CachingRealtimeFeed
from commuter_mcp.domain.errors import Unavailable
from tests.doubles import NOW, FixedClock, InMemoryFeed


def make(feed, clock, fetch_timeout=timedelta(seconds=5)):
    return CachingRealtimeFeed(feed, clock, timedelta(seconds=30), timedelta(minutes=5), fetch_timeout)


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
        self.gate: asyncio.Event | None = None

    async def alerts(self):
        self.calls += 1
        if self.gate is not None:
            await self.gate.wait()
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


async def test_canceled_caller_does_not_stop_the_fetch():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event(); cache = make(feed, clock)
    first = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); first.cancel()
    with pytest.raises(asyncio.CancelledError): await first
    feed.gate.set(); clock.advance(5)
    assert (await cache.alerts()).stamp.name == "alerts" and feed.calls["alerts"] == 1


async def test_other_waiters_survive_a_canceled_caller():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event(); cache = make(feed, clock)
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(5)]
    await asyncio.sleep(0); tasks[0].cancel(); feed.gate.set()
    results = await asyncio.gather(*tasks[1:])
    assert len(results) == 4 and feed.calls["alerts"] == 1


async def test_fetch_past_the_deadline_is_a_failed_refresh():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event()   # never set
    cache = make(feed, clock, fetch_timeout=timedelta(milliseconds=10))
    for _ in range(2):
        with pytest.raises(Unavailable): await cache.alerts()
    assert feed.calls["alerts"] == 1


async def test_deadline_failure_serves_last_good():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock, fetch_timeout=timedelta(milliseconds=10))
    first = await cache.trip_updates(); clock.advance(30); feed.gate = asyncio.Event()
    assert await cache.trip_updates() is first and feed.calls["trip_updates"] == 2


async def test_unavailable_carries_the_inner_error_as_its_cause():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable) as e: await make(feed, FixedClock()).alerts()
    assert str(e.value) == "Live train data is not available right now."
    assert isinstance(e.value.__cause__, Unavailable) and str(e.value.__cause__) == "The alerts feed is unavailable."


async def test_unexpected_error_reaches_every_waiter():
    feed = _BrokenFeed(); feed.gate = asyncio.Event(); cache = make(feed, FixedClock())
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(5)]
    await asyncio.sleep(0); feed.gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(r, RuntimeError) for r in results) and feed.calls == 1


async def test_unexpected_error_with_no_waiter_left_is_retrieved():
    loop = asyncio.get_running_loop()
    reported = []
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    feed, clock = _BrokenFeed(), FixedClock(); feed.gate = asyncio.Event(); cache = make(feed, clock)
    caller = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); caller.cancel()
    with pytest.raises(asyncio.CancelledError): await caller
    feed.gate.set()
    for _ in range(3): await asyncio.sleep(0)
    gc.collect()
    assert reported == []
    clock.advance(5)
    with pytest.raises(Unavailable): await cache.alerts()
    assert feed.calls == 1


async def test_refresh_in_flight_past_the_ttl_is_joined_not_doubled():      # Review Focus 2
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event()
    cache = make(feed, clock, fetch_timeout=timedelta(seconds=60))
    first = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); clock.advance(31)
    second = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); feed.gate.set()
    await asyncio.gather(first, second); assert feed.calls["alerts"] == 1


class _Payload:
    """Stands in for a large response body; weakref-able so the test can see when it is freed."""


class _HoldingFeed(InMemoryFeed):
    """Fails from inside a nested frame that holds a payload in a local, as a decode failure does."""

    def __init__(self) -> None:
        super().__init__()
        self.payload_ref = None

    async def alerts(self):
        payload = _Payload()
        self.payload_ref = weakref.ref(payload)
        self._decode(payload)

    def _decode(self, payload):
        raise Unavailable("The live feed returned unreadable data.")


async def test_stored_refresh_error_does_not_keep_the_failed_fetchs_locals_alive():
    feed = _HoldingFeed(); cache = make(feed, FixedClock())
    with pytest.raises(Unavailable) as e: await cache.alerts()
    gc.collect()
    assert feed.payload_ref() is None
    assert isinstance(e.value.__cause__, Unavailable)
    assert str(e.value.__cause__) == "The live feed returned unreadable data."
    assert cache._entries["alerts"].error is e.value.__cause__


async def test_unexpected_error_releases_frames_and_still_reaches_the_waiter():
    class Feed(_HoldingFeed):
        def _decode(self, payload):
            raise RuntimeError("boom")

    feed = Feed(); cache = make(feed, FixedClock())
    with pytest.raises(RuntimeError, match="boom"): await cache.alerts()
    gc.collect()
    assert feed.payload_ref() is None


async def test_failed_refresh_is_logged(caplog):
    caplog.set_level(logging.WARNING)
    feed = InMemoryFeed()
    feed.fail = True
    with pytest.raises(Unavailable):
        await make(feed, FixedClock()).alerts()
    [record] = [r for r in caplog.records if r.name == caching_feed.__name__]
    assert record.levelno == logging.WARNING
    assert "alerts" in record.getMessage() and "The alerts feed is unavailable." in record.getMessage()


def _stale_records(caplog):
    return [r for r in caplog.records if r.name == caching_feed.__name__ and r.levelno >= logging.WARNING]


async def test_stale_snapshot_rejection_is_logged(caplog):
    caplog.set_level(logging.WARNING)
    cache = make(InMemoryFeed(at=NOW - timedelta(minutes=40)), FixedClock())
    with pytest.raises(Unavailable):
        await cache.alerts()
    texts = [r.getMessage() for r in _stale_records(caplog)]
    assert any("alerts" in t and "2400" in t for t in texts)


async def test_stale_last_good_rejection_is_logged(caplog):
    caplog.set_level(logging.WARNING)
    feed, clock = InMemoryFeed(at=NOW - timedelta(minutes=4)), FixedClock()
    cache = make(feed, clock)
    await cache.trip_updates()
    feed.fail = True
    clock.advance(60)
    caplog.clear()
    with pytest.raises(Unavailable):
        await cache.trip_updates()
    assert any(
        "trip_updates" in r.getMessage() and "not serving" in r.getMessage() and "300" in r.getMessage()
        for r in _stale_records(caplog)
    )


async def test_slightly_old_snapshot_logs_nothing(caplog):
    caplog.set_level(logging.WARNING)
    cache = make(InMemoryFeed(at=NOW - timedelta(seconds=40)), FixedClock())
    await cache.alerts()
    assert _stale_records(caplog) == []
