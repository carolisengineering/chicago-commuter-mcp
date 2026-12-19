"""ScheduleRepository backed by the SQLite file that commuter_mcp.schedule.build writes."""

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from commuter_mcp.domain.model import Departure, Line, SourceStamp, Station, TimeReading
from commuter_mcp.domain.service_calendar import CalendarException, ServiceCalendar, WeeklyService
from commuter_mcp.domain.service_day import ServiceDay
from commuter_mcp.schedule.schema import SCHEMA_VERSION


class ScheduleUnreadable(Exception):
    """The schedule file is missing, is not a schedule, or was written with another schema version."""


class SqliteScheduleRepository:
    def __init__(self, path: Path, tz: ZoneInfo) -> None:
        self._tz = tz
        try:
            # Read-only, and shared across threads: nothing here ever writes.
            self._con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
        except sqlite3.Error as error:
            raise ScheduleUnreadable(f"Cannot read the schedule file at {path}: {error}") from error
        try:
            self._load(path, tz)
        except BaseException:
            self._con.close()
            raise

    def close(self) -> None:
        """Close the schedule file. The repository cannot be used afterward."""
        self._con.close()

    def _load(self, path: Path, tz: ZoneInfo) -> None:
        """Check the file and read what is kept in memory. Raises ScheduleUnreadable."""
        try:
            # Reads every page once, so damage surfaces here and not on some later request.
            damage = [row[0] for row in self._con.execute("PRAGMA quick_check(1)")]
            if damage != ["ok"]:
                raise sqlite3.DatabaseError(damage[0] if damage else "integrity check returned nothing")
            meta = dict(self._con.execute("SELECT key, value FROM meta"))
        except sqlite3.Error as error:
            raise ScheduleUnreadable(f"Cannot read the schedule file at {path}: {error}") from error
        if meta.get("schema_version") != str(SCHEMA_VERSION):
            raise ScheduleUnreadable(
                f"The schedule file at {path} has schema version {meta.get('schema_version')}; "
                f"this server reads version {SCHEMA_VERSION}."
            )
        try:
            published = datetime.fromisoformat(meta["published_at"]).astimezone(tz)
            self._stamp = SourceStamp("schedule", published)
            self._stations = self._load_stations()
            self._lines = tuple(Line(*row) for row in self._con.execute("SELECT id, name FROM lines ORDER BY rowid"))
            self._agency_names = tuple(meta.get("agency_names", "").splitlines())
            self._calendar = self._load_calendar()
        except (sqlite3.Error, KeyError, ValueError) as error:
            raise ScheduleUnreadable(f"The schedule file at {path} is damaged: {error}") from error

    def _load_stations(self) -> tuple[Station, ...]:
        line_ids: dict[str, list[str]] = {}
        for station_id, line_id in self._con.execute(
            "SELECT DISTINCT station_id, line_id FROM departures ORDER BY station_id, line_id"
        ):
            line_ids.setdefault(station_id, []).append(line_id)
        return tuple(
            Station(station_id, name, tuple(line_ids.get(station_id, ())))
            for station_id, name in self._con.execute("SELECT id, name FROM stations ORDER BY rowid")
        )

    def _load_calendar(self) -> ServiceCalendar:
        weekly = tuple(
            WeeklyService(service_id, frozenset(int(day) for day in weekdays), date.fromisoformat(start), date.fromisoformat(end))
            for service_id, weekdays, start, end in self._con.execute(
                "SELECT service_id, weekdays, start_date, end_date FROM services ORDER BY rowid"
            )
        )
        exceptions = tuple(
            CalendarException(service_id, date.fromisoformat(day), bool(added))
            for service_id, day, added in self._con.execute(
                "SELECT service_id, date, added FROM service_exceptions ORDER BY rowid"
            )
        )
        return ServiceCalendar(weekly, exceptions)

    def stations(self) -> Sequence[Station]:
        return self._stations

    def lines(self) -> Sequence[Line]:
        return self._lines

    def agency_names(self) -> Sequence[str]:
        return self._agency_names

    def calendar(self) -> ServiceCalendar:
        return self._calendar

    def stamp(self) -> SourceStamp:
        return self._stamp

    def _running(self, day: ServiceDay) -> tuple[list[str], str]:
        """The services running that day, with matching SQL placeholders."""
        services = sorted(self._calendar.services_on(day.date))
        return services, ", ".join("?" * len(services))

    def departures(
        self, station_id: str, day: ServiceDay, to_station_id: str | None = None
    ) -> Sequence[Departure]:
        services, marks = self._running(day)
        sql = (
            "SELECT line_id, train_number, direction, headsign, departure_time, terminates "
            f"FROM departures AS d WHERE station_id = ? AND service_id IN ({marks})"
        )
        parameters = [station_id, *services]
        if to_station_id is not None:
            sql += (
                " AND EXISTS (SELECT 1 FROM departures AS later WHERE later.trip_id = d.trip_id"
                " AND later.station_id = ? AND later.stop_sequence > d.stop_sequence)"
            )
            parameters.append(to_station_id)
        found = [
            Departure(
                line_id=line_id,
                train_number=train_number,
                direction=direction,
                headsign=headsign,
                station_id=station_id,
                service_date=day.date,
                scheduled=TimeReading(day.at(gtfs_time), "scheduled"),
                terminates=bool(terminates),
            )
            for line_id, train_number, direction, headsign, gtfs_time, terminates in self._con.execute(sql, parameters)
        ]
        # Sorted here, not in SQL: schedule times are text and may pass 24:00:00.
        return sorted(found, key=lambda d: (d.scheduled.time, d.line_id, d.train_number))

    def lines_for_train(self, train_number: str, day: ServiceDay) -> Sequence[str]:
        services, marks = self._running(day)
        rows = self._con.execute(
            f"SELECT DISTINCT line_id FROM departures WHERE train_number = ? AND service_id IN ({marks}) "
            "ORDER BY line_id",
            [train_number, *services],
        )
        return [line_id for (line_id,) in rows]
