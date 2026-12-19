"""In-memory stand-ins for the ports, plus the sample schedule every service test uses.

The sample data is invented. It mirrors tests/fixtures/gtfs (see the plan overview),
so the SQLite repository can be checked against this in-memory schedule.
"""

import asyncio
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import (
    Alert,
    Departure,
    Direction,
    FeedSnapshot,
    Line,
    SourceStamp,
    Station,
    StopUpdate,
    TimeReading,
    TripUpdate,
    VehiclePosition,
)
from commuter_mcp.domain.service_calendar import CalendarException, ServiceCalendar, WeeklyService
from commuter_mcp.domain.service_day import ServiceDay

TZ = ZoneInfo("America/Chicago")
NOW = datetime(2027, 3, 10, 17, 15, tzinfo=TZ)  # a Wednesday
PUBLISHED = datetime(2027, 3, 9, 2, 20, 3, tzinfo=TZ)

# The settings every test must give: feed credentials, feed URLs, and the disclaimer.
BASE = dict(
    feed_api_key="k",
    feed_trip_updates_url="https://x/t",
    feed_vehicle_positions_url="https://x/p",
    feed_alerts_url="https://x/a",
    disclaimer="Not affiliated with the agency.",
    allowed_hosts=["testserver"],
)


class FixedClock:
    def __init__(self, now: datetime = NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


class InMemoryFeed:
    def __init__(
        self,
        trip_updates: Sequence[TripUpdate] = (),
        positions: Sequence[VehiclePosition] = (),
        alerts: Sequence[Alert] = (),
        at: datetime = NOW,
    ) -> None:
        self._items = {
            "trip_updates": tuple(trip_updates),
            "vehicle_positions": tuple(positions),
            "alerts": tuple(alerts),
        }
        self._at = at
        self.calls: Counter[str] = Counter()
        self.fail = False
        self.gate: asyncio.Event | None = None

    async def _fetch(self, name: str) -> FeedSnapshot:
        self.calls[name] += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise Unavailable(f"The {name} feed is unavailable.")
        return FeedSnapshot(self._items[name], SourceStamp(name, self._at))

    async def trip_updates(self) -> FeedSnapshot[TripUpdate]:
        return await self._fetch("trip_updates")

    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]:
        return await self._fetch("vehicle_positions")

    async def alerts(self) -> FeedSnapshot[Alert]:
        return await self._fetch("alerts")


@dataclass(frozen=True)
class TripTemplate:
    service_id: str
    line_id: str
    train_number: str
    direction: Direction
    headsign: str
    stops: tuple[tuple[str, str], ...]  # (station_id, schedule time), in stop order


class InMemorySchedule:
    def __init__(
        self,
        stations: Sequence[Station],
        lines: Sequence[Line],
        calendar: ServiceCalendar,
        trips: Sequence[TripTemplate],
        published: datetime = PUBLISHED,
        agency_names: Sequence[str] = (),
    ) -> None:
        self._agency_names = tuple(agency_names)
        self._stations = tuple(stations)
        self._lines = tuple(lines)
        self._calendar = calendar
        self._trips = tuple(trips)
        self._published = published

    def stations(self) -> Sequence[Station]:
        return self._stations

    def lines(self) -> Sequence[Line]:
        return self._lines

    def agency_names(self) -> Sequence[str]:
        return self._agency_names

    def calendar(self) -> ServiceCalendar:
        return self._calendar

    def _running(self, day: ServiceDay) -> list[TripTemplate]:
        services = self._calendar.services_on(day.date)
        return [trip for trip in self._trips if trip.service_id in services]

    def departures(
        self, station_id: str, day: ServiceDay, to_station_id: str | None = None
    ) -> Sequence[Departure]:
        found = []
        for trip in self._running(day):
            stop_ids = [stop_id for stop_id, _ in trip.stops]
            for index, (stop_id, gtfs_time) in enumerate(trip.stops):
                if stop_id != station_id:
                    continue
                if to_station_id is not None and to_station_id not in stop_ids[index + 1 :]:
                    continue
                found.append(
                    Departure(
                        line_id=trip.line_id,
                        train_number=trip.train_number,
                        direction=trip.direction,
                        headsign=trip.headsign,
                        station_id=station_id,
                        service_date=day.date,
                        scheduled=TimeReading(day.at(gtfs_time), "scheduled"),
                        terminates=index == len(trip.stops) - 1,
                    )
                )
        return sorted(found, key=lambda d: (d.scheduled.time, d.line_id, d.train_number))

    def lines_for_train(self, train_number: str, day: ServiceDay) -> Sequence[str]:
        return sorted({trip.line_id for trip in self._running(day) if trip.train_number == train_number})

    def stamp(self) -> SourceStamp:
        return SourceStamp("schedule", self._published)


def sample_schedule() -> InMemorySchedule:
    start, end = date(2027, 1, 4), date(2027, 12, 31)
    calendar = ServiceCalendar(
        weekly=(
            WeeklyService("WK", frozenset({0, 1, 2, 3, 4}), start, end),
            WeeklyService("WE", frozenset({5, 6}), start, end),
        ),
        exceptions=(
            CalendarException("WK", date(2027, 7, 5), added=False),
            CalendarException("WE", date(2027, 7, 5), added=True),
        ),
    )
    stations = (
        Station("CENTRAL", "Central Terminal", ("BLUE", "RED")),
        Station("NORTHGATE", "North Gate", ("RED",)),
        Station("NORTHFIELD", "Northfield", ("RED",)),
        Station("LAKESIDE", "Lakeside", ("BLUE",)),
        Station("HARBOR", "Harbor Point", ("BLUE",)),
    )
    lines = (Line("RED", "Red Line"), Line("BLUE", "Blue Line"))

    def red_out(service: str, number: str, *times: str) -> TripTemplate:
        return TripTemplate(service, "RED", number, "outbound", "Northfield",
                        tuple(zip(("CENTRAL", "NORTHGATE", "NORTHFIELD"), times)))

    trips = (
        TripTemplate("WK", "RED", "100", "inbound", "Central Terminal",
                 (("NORTHFIELD", "17:00:00"), ("NORTHGATE", "17:10:00"), ("CENTRAL", "17:30:00"))),
        red_out("WK", "101", "17:40:00", "18:00:00", "18:10:00"),
        red_out("WK", "103", "18:40:00", "19:00:00", "19:10:00"),
        red_out("WK", "199", "24:40:00", "25:00:00", "25:10:00"),
        TripTemplate("WK", "BLUE", "100", "outbound", "Harbor Point",
                 (("CENTRAL", "17:45:00"), ("LAKESIDE", "18:05:00"), ("HARBOR", "18:20:00"))),
        TripTemplate("WK", "BLUE", "102", "inbound", "Central Terminal",
                 (("HARBOR", "17:05:00"), ("LAKESIDE", "17:20:00"), ("CENTRAL", "17:50:00"))),
        red_out("WE", "901", "10:00:00", "10:20:00", "10:30:00"),
    )
    return InMemorySchedule(stations, lines, calendar, trips)


def dep(
    line: str,
    number: str,
    station: str,
    hhmm: str,
    *,
    direction: Direction = "outbound",
    day: date = NOW.date(),
    terminates: bool = False,
) -> Departure:
    """A scheduled departure for ad hoc tests. `hhmm` is a schedule time without seconds."""
    return Departure(
        line_id=line,
        train_number=number,
        direction=direction,
        headsign="",
        station_id=station,
        service_date=day,
        scheduled=TimeReading(ServiceDay(day, TZ).at(f"{hhmm}:00"), "scheduled"),
        terminates=terminates,
    )


def update(
    line: str,
    number: str,
    stop_id: str,
    minutes_late: int,
    *,
    canceled: bool = False,
    skipped: bool = False,
    no_data: bool = False,
) -> TripUpdate:
    """A trip update for today. Its time at `stop_id` is the sample schedule's time plus `minutes_late`.

    A train the sample schedule does not run at that stop today uses NOW as its base time.
    """
    day = ServiceDay(NOW.date(), TZ)
    scheduled = [
        d.scheduled.time
        for d in sample_schedule().departures(stop_id, day)
        if (d.line_id, d.train_number) == (line, number)
    ]
    live = (scheduled[0] if scheduled else NOW) + timedelta(minutes=minutes_late)
    times = (None, None) if skipped or no_data else (live, live)
    stop = StopUpdate(stop_id, times[0], times[1], skipped=skipped, no_data=no_data)
    return TripUpdate(line, number, NOW.date(), canceled, (stop,))


def svc(feed: InMemoryFeed | None = None, clock: FixedClock | None = None):
    """A DeparturesService over the sample schedule, with an empty feed and the fixed clock by default."""
    from commuter_mcp.services.departures import DeparturesService
    from commuter_mcp.services.station_lookup import StationLookup

    schedule = sample_schedule()
    return DeparturesService(schedule, feed or InMemoryFeed(), clock or FixedClock(), StationLookup(schedule))


def pos(line: str, number: str, latitude: float, longitude: float) -> VehiclePosition:
    """A vehicle position for today, reported at NOW."""
    return VehiclePosition(line, number, NOW.date(), latitude, longitude, None, NOW)


def loc(positions: Sequence[VehiclePosition] = ()):
    """A TrainLocationService over the sample schedule, with these positions and the fixed clock."""
    from commuter_mcp.services.train_location import TrainLocationService

    return TrainLocationService(sample_schedule(), InMemoryFeed(positions=positions), FixedClock())


def sample_feed() -> InMemoryFeed:
    """A feed with RED 101 two minutes late at CENTRAL, its position, and one RED alert."""
    return InMemoryFeed(
        trip_updates=[update("RED", "101", "CENTRAL", 2)],
        positions=[pos("RED", "101", 41.88, -87.64)],
        alerts=[Alert("a1", ("RED",), (), "Red Line delays", "Expect short delays.", None)],
    )


def sample_services(feed: InMemoryFeed | None = None, clock: FixedClock | None = None):
    """The four services over the sample schedule, with an empty feed and the fixed clock by default."""
    from commuter_mcp.services.departures import DeparturesService
    from commuter_mcp.services.line_status import LineStatusService
    from commuter_mcp.services.station_lookup import StationLookup
    from commuter_mcp.services.train_location import TrainLocationService
    from commuter_mcp.tools.handlers import Services

    schedule = sample_schedule()
    feed = feed or InMemoryFeed()
    clock = clock or FixedClock()
    stations = StationLookup(schedule)
    return Services(
        stations=stations,
        departures=DeparturesService(schedule, feed, clock, stations),
        line_status=LineStatusService(schedule, feed, clock),
        train_location=TrainLocationService(schedule, feed, clock),
    )
