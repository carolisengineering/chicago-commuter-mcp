import dataclasses
import sqlite3
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from commuter_mcp.schedule.build import (
    BuildSummary,
    ScheduleRejected,
    build_schedule,
    check_schedule,
    parse_published,
)
from tests.doubles import PUBLISHED


def test_parse_published():
    assert parse_published("12/10/26 02:20:03 AM America/Chicago\n") == datetime(
        2026, 12, 10, 2, 20, 3, tzinfo=ZoneInfo("America/Chicago")
    )


def test_build_summary(gtfs_zip, tmp_path):
    s = build_schedule(gtfs_zip, PUBLISHED, tmp_path / "s.db")
    assert (s.stations, s.lines, s.departures) == (5, 2, 21)
    assert (s.calendar_start, s.calendar_end) == (date(2027, 1, 4), date(2027, 12, 31))


def test_build_strips_padded_fields_and_marks_last_stop(schedule_db):
    rows = (
        sqlite3.connect(schedule_db)
        .execute(
            "SELECT station_id, train_number, direction, terminates FROM departures "
            "WHERE trip_id='RED_RD100_V1_A' ORDER BY stop_sequence"
        )
        .fetchall()
    )
    assert rows == [
        ("NORTHFIELD", "100", "inbound", 0),
        ("NORTHGATE", "100", "inbound", 0),
        ("CENTRAL", "100", "inbound", 1),
    ]


def test_meta_records_version_and_published(schedule_db):
    meta = dict(sqlite3.connect(schedule_db).execute("SELECT key, value FROM meta"))
    assert meta["schema_version"] == "1"
    assert meta["published_at"].startswith("2027-03-09T02:20:03")


def test_build_leaves_no_temporary_file_behind(gtfs_zip, tmp_path):
    out = tmp_path / "out" / "s.db"
    build_schedule(gtfs_zip, PUBLISHED, out)
    assert [p.name for p in out.parent.iterdir()] == ["s.db"]


GOOD = BuildSummary(5, 2, 21, date(2027, 1, 4), date(2027, 12, 31))


@pytest.mark.parametrize(
    "summary, today, previous",
    [
        (dataclasses.replace(GOOD, stations=0), date(2027, 3, 10), None),
        (dataclasses.replace(GOOD, departures=0), date(2027, 3, 10), None),
        (GOOD, date(2028, 1, 1), None),
        (dataclasses.replace(GOOD, departures=16), date(2027, 3, 10), GOOD),
    ],
)
def test_check_schedule_rejects(summary, today, previous):
    with pytest.raises(ScheduleRejected):
        check_schedule(summary, today, previous)


def test_check_schedule_accepts_good_build():
    check_schedule(GOOD, date(2027, 3, 10), GOOD)
