"""Immutable value objects shared by every layer. No input or output happens here."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, get_args

Direction = Literal["inbound", "outbound"]
TimeSource = Literal["live", "scheduled"]
DepartureStatus = Literal["scheduled", "running", "canceled", "skipped"]


def _require_aware(value: datetime, what: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Line:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class Station:
    id: str
    name: str
    line_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TimeReading:
    """A time plus where it came from. The only form in which a time leaves a service."""

    time: datetime
    source: TimeSource

    def __post_init__(self) -> None:
        _require_aware(self.time, "TimeReading.time")
        if self.source not in get_args(TimeSource):
            raise ValueError(f"TimeReading.source must be one of {get_args(TimeSource)}, not {self.source!r}")


@dataclass(frozen=True, slots=True)
class SourceStamp:
    """One data source and when it was last updated."""

    name: str
    last_updated: datetime

    def __post_init__(self) -> None:
        _require_aware(self.last_updated, "SourceStamp.last_updated")


@dataclass(frozen=True, slots=True)
class Departure:
    """One train at one station on one service date."""

    line_id: str
    train_number: str
    direction: Direction
    headsign: str
    station_id: str
    service_date: date
    scheduled: TimeReading
    live: TimeReading | None = None
    status: DepartureStatus = "scheduled"
    terminates: bool = False

    @property
    def effective_time(self) -> datetime:
        return self.live.time if self.live is not None else self.scheduled.time


@dataclass(frozen=True, slots=True)
class StopUpdate:
    stop_id: str
    arrival: datetime | None
    departure: datetime | None
    skipped: bool = False
    no_data: bool = False

    def __post_init__(self) -> None:
        if self.arrival is not None:
            _require_aware(self.arrival, "StopUpdate.arrival")
        if self.departure is not None:
            _require_aware(self.departure, "StopUpdate.departure")


@dataclass(frozen=True, slots=True)
class TripUpdate:
    line_id: str
    train_number: str
    service_date: date
    canceled: bool
    stops: tuple[StopUpdate, ...]


@dataclass(frozen=True, slots=True)
class VehiclePosition:
    line_id: str
    train_number: str
    service_date: date
    latitude: float
    longitude: float
    bearing: float | None
    reported_at: datetime

    def __post_init__(self) -> None:
        _require_aware(self.reported_at, "VehiclePosition.reported_at")


@dataclass(frozen=True, slots=True)
class Alert:
    id: str
    line_ids: tuple[str, ...]
    station_ids: tuple[str, ...]
    header: str
    description: str
    url: str | None
    # Each pair is (start, end); None is an open side. Empty means no period was given.
    active_periods: tuple[tuple[datetime | None, datetime | None], ...] = ()

    def __post_init__(self) -> None:
        for period in self.active_periods:
            for moment in period:
                if moment is not None:
                    _require_aware(moment, "Alert.active_periods")


@dataclass(frozen=True, slots=True)
class FeedSnapshot[T]:
    """The parsed items of one realtime feed, plus that feed's freshness."""

    items: tuple[T, ...]
    stamp: SourceStamp


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What every service returns. The response envelope is built from it."""

    data: Any
    sources: tuple[SourceStamp, ...]
    notices: tuple[str, ...] = ()
