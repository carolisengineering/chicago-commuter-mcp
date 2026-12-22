"""Build the SQLite schedule file from a GTFS zip, check it, and offer both as a command.

    python -m commuter_mcp.schedule.build --out data/schedule.db
"""

import argparse
import csv
import io
import os
import sqlite3
import sys
import tempfile
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from commuter_mcp.domain.service_day import GTFS_TIME
from commuter_mcp.adapters.upstream_ids import direction_from_id, train_number_from_trip_id
from commuter_mcp.schedule.schema import DDL, SCHEMA_VERSION
from pydantic import ValidationError

from commuter_mcp.settings import BuildSettings

MIN_SHARE_OF_PREVIOUS = 0.8
MAX_SKIPPED_SHARE = 0.01
_WEEKDAY_COLUMNS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_EXCEPTION_ADDED = "1"


@dataclass(frozen=True, slots=True)
class BuildSummary:
    stations: int
    lines: int
    departures: int
    calendar_start: date
    calendar_end: date
    skipped_stop_times: int = 0  # stop times naming a trip or stop the zip does not define


@dataclass(frozen=True, slots=True)
class ScheduleCounts:
    """The previous build's counts, as the sharp-drop check needs them, when the file itself is not at hand."""

    stations: int
    departures: int


class ScheduleRejected(Exception):
    """The schedule failed a sanity check and must not replace the one in use."""


def parse_published(text: str) -> datetime:
    """Parse the published marker, such as `12/10/26 02:20:03 AM America/Chicago`."""
    stamp, _, zone = text.strip().rpartition(" ")
    return datetime.strptime(stamp, "%m/%d/%y %I:%M:%S %p").replace(tzinfo=ZoneInfo(zone))


def _rows(
    archive: zipfile.ZipFile, name: str, columns: Sequence[str], *, required: bool = True
) -> Iterator[tuple[int, dict[str, str]]]:
    """Rows of one GTFS file as (line number, dictionary), with every header and field stripped.

    Rejects the schedule when the file, one of `columns`, or part of a row is missing.
    """
    if name not in archive.namelist():
        if required:
            raise ScheduleRejected(f"The schedule zip has no {name}.")
        return
    with archive.open(name) as raw:
        # skipinitialspace: the upstream files pad after each comma, which would otherwise hide a quoted field.
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""), skipinitialspace=True)
        header = [column.strip() for column in next(reader, [])]
        for column in columns:
            if column not in header:
                raise ScheduleRejected(f"{name} has no {column} column.")
        for fields in reader:
            if not any(field.strip() for field in fields):
                continue
            if len(fields) < len(header):
                raise ScheduleRejected(
                    f"{name} line {reader.line_num} has {len(fields)} fields; the header has {len(header)}."
                )
            yield reader.line_num, dict(zip(header, (field.strip() for field in fields)))


def _converted[T](
    archive: zipfile.ZipFile,
    name: str,
    columns: Sequence[str],
    convert: Callable[[dict[str, str]], T],
    *,
    required: bool = True,
) -> Iterator[T]:
    """Each row of a GTFS file passed through `convert`. A value it cannot read rejects the schedule."""
    for line, row in _rows(archive, name, columns, required=required):
        try:
            yield convert(row)
        except ValueError as error:
            raise ScheduleRejected(f"{name} line {line}: {error}") from error


def _iso_date(gtfs_date: str) -> str:
    return datetime.strptime(gtfs_date, "%Y%m%d").date().isoformat()


def _stop_time(row: dict[str, str]) -> tuple[str, int, str, str]:
    time = row["departure_time"] or row.get("arrival_time", "")
    if time and not GTFS_TIME.fullmatch(time):
        raise ValueError(f"{time!r} is not a schedule time")
    return row["trip_id"], int(row["stop_sequence"]), row["stop_id"], time


def _load(archive: zipfile.ZipFile, con: sqlite3.Connection) -> int:
    """Fill every table from the zip. Returns how many stop times were skipped."""
    stations = list(
        _converted(archive, "stops.txt", ("stop_id", "stop_name"), lambda row: (row["stop_id"], row["stop_name"]))
    )
    con.executemany("INSERT INTO stations VALUES (?, ?)", stations)
    con.executemany(
        "INSERT INTO lines VALUES (?, ?)",
        _converted(
            archive,
            "routes.txt",
            ("route_id",),
            lambda row: (row["route_id"], row.get("route_long_name") or row.get("route_short_name") or row["route_id"]),
        ),
    )
    con.executemany(
        "INSERT INTO services VALUES (?, ?, ?, ?)",
        _converted(
            archive,
            "calendar.txt",
            ("service_id", *_WEEKDAY_COLUMNS, "start_date", "end_date"),
            lambda row: (
                row["service_id"],
                "".join(str(index) for index, column in enumerate(_WEEKDAY_COLUMNS) if row[column] == "1"),
                _iso_date(row["start_date"]),
                _iso_date(row["end_date"]),
            ),
        ),
    )
    con.executemany(
        "INSERT INTO service_exceptions VALUES (?, ?, ?)",
        _converted(
            archive,
            "calendar_dates.txt",
            ("service_id", "date", "exception_type"),
            lambda row: (row["service_id"], _iso_date(row["date"]), int(row["exception_type"] == _EXCEPTION_ADDED)),
            required=False,
        ),
    )

    trip_columns = ("trip_id", "route_id", "service_id", "direction_id")
    trips = {row["trip_id"]: row for _, row in _rows(archive, "trips.txt", trip_columns)}
    station_ids = {station_id for station_id, _ in stations}
    stops: dict[str, list[tuple[int, str, str]]] = {}
    skipped = 0
    stop_time_columns = ("trip_id", "departure_time", "stop_id", "stop_sequence")
    for trip_id, sequence, stop_id, time in _converted(archive, "stop_times.txt", stop_time_columns, _stop_time):
        if trip_id not in trips or stop_id not in station_ids:
            skipped += 1  # refers to a trip or stop the zip does not define
        elif time:  # a stop with no time is legal in GTFS; it cannot be offered as a departure
            stops.setdefault(trip_id, []).append((sequence, stop_id, time))
    for trip_id, trip_stops in stops.items():
        trip = trips[trip_id]
        trip_stops.sort()
        last_sequence = trip_stops[-1][0]
        con.executemany(
            "INSERT INTO departures VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    trip_id,
                    trip["service_id"],
                    trip["route_id"],
                    train_number_from_trip_id(trip_id),
                    direction_from_id(trip["direction_id"]),
                    trip.get("trip_headsign", ""),
                    stop_id,
                    sequence,
                    time,
                    int(sequence == last_sequence),
                )
                for sequence, stop_id, time in trip_stops
            ),
        )
    return skipped


def _summarize(con: sqlite3.Connection, skipped_stop_times: int = 0) -> BuildSummary:
    def count(table: str) -> int:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    start, end = con.execute(
        "SELECT MIN(d), MAX(d) FROM ("
        " SELECT start_date AS d FROM services UNION ALL SELECT end_date FROM services"
        " UNION ALL SELECT date FROM service_exceptions WHERE added = 1)"
    ).fetchone()
    if start is None:
        raise ScheduleRejected("The schedule has no service calendar.")
    return BuildSummary(
        stations=count("stations"),
        lines=count("lines"),
        departures=count("departures"),
        calendar_start=date.fromisoformat(start),
        calendar_end=date.fromisoformat(end),
        skipped_stop_times=skipped_stop_times,
    )


def build_schedule(zip_path: Path, published_at: datetime, out_path: Path) -> BuildSummary:
    """Write the schedule file at `out_path`. A failed build leaves any existing file untouched."""
    if published_at.tzinfo is None or published_at.utcoffset() is None:
        raise ValueError("published_at must have a time zone")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    working = out_path.with_name(out_path.name + ".tmp")
    working.unlink(missing_ok=True)
    try:
        con = sqlite3.connect(working)
        try:
            con.executescript(DDL)
            con.executemany(
                "INSERT INTO meta VALUES (?, ?)",
                (("schema_version", str(SCHEMA_VERSION)), ("published_at", published_at.isoformat())),
            )
            with zipfile.ZipFile(zip_path) as archive:
                skipped = _load(archive, con)
                agency_names = [
                    row["agency_name"]
                    for _, row in _rows(archive, "agency.txt", ("agency_name",), required=False)
                    if row["agency_name"]
                ]
            if agency_names:
                con.execute("INSERT INTO meta VALUES ('agency_names', ?)", ("\n".join(agency_names),))
            summary = _summarize(con, skipped)
            con.commit()
        finally:
            con.close()
        os.replace(working, out_path)
    finally:
        working.unlink(missing_ok=True)
    return summary


def check_schedule(summary: BuildSummary, today: date, previous: BuildSummary | ScheduleCounts | None = None) -> None:
    """Raise ScheduleRejected when a build looks wrong enough that it must not be used."""
    if summary.stations == 0:
        raise ScheduleRejected("The schedule has no stations.")
    if summary.departures == 0:
        raise ScheduleRejected("The schedule has no departures.")
    if not summary.calendar_start <= today <= summary.calendar_end:
        raise ScheduleRejected(
            f"Today ({today}) is outside the schedule's calendar "
            f"({summary.calendar_start} to {summary.calendar_end})."
        )
    if summary.skipped_stop_times > summary.departures * MAX_SKIPPED_SHARE:
        raise ScheduleRejected(
            f"{summary.skipped_stop_times} stop times were skipped because they name a trip or stop "
            f"the schedule does not define; {summary.departures} were kept."
        )
    if previous is not None:
        for what in ("stations", "departures"):
            now, before = getattr(summary, what), getattr(previous, what)
            if now < before * MIN_SHARE_OF_PREVIOUS:
                raise ScheduleRejected(f"The schedule has {now} {what}, down from {before}.")


def _existing_summary(path: Path) -> BuildSummary | None:
    """The summary of the schedule file already at `path`, or None when there is none to compare with."""
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return _summarize(con)
        finally:
            con.close()
    except (sqlite3.Error, ScheduleRejected, ValueError):
        return None


def skipped_comparison_note(summary: BuildSummary, previous: BuildSummary | ScheduleCounts | None) -> str:
    """One line saying the comparison with the previous build was skipped, with the counts it would have used."""
    start = "Comparison with the previous build skipped (--accept-smaller): "
    if previous is None:
        return start + "there was no previous build."
    return (
        f"{start}{summary.stations} stations (was {previous.stations}), "
        f"{summary.departures} departures (was {previous.departures})."
    )


def install_schedule(
    zip_path: Path,
    published_at: datetime,
    out_path: Path,
    today: date,
    accept_smaller: bool = False,
    previous: ScheduleCounts | None = None,
) -> BuildSummary:
    """Build a candidate beside `out_path`, check it against today and the previous build, then swap it in.

    The previous build is `previous` when given, otherwise the file in use. With `accept_smaller`, only the
    comparison with the previous build is skipped; every other check still runs.

    Raises ScheduleRejected, leaving the file in use untouched, when the candidate fails a check.
    """
    # Beside the target, so the final rename stays on one file system.
    candidate = out_path.with_name(out_path.name + ".candidate")
    try:
        summary = build_schedule(zip_path, published_at, candidate)
        if accept_smaller:
            compare_with = None
        else:
            compare_with = previous if previous is not None else _existing_summary(out_path)
        check_schedule(summary, today, compare_with)
        os.replace(candidate, out_path)
    finally:
        candidate.unlink(missing_ok=True)
    return summary


def _positive_int(text: str) -> int:
    if not (text.isascii() and text.isdigit()) or int(text) == 0:
        raise argparse.ArgumentTypeError(f"must be a whole number greater than 0, not {text!r}")
    return int(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the GTFS schedule and build the SQLite schedule file.")
    parser.add_argument("--out", type=Path, required=True, help="where to write the schedule file")
    parser.add_argument(
        "--accept-smaller", action="store_true", help="skip only the comparison with the previous build"
    )
    parser.add_argument(
        "--previous-stations", type=_positive_int, help="the previous build's station count, instead of reading --out"
    )
    parser.add_argument(
        "--previous-departures", type=_positive_int, help="the previous build's departure count, instead of reading --out"
    )
    args = parser.parse_args(argv)
    if (args.previous_stations is None) != (args.previous_departures is None):
        parser.error("--previous-stations and --previous-departures go together")
    given = (
        None
        if args.previous_stations is None
        else ScheduleCounts(stations=args.previous_stations, departures=args.previous_departures)
    )

    try:
        settings = BuildSettings()
    except ValidationError:
        print("Set SCHEDULE_ZIP_URL and SCHEDULE_PUBLISHED_URL first (and a valid AGENCY_TIMEZONE).", file=sys.stderr)
        return 2

    previous = given if given is not None else (_existing_summary(args.out) if args.accept_smaller else None)
    try:
        with tempfile.TemporaryDirectory() as folder, httpx.Client(timeout=60, follow_redirects=True) as client:
            published_at = parse_published(client.get(settings.schedule_published_url).raise_for_status().text)
            zip_path = Path(folder) / "schedule.zip"
            zip_path.write_bytes(client.get(settings.schedule_zip_url).raise_for_status().content)
            today = datetime.now(settings.tz).date()
            summary = install_schedule(zip_path, published_at, args.out, today, args.accept_smaller, previous=given)
    except ScheduleRejected as rejected:
        print(f"Schedule rejected: {rejected}", file=sys.stderr)
        return 1

    print(
        f"Wrote {args.out}: {summary.stations} stations, {summary.lines} lines, "
        f"{summary.departures} departures, calendar {summary.calendar_start} to {summary.calendar_end}, "
        f"published {published_at.isoformat()}, {summary.skipped_stop_times} stop times skipped."
    )
    if args.accept_smaller:
        print(skipped_comparison_note(summary, previous))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

