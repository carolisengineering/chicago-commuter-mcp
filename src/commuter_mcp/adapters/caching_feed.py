import asyncio
import logging
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import Alert, FeedSnapshot, TripUpdate, VehiclePosition
from commuter_mcp.ports import Clock, RealtimeFeed

logger = logging.getLogger(__name__)

_UNAVAILABLE = "Live train data is not available right now."


def _release_frames(error: BaseException | None) -> None:
    """Clear the locals of the finished frames in an error's traceback and in its cause chain.

    A stored error would otherwise keep alive everything those frames held, such as a response
    body. The message, the chain and the traceback lines stay. Frames still running are skipped.
    """
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        traceback.clear_frames(error.__traceback__)
        error = error.__cause__ or error.__context__


@dataclass(frozen=True, slots=True)
class _Fetched:
    """A good snapshot and the time it was fetched."""

    snapshot: FeedSnapshot
    at: datetime


@dataclass
class _Entry:
    """What is kept for one feed: the last good fetch, the last attempt, the refresh task in
    flight, and the error from the last failed refresh."""

    fetched: _Fetched | None = None
    attempted_at: datetime | None = None
    task: asyncio.Task[None] | None = None
    error: Exception | None = None


class CachingRealtimeFeed:
    """Wraps a RealtimeFeed with a per-feed cache, one shared refresh task per feed, and failure backoff.

    A snapshot is fresh for `ttl`. After a failed refresh the feed is not tried again until
    `ttl` has passed. The last good snapshot covers failures for up to `max_stale`. A refresh
    that takes longer than `fetch_timeout` (measured on the event loop's clock) is a failed one.
    Callers wait on the refresh through a shield, so a canceled caller never stops it.
    """

    def __init__(
        self,
        inner: RealtimeFeed,
        clock: Clock,
        ttl: timedelta,
        max_stale: timedelta,
        fetch_timeout: timedelta,
    ) -> None:
        self._inner = inner
        self._clock = clock
        self._ttl = ttl
        self._max_stale = max_stale
        self._fetch_timeout = fetch_timeout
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
            return self._usable(name, fresh)
        if entry.task is None:
            now = self._clock.now()
            if entry.attempted_at is not None and now - entry.attempted_at < self._ttl:
                return self._last_good(name, entry)
            # Stamped before the fetch starts: the attempt counts toward the polling limit
            # whatever happens to the callers.
            entry.attempted_at = now
            entry.task = asyncio.create_task(self._refresh(name, entry, fetch, now))
            entry.task.add_done_callback(lambda task: self._finished(entry, task))
        await asyncio.shield(entry.task)
        if (fresh := self._fresh(entry)) is not None:
            return self._usable(name, fresh)
        return self._last_good(name, entry)

    async def _refresh[T](
        self, name: str, entry: _Entry, fetch: Callable[[], Awaitable[FeedSnapshot[T]]], attempted_at: datetime
    ) -> None:
        try:
            async with asyncio.timeout(self._fetch_timeout.total_seconds()):
                snapshot = await fetch()
        except (Unavailable, TimeoutError) as error:
            self._failed(name, entry, error)
        except Exception as error:
            self._failed(name, entry, error)
            raise
        else:
            entry.fetched = _Fetched(snapshot, attempted_at)
            entry.error = None

    @staticmethod
    def _failed(name: str, entry: _Entry, error: Exception) -> None:
        """Store a failed refresh's error, its frames released, and log it."""
        _release_frames(error)
        entry.error = error
        # A deadline's TimeoutError has no message of its own.
        logger.warning("Refresh of the %s feed failed: %s", name, str(error) or type(error).__name__)

    @staticmethod
    def _finished(entry: _Entry, task: asyncio.Task[None]) -> None:
        entry.task = None
        if not task.cancelled():
            task.exception()  # retrieved here, so it is never reported as unretrieved

    def _last_good[T](self, name: str, entry: _Entry) -> FeedSnapshot[T]:
        if entry.fetched is not None and self._clock.now() - entry.fetched.at < self._max_stale:
            return self._usable(name, entry.fetched.snapshot)
        raise Unavailable(_UNAVAILABLE) from entry.error

    def _usable[T](self, name: str, snapshot: FeedSnapshot[T]) -> FeedSnapshot[T]:
        """Return the snapshot only if its own stamp is less than `max_stale` old."""
        age = self._clock.now() - snapshot.stamp.last_updated
        if age >= self._max_stale:
            logger.warning(
                "The %s feed's data is %d seconds old (limit %d); not serving it",
                name,
                age.total_seconds(),
                self._max_stale.total_seconds(),
            )
            raise Unavailable(_UNAVAILABLE)
        return snapshot

    def _fresh(self, entry: _Entry) -> FeedSnapshot | None:
        fetched = entry.fetched
        if fetched is not None and self._clock.now() - fetched.at < self._ttl:
            return fetched.snapshot
        return None
