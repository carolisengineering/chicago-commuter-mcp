"""Departures at a station: the schedule, with live times laid over it."""

import re
from dataclasses import replace
from datetime import datetime, time
from zoneinfo import ZoneInfo

from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import (
    Departure,
    Direction,
    SourceStamp,
    Station,
    TimeReading,
    ToolResult,
    TripUpdate,
)
from commuter_mcp.domain.service_day import ServiceDay
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from commuter_mcp.services.station_lookup import StationLookup

LIVE_UNAVAILABLE = "Live data is unavailable; times are scheduled."
SCHEDULE_MAY_HAVE_CHANGED = "The schedule may have changed; some trains may be missing."
NO_DEPARTURES = "No departures found."
SKEW_MIN_TRIPS = 5  # fewer trips say too little about whether the schedule matches the feed
_HH_MM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


class DeparturesService:
    def __init__(
        self, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock, stations: StationLookup
    ) -> None:
        self._schedule = schedule
        self._feed = feed
        self._clock = clock
        self._stations = stations

    async def next_trains(
        self,
        station: str,
        to_station: str | None = None,
        direction: Direction | None = None,
        after: str | None = None,
        limit: int = 5,
    ) -> ToolResult:
        """The next trains leaving a station. `after` is a 24-hour HH:MM today; anything else raises ValueError."""
        now = self._clock.now()
        start = now if after is None else self._today_at(after, now)
        if not self._schedule.calendar().covers(ServiceDay.around(now)[1].date):
            raise Unavailable("The schedule has expired.")
        origin = self._stations.resolve(station)
        destination = self._stations.resolve(to_station) if to_station is not None else None
        merged, sources, notices = await self._merged(origin, destination)
        upcoming = sorted(
            (
                d
                for d in merged
                if not d.terminates
                and (direction is None or d.direction == direction)
                and d.effective_time >= start
            ),
            key=lambda d: d.effective_time,
        )[: max(limit, 0)]
        if not upcoming:
            notices = (*notices, NO_DEPARTURES)
        return ToolResult(data={"station": origin, "departures": upcoming}, sources=sources, notices=notices)

    @staticmethod
    def _today_at(after: str, now: datetime) -> datetime:
        match = _HH_MM.fullmatch(after)
        if match is None:
            raise ValueError(f"after must be a 24-hour HH:MM time, not {after!r}")
        zone = ServiceDay.around(now)[1].tz
        return datetime.combine(now.astimezone(zone).date(), time(int(match[1]), int(match[2])), tzinfo=zone)

    async def _merged(
        self, station: Station, to_station: Station | None
    ) -> tuple[list[Departure], tuple[SourceStamp, ...], tuple[str, ...]]:
        """Scheduled departures for yesterday, today and tomorrow, with live times applied.

        Includes terminating trains and every direction; callers filter. Returns the
        departures, the sources used, and any notices about the data.
        """
        days = ServiceDay.around(self._clock.now())
        to_id = to_station.id if to_station is not None else None
        scheduled = [d for day in days for d in self._schedule.departures(station.id, day, to_id)]
        sources = [self._schedule.stamp()]
        notices: list[str] = []
        try:
            snapshot = await self._feed.trip_updates()
        except Unavailable:
            return scheduled, tuple(sources), (LIVE_UNAVAILABLE,)
        sources.append(snapshot.stamp)
        by_trip = {(u.line_id, u.train_number, u.service_date): u for u in snapshot.items}
        merged = [self._with_live(d, by_trip.get((d.line_id, d.train_number, d.service_date))) for d in scheduled]
        if self._looks_skewed(snapshot.items, days[0].tz):
            notices.append(SCHEDULE_MAY_HAVE_CHANGED)
        return merged, tuple(sources), tuple(notices)

    @staticmethod
    def _with_live(departure: Departure, update: TripUpdate | None) -> Departure:
        if update is None:
            return departure
        if update.canceled:
            return replace(departure, status="canceled")
        stop = next((s for s in update.stops if s.stop_id == departure.station_id), None)
        if stop is None or stop.no_data:
            return departure
        if stop.skipped:
            return replace(departure, status="skipped")
        moment = stop.departure or stop.arrival
        if moment is None:
            return departure
        return replace(departure, live=TimeReading(moment, "live"))

    def _looks_skewed(self, updates: tuple[TripUpdate, ...], tz: ZoneInfo) -> bool:
        """True when the feed has many trips and fewer than half are trains the schedule knows."""
        if len(updates) < SKEW_MIN_TRIPS:
            return False
        found = sum(1 for u in updates if self._schedule.lines_for_train(u.train_number, ServiceDay(u.service_date, tz)))
        return found * 2 < len(updates)
