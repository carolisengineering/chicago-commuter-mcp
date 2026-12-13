import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import Alert, FeedSnapshot, TripUpdate, VehiclePosition
from commuter_mcp.ports import Clock, RealtimeFeed

_UNAVAILABLE = "Live train data is not available right now."


@dataclass
class _Entry:
    """What is kept for one feed: the last good snapshot, when it was fetched, and the last attempt."""

    snapshot: FeedSnapshot | None = None
    fetched_at: datetime | None = None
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
        self._entries: dict[str, _Entry] = {}

    async def trip_updates(self) -> FeedSnapshot[TripUpdate]:
        return await self._get("trip_updates", self._inner.trip_updates)

    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]:
        return await self._get("vehicle_positions", self._inner.vehicle_positions)

    async def alerts(self) -> FeedSnapshot[Alert]:
        return await self._get("alerts", self._inner.alerts)

    async def _get[T](self, name: str, fetch: Callable[[], Awaitable[FeedSnapshot[T]]]) -> FeedSnapshot[T]:
        entry = self._entries.setdefault(name, _Entry())
        if self._is_fresh(entry):
            return self._usable(entry.snapshot)
        async with entry.lock:
            if self._is_fresh(entry):
                return self._usable(entry.snapshot)
            now = self._clock.now()
            if entry.attempted_at is None or now - entry.attempted_at >= self._ttl:
                # Stamped before the call on purpose: any attempt, including one that is canceled
                # or raises something unexpected, may have reached upstream, so it counts toward
                # the polling limit.
                entry.attempted_at = now
                try:
                    entry.snapshot = await fetch()
                except Unavailable:
                    pass
                else:
                    entry.fetched_at = now
                    return self._usable(entry.snapshot)
            if entry.snapshot is not None and now - entry.fetched_at < self._max_stale:
                return self._usable(entry.snapshot)
            raise Unavailable(_UNAVAILABLE)

    def _usable[T](self, snapshot: FeedSnapshot[T]) -> FeedSnapshot[T]:
        """Return the snapshot only if its own stamp is less than `max_stale` old."""
        if self._clock.now() - snapshot.stamp.last_updated >= self._max_stale:
            raise Unavailable(_UNAVAILABLE)
        return snapshot

    def _is_fresh(self, entry: _Entry) -> bool:
        return entry.fetched_at is not None and self._clock.now() - entry.fetched_at < self._ttl
