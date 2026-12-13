"""Build the SQLite schedule file from a GTFS zip, check it, and offer both as a command.

    python -m commuter_mcp.schedule.build --out data/schedule.db
"""

import argparse
import csv
import io
import os
import re
import sqlite3
import sys
import tempfile
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from commuter_mcp.adapters.upstream_ids import direction_from_id, train_number_from_trip_id
from commuter_mcp.schedule.schema import DDL, SCHEMA_VERSION
from commuter_mcp.settings import Settings

MIN_SHARE_OF_PREVIOUS = 0.8
_WEEKDAY_COLUMNS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_EXCEPTION_ADDED = "1"
_GTFS_TIME = re.compile(r"\d{1,3}:[0-5]\d:[0-5]\d")


@dataclass(frozen=True, slots=True)
class BuildSummary:
    stations: int
    lines: int
    departures: int
    calendar_start: date
    calendar_end: date


class ScheduleRejected(Exception):
    """The schedule failed a sanity check and must not replace the one in use."""


def parse_published(text: str) -> datetime:
    """Parse the published marker, such as `12/10/26 02:20:03 AM America/Chicago`."""
    stamp, _, zone = text.strip().rpartition(" ")
    return datetime.strptime(stamp, "%m/%d/%y %I:%M:%S %p").replace(tzinfo=ZoneInfo(zone))


def _rows(archive: zipfile.ZipFile, name: str, *, required: bool = True) -> Iterator[dict[str, str]]:
    """Rows of one GTFS file as dictionaries, with every header and field stripped."""
    if name not in archive.namelist():
        if required:
            raise ScheduleRejected(f"The schedule zip has no {name}.")
        return
    with archive.open(name) as raw:
        # skipinitialspace: the upstream files pad after each comma, which would otherwise hide a quoted field.
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""), skipinitialspace=True)
        header = [column.strip() for column in next(reader, [])]
        for fields in reader:
            if any(field.strip() for field in fields):
                yield dict(zip(header, (field.strip() for field in fields)))


def _iso_date(gtfs_date: str) -> str:
    return datetime.strptime(gtfs_date, "%Y%m%d").date().isoformat()


def _load(archive: zipfile.ZipFile, con: sqlite3.Connection) -> None:
    con.executemany(
        "INSERT INTO stations VALUES (?, ?)",
        ((row["stop_id"], row["stop_name"]) for row in _rows(archive, "stops.txt")),
    )
    con.executemany(
        "INSERT INTO lines VALUES (?, ?)",
        (
            (row["route_id"], row.get("route_long_name") or row.get("route_short_name") or row["route_id"])
            for row in _rows(archive, "routes.txt")
        ),
    )
    con.executemany(
        "INSERT INTO services VALUES (?, ?, ?, ?)",
        (
            (
                row["service_id"],
                "".join(str(index) for index, column in enumerate(_WEEKDAY_COLUMNS) if row[column] == "1"),
                _iso_date(row["start_date"]),
                _iso_date(row["end_date"]),
            )
            for row in _rows(archive, "calendar.txt")
        ),
    )
    con.executemany(
        "INSERT INTO service_exceptions VALUES (?, ?, ?)",
        (
            (row["service_id"], _iso_date(row["date"]), int(row["exception_type"] == _EXCEPTION_ADDED))
            for row in _rows(archive, "calendar_dates.txt", required=False)
        ),
    )

    trips = {row["trip_id"]: row for row in _rows(archive, "trips.txt")}
    stops: dict[str, list[tuple[int, str, str]]] = {}
    for row in _rows(archive, "stop_times.txt"):
        if row["trip_id"] not in trips:
            continue
        time = row.get("departure_time") or row.get("arrival_time") or ""
        if time and not _GTFS_TIME.fullmatch(time):
            raise ScheduleRejected(
                f"stop_times.txt has the time {time!r} for trip {row['trip_id']} at {row['stop_id']}."
            )
        stops.setdefault(row["trip_id"], []).append((int(row["stop_sequence"]), row["stop_id"], time))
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
                    direction_from_id(trip.get("direction_id", "")),
                    trip.get("trip_headsign", ""),
                    stop_id,
                    sequence,
                    time,
                    int(sequence == last_sequence),
                )
                for sequence, stop_id, time in trip_stops
                if time  # a stop with no time is legal in GTFS; it cannot be offered as a departure
            ),
        )


def _summarize(con: sqlite3.Connection) -> BuildSummary:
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
    )


def build_schedule(zip_path: Path, published_at: datetime, out_path: Path) -> BuildSummary:
    """Write the schedule file at `out_path`. A failed build leaves any existing file untouched."""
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
                _load(archive, con)
            summary = _summarize(con)
            con.commit()
        finally:
            con.close()
        os.replace(working, out_path)
    finally:
        working.unlink(missing_ok=True)
    return summary


def check_schedule(summary: BuildSummary, today: date, previous: BuildSummary | None = None) -> None:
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


def install_schedule(zip_path: Path, published_at: datetime, out_path: Path, today: date) -> BuildSummary:
    """Build a candidate beside `out_path`, check it against today and the file in use, then swap it in.

    Raises ScheduleRejected, leaving the file in use untouched, when the candidate fails a check.
    """
    # Beside the target, so the final rename stays on one file system.
    candidate = out_path.with_name(out_path.name + ".candidate")
    try:
        summary = build_schedule(zip_path, published_at, candidate)
        check_schedule(summary, today, _existing_summary(out_path))
        os.replace(candidate, out_path)
    finally:
        candidate.unlink(missing_ok=True)
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the GTFS schedule and build the SQLite schedule file.")
    parser.add_argument("--out", type=Path, required=True, help="where to write the schedule file")
    args = parser.parse_args(argv)

    settings = Settings()
    if not settings.schedule_zip_url or not settings.schedule_published_url:
        print("Set SCHEDULE_ZIP_URL and SCHEDULE_PUBLISHED_URL first.", file=sys.stderr)
        return 2

    try:
        with tempfile.TemporaryDirectory() as folder, httpx.Client(timeout=60, follow_redirects=True) as client:
            published_at = parse_published(client.get(settings.schedule_published_url).raise_for_status().text)
            zip_path = Path(folder) / "schedule.zip"
            zip_path.write_bytes(client.get(settings.schedule_zip_url).raise_for_status().content)
            summary = install_schedule(zip_path, published_at, args.out, datetime.now(settings.tz).date())
    except ScheduleRejected as rejected:
        print(f"Schedule rejected: {rejected}", file=sys.stderr)
        return 1

    print(
        f"Wrote {args.out}: {summary.stations} stations, {summary.lines} lines, "
        f"{summary.departures} departures, calendar {summary.calendar_start} to {summary.calendar_end}, "
        f"published {published_at.isoformat()}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

