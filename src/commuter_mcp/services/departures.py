"""Departures at a station: the schedule, with live times laid over it."""

import re
from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from commuter_mcp.domain.errors import Ambiguous, NotFound, Unavailable
from commuter_mcp.domain.model import (
    Departure,
    Direction,
    Line,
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
RECENT_RUN_WINDOW = timedelta(minutes=30)  # a train that left this recently is still the one being asked about
_HH_MM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def normalize_train_number(text: str) -> str:
    """Strip whitespace and one leading '#'; a blank result raises NotFound."""
    number = text.strip().removeprefix("#").strip()
    if not number:
        raise NotFound("No train number given.")
    return number


def resolve_line(schedule: ScheduleRepository, text: str) -> Line:
    """Match a line ID or name without regard to case; no match raises NotFound listing the line IDs."""
    wanted = text.strip().casefold()
    lines = schedule.lines()
    for line in lines:
        if wanted in (line.id.casefold(), line.name.casefold()):
            return line
    raise NotFound(f'No line matched "{text.strip()}".', [line.id for line in lines])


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
        origin = self._open_station(station, now)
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

    async def train_status(self, train_number: str, station: str, line: str | None = None) -> ToolResult:
        """One train at a station: its scheduled and live times. Picks the run nearest to now."""
        now = self._clock.now()
        stop = self._open_station(station, now)
        number = normalize_train_number(train_number)
        line_id = resolve_line(self._schedule, line).id if line is not None else None
        merged, sources, notices = await self._merged(stop, None)
        matches = [
            d for d in merged if d.train_number == number and (line_id is None or d.line_id == line_id)
        ]
        if not matches:
            today = ServiceDay.around(now)[1]
            if self._schedule.lines_for_train(number, today):
                raise NotFound(f"Train {number} does not stop at {stop.name}.")
            raise NotFound(f"No train {number} in the schedule.")
        line_ids = sorted({d.line_id for d in matches})
        if len(line_ids) > 1:
            raise Ambiguous(f"Train {number} runs on more than one line at {stop.name}.", line_ids)
        matches.sort(key=lambda d: d.effective_time)
        cutoff = now - RECENT_RUN_WINDOW
        train = next((d for d in matches if d.effective_time >= cutoff), matches[-1])
        return ToolResult(data={"station": stop, "train": train}, sources=sources, notices=notices)

    def _open_station(self, station: str, now: datetime) -> Station:
        """Resolve a station name, after checking the schedule has not expired."""
        if not self._schedule.calendar().covers(ServiceDay.around(now)[1].date):
            raise Unavailable("The schedule has expired.")
        return self._stations.resolve(station)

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
