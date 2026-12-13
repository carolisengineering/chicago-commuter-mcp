import dataclasses
import sqlite3
import zipfile
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from commuter_mcp.schedule.build import (
    BuildSummary,
    ScheduleRejected,
    build_schedule,
    check_schedule,
    install_schedule,
    parse_published,
)
from tests.conftest import write_gtfs_zip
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


def _departures(path):
    return sqlite3.connect(path).execute("SELECT COUNT(*) FROM departures").fetchone()[0]


def test_untimed_stop_is_left_out(tmp_path):
    zip_path = write_gtfs_zip(
        tmp_path / "z.zip",
        {"stop_times.txt": ("RED_RD101_V1_A, 18:00:00, 18:00:00, NORTHGATE, 2", "RED_RD101_V1_A, , , NORTHGATE, 2")},
    )
    assert build_schedule(zip_path, PUBLISHED, tmp_path / "s.db").departures == 20


def test_malformed_time_rejects_the_build(tmp_path):
    zip_path = write_gtfs_zip(
        tmp_path / "z.zip",
        {"stop_times.txt": ("RED_RD101_V1_A, 18:00:00, 18:00:00, NORTHGATE, 2", "RED_RD101_V1_A, 18:00, 18:00, NORTHGATE, 2")},
    )
    with pytest.raises(ScheduleRejected, match="stop_times.txt"):
        build_schedule(zip_path, PUBLISHED, tmp_path / "s.db")


def test_quoted_field_with_comma_after_padding(tmp_path):
    zip_path = write_gtfs_zip(
        tmp_path / "z.zip",
        {"trips.txt": ("RED_RD100_V1_A, Central Terminal, 1", 'RED_RD100_V1_A, "Central Terminal, Main Hall", 1')},
    )
    out = tmp_path / "s.db"
    build_schedule(zip_path, PUBLISHED, out)
    rows = sqlite3.connect(out).execute(
        "SELECT DISTINCT headsign, direction FROM departures WHERE trip_id='RED_RD100_V1_A'"
    ).fetchall()
    assert rows == [("Central Terminal, Main Hall", "inbound")]


def test_install_writes_the_first_schedule(gtfs_zip, tmp_path):
    out = tmp_path / "data" / "s.db"
    summary = install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    assert summary == GOOD and _departures(out) == 21
    assert [p.name for p in out.parent.iterdir()] == ["s.db"]


def test_install_keeps_the_old_file_when_departures_drop_sharply(gtfs_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    small = write_gtfs_zip(tmp_path / "small.zip")  # then keep only the first trip's three stop times
    with zipfile.ZipFile(small) as archive:
        lines = archive.read("stop_times.txt").decode().splitlines()
    tiny = tmp_path / "tiny.zip"
    with zipfile.ZipFile(small) as source, zipfile.ZipFile(tiny, "w") as target:
        for name in source.namelist():
            body = "\n".join(lines[:4]) + "\n" if name == "stop_times.txt" else source.read(name).decode()
            target.writestr(name, body)
    with pytest.raises(ScheduleRejected, match="departures"):
        install_schedule(tiny, PUBLISHED, out, date(2027, 3, 10))
    assert _departures(out) == 21
    assert sorted(p.name for p in tmp_path.glob("s.db*")) == ["s.db"]


def test_install_keeps_the_old_file_when_today_is_outside_the_calendar(gtfs_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    before = out.read_bytes()
    with pytest.raises(ScheduleRejected):
        install_schedule(gtfs_zip, PUBLISHED, out, date(2028, 1, 1))
    assert out.read_bytes() == before


def test_install_replaces_an_unreadable_old_file(gtfs_zip, tmp_path):
    out = tmp_path / "s.db"
    out.write_text("not a schedule")
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    assert _departures(out) == 21
