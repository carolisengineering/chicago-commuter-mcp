"""The interfaces services depend on. Adapters implement them; tests use in-memory test doubles."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from commuter_mcp.domain.model import (
    Alert,
    Departure,
    FeedSnapshot,
    Line,
    SourceStamp,
    Station,
    TripUpdate,
    VehiclePosition,
)
from commuter_mcp.domain.service_calendar import ServiceCalendar
from commuter_mcp.domain.service_day import ServiceDay


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware, in the agency's time zone."""
        ...


class RealtimeFeed(Protocol):
    """The three live feeds. Each method raises Unavailable when it has nothing usable to return."""

    async def trip_updates(self) -> FeedSnapshot[TripUpdate]: ...

    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]: ...

    async def alerts(self) -> FeedSnapshot[Alert]: ...


class ScheduleRepository(Protocol):
    def stations(self) -> Sequence[Station]: ...

    def lines(self) -> Sequence[Line]: ...

    def agency_names(self) -> Sequence[str]:
        """Names of the agencies the schedule covers; empty when it doesn't say."""
        ...

    def calendar(self) -> ServiceCalendar: ...

    def departures(
        self, station_id: str, day: ServiceDay, to_station_id: str | None = None
    ) -> Sequence[Departure]:
        """Scheduled departures at a station for the services running on `day`.

        Sorted by scheduled time, then line ID, then train number, so trains that
        leave at the same moment always come back in the same order. No live time.
        With `to_station_id`, only trains that reach that station later on the same trip.
        """
        ...

    def lines_for_train(self, train_number: str, day: ServiceDay) -> Sequence[str]:
        """IDs of the lines a train number runs on that day."""
        ...

    def stamp(self) -> SourceStamp:
        """The schedule as a data source, with when it was published."""
        ...
