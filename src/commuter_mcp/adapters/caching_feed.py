import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import Alert, FeedSnapshot, TripUpdate, VehiclePosition
from commuter_mcp.ports import Clock, RealtimeFeed

_UNAVAILABLE = "Live train data is not available right now."


@dataclass(frozen=True, slots=True)
class _Fetched:
    """A good snapshot and the time it was fetched."""

    snapshot: FeedSnapshot
    at: datetime


@dataclass
class _Entry:
    """What is kept for one feed: the last good fetch and the last attempt."""

    fetched: _Fetched | None = None
    attempted_at: datetime | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class CachingRealtimeFeed:
    """Wraps a RealtimeFeed with a per-feed cache, one refresh at a time, and failure backoff.

    A snapshot is fresh for `ttl`. After a failed refresh the feed is not tried again until
    `ttl` has passed. The last good snapshot covers failures for up to `max_stale`.
    """

    def __init__(self, inner: RealtimeFeed, clock: Clock, ttl: timedelta, max_stale: timedelta) -> None:
        self._inner = inner
        self._clock = clock
        self._ttl = ttl
        self._max_stale = max_stale
        self._entries = {
            "trip_updates": _Entry(),
            "vehicle_positions": _Entry(),
            "alerts": _Entry(),
        }

    async def trip_updates(self) -> FeedSnapshot[TripUpdate]:
        return await self._get("trip_updates", self._inner.trip_updates)

    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]:
        return await self._get("vehicle_positions", self._inner.vehicle_positions)

    async def alerts(self) -> FeedSnapshot[Alert]:
        return await self._get("alerts", self._inner.alerts)

    async def _get[T](self, name: str, fetch: Callable[[], Awaitable[FeedSnapshot[T]]]) -> FeedSnapshot[T]:
        entry = self._entries[name]
        if (fresh := self._fresh(entry)) is not None:
            return self._usable(fresh)
        async with entry.lock:
            if (fresh := self._fresh(entry)) is not None:
                return self._usable(fresh)
            now = self._clock.now()
            if entry.attempted_at is None or now - entry.attempted_at >= self._ttl:
                # Stamped before the call on purpose: any attempt, including one that is canceled
                # or raises something unexpected, may have reached upstream, so it counts toward
                # the polling limit.
                entry.attempted_at = now
                try:
                    snapshot = await fetch()
                except Unavailable:
                    pass
                else:
                    entry.fetched = _Fetched(snapshot, now)
                    return self._usable(snapshot)
            if entry.fetched is not None and now - entry.fetched.at < self._max_stale:
                return self._usable(entry.fetched.snapshot)
            raise Unavailable(_UNAVAILABLE)

    def _usable[T](self, snapshot: FeedSnapshot[T]) -> FeedSnapshot[T]:
        """Return the snapshot only if its own stamp is less than `max_stale` old."""
        if self._clock.now() - snapshot.stamp.last_updated >= self._max_stale:
            raise Unavailable(_UNAVAILABLE)
        return snapshot

    def _fresh(self, entry: _Entry) -> FeedSnapshot | None:
        fetched = entry.fetched
        if fetched is not None and self._clock.now() - fetched.at < self._ttl:
            return fetched.snapshot
        return None
