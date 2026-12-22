import dataclasses
import sqlite3
import zipfile
from contextlib import closing
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from commuter_mcp.schedule import build
from commuter_mcp.schedule.build import (
    BuildSummary,
    ScheduleCounts,
    ScheduleRejected,
    build_schedule,
    check_schedule,
    install_schedule,
    main,
    parse_published,
    skipped_comparison_note,
)
from tests.conftest import write_gtfs_zip
from tests.doubles import PUBLISHED


def _rows(path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as con:
        return con.execute(sql).fetchall()


def test_parse_published():
    assert parse_published("12/10/26 02:20:03 AM America/Chicago\n") == datetime(
        2026, 12, 10, 2, 20, 3, tzinfo=ZoneInfo("America/Chicago")
    )


def test_build_summary(gtfs_zip, tmp_path):
    s = build_schedule(gtfs_zip, PUBLISHED, tmp_path / "s.db")
    assert (s.stations, s.lines, s.departures) == (5, 2, 21)
    assert (s.calendar_start, s.calendar_end) == (date(2027, 1, 4), date(2027, 12, 31))


def test_build_strips_padded_fields_and_marks_last_stop(schedule_db):
    rows = _rows(
        schedule_db,
        "SELECT station_id, train_number, direction, terminates FROM departures "
        "WHERE trip_id='RED_RD100_V1_A' ORDER BY stop_sequence",
    )
    assert rows == [
        ("NORTHFIELD", "100", "inbound", 0),
        ("NORTHGATE", "100", "inbound", 0),
        ("CENTRAL", "100", "inbound", 1),
    ]


def test_meta_records_version_and_published(schedule_db):
    meta = dict(_rows(schedule_db, "SELECT key, value FROM meta"))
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
    return _rows(path, "SELECT COUNT(*) FROM departures")[0][0]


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
    rows = _rows(out, "SELECT DISTINCT headsign, direction FROM departures WHERE trip_id='RED_RD100_V1_A'")
    assert rows == [("Central Terminal, Main Hall", "inbound")]


def test_install_writes_the_first_schedule(gtfs_zip, tmp_path):
    out = tmp_path / "data" / "s.db"
    summary = install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    assert summary == GOOD and _departures(out) == 21
    assert [p.name for p in out.parent.iterdir()] == ["s.db"]


@pytest.fixture
def tiny_zip(tmp_path):
    """A schedule with only the first trip's three stop times."""
    small = write_gtfs_zip(tmp_path / "small.zip")
    with zipfile.ZipFile(small) as archive:
        lines = archive.read("stop_times.txt").decode().splitlines()
    tiny = tmp_path / "tiny.zip"
    with zipfile.ZipFile(small) as source, zipfile.ZipFile(tiny, "w") as target:
        for name in source.namelist():
            body = "\n".join(lines[:4]) + "\n" if name == "stop_times.txt" else source.read(name).decode()
            target.writestr(name, body)
    return tiny


def test_install_keeps_the_old_file_when_departures_drop_sharply(gtfs_zip, tiny_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    with pytest.raises(ScheduleRejected, match="departures"):
        install_schedule(tiny_zip, PUBLISHED, out, date(2027, 3, 10))
    assert _departures(out) == 21
    assert sorted(p.name for p in tmp_path.glob("s.db*")) == ["s.db"]


def test_accept_smaller_installs_a_sharply_smaller_schedule(gtfs_zip, tiny_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    install_schedule(tiny_zip, PUBLISHED, out, date(2027, 3, 10), accept_smaller=True)
    assert _departures(out) == 3


def test_accept_smaller_still_runs_the_other_checks(gtfs_zip, tiny_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    with pytest.raises(ScheduleRejected, match="outside"):
        install_schedule(tiny_zip, PUBLISHED, out, date(2028, 1, 1), accept_smaller=True)
    assert _departures(out) == 21


def test_skipped_comparison_note_gives_old_and_new_counts():
    note = skipped_comparison_note(dataclasses.replace(GOOD, departures=3), GOOD)
    assert note == (f"Comparison with the previous build skipped (--accept-smaller): "
                    f"{GOOD.stations} stations (was {GOOD.stations}), 3 departures (was {GOOD.departures}).")
    assert skipped_comparison_note(GOOD, None) == (
        "Comparison with the previous build skipped (--accept-smaller): there was no previous build.")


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


@pytest.mark.parametrize(
    "file, old, new, message",
    [
        ("trips.txt", "trip_headsign, direction_id", "trip_headsign, heading", "trips.txt has no direction_id column"),
        ("stops.txt", "stop_id, stop_name", "id, stop_name", "stops.txt has no stop_id column"),
        ("stop_times.txt", "RED_RD101_V1_A, 18:00:00, 18:00:00, NORTHGATE, 2", "RED_RD101_V1_A, 18:00:00", "stop_times.txt line 6"),
        ("stop_times.txt", "RED_RD101_V1_A, 18:00:00, 18:00:00, NORTHGATE, 2", "RED_RD101_V1_A, 18:00:00, 18:00:00, NORTHGATE, two", "stop_times.txt line 6"),
        ("calendar.txt", "20270104, 20271231\nWE", "20270104, someday\nWE", "calendar.txt line 2"),
        ("calendar_dates.txt", "WK, 20270705, 2", "WK, July 5, 2", "calendar_dates.txt line 2"),
    ],
)
def test_bad_input_is_rejected_with_the_file_named(tmp_path, file, old, new, message):
    zip_path = write_gtfs_zip(tmp_path / "z.zip", {file: (old, new)})
    with pytest.raises(ScheduleRejected, match=message):
        build_schedule(zip_path, PUBLISHED, tmp_path / "s.db")


def test_published_time_must_have_a_time_zone(gtfs_zip, tmp_path):
    with pytest.raises(ValueError, match="time zone"):
        build_schedule(gtfs_zip, datetime(2027, 3, 9, 2, 20, 3), tmp_path / "s.db")
    assert not (tmp_path / "s.db").exists()


def test_stop_time_for_an_unknown_trip_is_counted(tmp_path):
    zip_path = write_gtfs_zip(
        tmp_path / "z.zip",
        {"stop_times.txt": ("RED_RD101_V1_A, 18:00:00, 18:00:00, NORTHGATE, 2", "GHOST, 18:00:00, 18:00:00, NORTHGATE, 2")},
    )
    s = build_schedule(zip_path, PUBLISHED, tmp_path / "s.db")
    assert (s.departures, s.skipped_stop_times) == (20, 1)


def test_stop_time_at_an_unknown_stop_is_counted_and_does_not_end_the_trip(tmp_path):
    zip_path = write_gtfs_zip(
        tmp_path / "z.zip",
        {"stop_times.txt": ("RED_RD101_V1_A, 18:10:00, 18:10:00, NORTHFIELD, 3", "RED_RD101_V1_A, 18:10:00, 18:10:00, NOWHERE, 3")},
    )
    out = tmp_path / "s.db"
    s = build_schedule(zip_path, PUBLISHED, out)
    assert (s.departures, s.skipped_stop_times) == (20, 1)
    rows = _rows(
        out, "SELECT station_id, terminates FROM departures WHERE trip_id='RED_RD101_V1_A' ORDER BY stop_sequence"
    )
    assert rows == [("CENTRAL", 0), ("NORTHGATE", 1)]


def test_clean_build_skips_nothing(gtfs_zip, tmp_path):
    assert build_schedule(gtfs_zip, PUBLISHED, tmp_path / "s.db").skipped_stop_times == 0


def test_check_rejects_when_many_stop_times_were_skipped():
    with pytest.raises(ScheduleRejected, match="skipped"):
        check_schedule(dataclasses.replace(GOOD, skipped_stop_times=5), date(2027, 3, 10))
    check_schedule(dataclasses.replace(GOOD, departures=2000, skipped_stop_times=5), date(2027, 3, 10))


ENV_NAMES = ("SCHEDULE_ZIP_URL", "SCHEDULE_PUBLISHED_URL", "FEED_API_KEY", "FEED_TRIP_UPDATES_URL",
             "FEED_VEHICLE_POSITIONS_URL", "FEED_ALERTS_URL", "DISCLAIMER")


def test_main_without_schedule_urls_says_so_and_returns_2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no .env here
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert main(["--out", str(tmp_path / "s.db")]) == 2
    assert "SCHEDULE_ZIP_URL" in capsys.readouterr().err


def test_meta_records_the_agency_names(schedule_db):
    meta = dict(_rows(schedule_db, "SELECT key, value FROM meta"))
    assert meta["agency_names"] == "Riverbend Rail"


def test_a_schedule_without_an_agency_file_records_no_agency_names(tmp_path):
    source = write_gtfs_zip(tmp_path / "full.zip")
    bare = tmp_path / "bare.zip"
    with zipfile.ZipFile(source) as full, zipfile.ZipFile(bare, "w") as target:
        for name in full.namelist():
            if name != "agency.txt":
                target.writestr(name, full.read(name))
    build_schedule(bare, PUBLISHED, tmp_path / "bare.db")
    assert "agency_names" not in dict(_rows(tmp_path / "bare.db", "SELECT key, value FROM meta"))


def test_install_compares_with_the_given_counts_instead_of_the_file(gtfs_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10))
    with pytest.raises(ScheduleRejected, match="down from 1000"):
        install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10), previous=ScheduleCounts(stations=1000, departures=1000))
    assert _departures(out) == 21


def test_install_with_counts_needs_no_existing_file(gtfs_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(gtfs_zip, PUBLISHED, out, date(2027, 3, 10), previous=ScheduleCounts(stations=1, departures=1))
    assert _departures(out) == 21


def test_accept_smaller_ignores_the_given_counts(tiny_zip, tmp_path):
    out = tmp_path / "s.db"
    install_schedule(
        tiny_zip, PUBLISHED, out, date(2027, 3, 10), accept_smaller=True, previous=ScheduleCounts(1000, 1000)
    )
    assert _departures(out) == 3


def test_skipped_note_shows_the_given_counts():
    note = skipped_comparison_note(GOOD, ScheduleCounts(stations=7, departures=9))
    assert "(was 7)" in note and "(was 9)" in note


def _clear_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no .env here
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "extra",
    [
        ["--previous-stations", "5"],
        ["--previous-departures", "5"],
        ["--previous-stations", "0", "--previous-departures", "5"],
        ["--previous-stations", "-1", "--previous-departures", "5"],
        ["--previous-stations", "abc", "--previous-departures", "5"],
    ],
)
def test_main_rejects_partial_or_non_positive_counts(extra, tmp_path, monkeypatch, capsys):
    _clear_env(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(["--out", str(tmp_path / "s.db"), *extra])
    assert stopped.value.code == 2
    assert "--previous-" in capsys.readouterr().err


ZIP_URL = "https://example.com/schedule.zip"
PUBLISHED_URL = "https://example.com/published.txt"


@pytest.fixture
def offline_main(gtfs_zip, tmp_path, monkeypatch):
    """main() with its two downloads answered locally, and install_schedule recorded."""
    _clear_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SCHEDULE_ZIP_URL", ZIP_URL)
    monkeypatch.setenv("SCHEDULE_PUBLISHED_URL", PUBLISHED_URL)
    zip_bytes = gtfs_zip.read_bytes()

    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url) == PUBLISHED_URL:
            return httpx.Response(200, text="03/09/27 02:20:03 AM America/Chicago\n")
        if str(request.url) == ZIP_URL:
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    real_client = httpx.Client
    monkeypatch.setattr(build.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(answer), **kwargs))
    calls = []

    def record(*args, **kwargs):
        calls.append(kwargs)
        return GOOD

    monkeypatch.setattr(build, "install_schedule", record)
    return calls


def test_main_passes_the_counts_to_install(offline_main, tmp_path):
    out = tmp_path / "s.db"
    assert main(["--out", str(out), "--previous-stations", "120", "--previous-departures", "3400"]) == 0
    assert [call.get("previous") for call in offline_main] == [ScheduleCounts(120, 3400)]


def test_main_without_counts_passes_none(offline_main, tmp_path):
    assert main(["--out", str(tmp_path / "s.db")]) == 0
    assert [call.get("previous") for call in offline_main] == [None]


def test_main_note_uses_the_given_counts_with_accept_smaller(offline_main, tmp_path, capsys):
    out = tmp_path / "s.db"
    args = ["--out", str(out), "--accept-smaller", "--previous-stations", "120", "--previous-departures", "3400"]
    assert main(args) == 0
    printed = capsys.readouterr().out
    assert "(was 120)" in printed and "(was 3400)" in printed
