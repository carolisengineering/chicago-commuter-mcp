import sqlite3
from contextlib import closing
from datetime import date, datetime

import pytest

from commuter_mcp.adapters import sqlite_schedule
from commuter_mcp.adapters.sqlite_schedule import ScheduleUnreadable, SqliteScheduleRepository
from commuter_mcp.domain.model import SourceStamp, Station, TimeReading
from commuter_mcp.domain.service_day import ServiceDay
from tests.doubles import NOW, TZ, sample_schedule


@pytest.fixture
def repo(schedule_db):
    repo = SqliteScheduleRepository(schedule_db, TZ)
    yield repo
    repo.close()


def test_matches_in_memory_schedule_for_every_station_and_day(repo):
    expected = sample_schedule()
    for station in ("CENTRAL", "NORTHGATE", "NORTHFIELD", "LAKESIDE", "HARBOR"):
        for day in (date(2027, 3, 10), date(2027, 3, 13), date(2027, 7, 5)):
            sd = ServiceDay(day, TZ)
            assert list(repo.departures(station, sd)) == list(expected.departures(station, sd))


def test_same_time_departures_are_ordered_by_line_then_train_number(schedule_db):
    # The port fixes the order as (scheduled time, line ID, train number). The shared fixture has no ties, so add some.
    con = sqlite3.connect(schedule_db)
    for line, number in (("RED", "7"), ("BLUE", "9"), ("BLUE", "8")):
        con.execute(
            "INSERT INTO departures VALUES (?, 'WK', ?, ?, 'outbound', 'Somewhere', 'CENTRAL', 1, '09:00:00', 0)",
            (f"{line}_X{number}_V1_A", line, number),
        )
    con.commit()
    con.close()
    with closing(SqliteScheduleRepository(schedule_db, TZ)) as repo:
        got = repo.departures("CENTRAL", ServiceDay(NOW.date(), TZ))
    assert [(d.line_id, d.train_number) for d in got][:3] == [("BLUE", "8"), ("BLUE", "9"), ("RED", "7")]


def test_to_station_filter(repo):
    got = repo.departures("CENTRAL", ServiceDay(NOW.date(), TZ), "NORTHFIELD")
    assert [d.train_number for d in got] == ["101", "103", "199"]


def test_late_night_time_lands_on_next_calendar_day(repo):
    last = repo.departures("NORTHFIELD", ServiceDay(NOW.date(), TZ))[-1]
    assert last.scheduled == TimeReading(datetime(2027, 3, 11, 1, 10, tzinfo=TZ), "scheduled")
    assert last.service_date == date(2027, 3, 10)


def test_stations_lines_calendar_stamp(repo):
    central = next(s for s in repo.stations() if s.id == "CENTRAL")
    assert central == Station("CENTRAL", "Central Terminal", ("BLUE", "RED"))
    assert {l.id for l in repo.lines()} == {"RED", "BLUE"}
    assert repo.calendar().services_on(date(2027, 7, 5)) == {"WE"}
    assert repo.stamp() == SourceStamp("schedule", datetime(2027, 3, 9, 2, 20, 3, tzinfo=TZ))
    assert sorted(repo.lines_for_train("100", ServiceDay(NOW.date(), TZ))) == ["BLUE", "RED"]


def test_calendar_matches_in_memory_schedule(repo):
    assert repo.calendar() == sample_schedule().calendar()
    assert set(repo.stations()) == set(sample_schedule().stations())
    assert set(repo.lines()) == set(sample_schedule().lines())


def test_refuses_missing_file_and_unknown_version(schedule_db, tmp_path):
    with pytest.raises(ScheduleUnreadable):
        SqliteScheduleRepository(tmp_path / "none.db", TZ)
    con = sqlite3.connect(schedule_db)
    con.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
    con.commit()
    con.close()
    with pytest.raises(ScheduleUnreadable):
        SqliteScheduleRepository(schedule_db, TZ)


def test_refuses_a_file_that_is_not_sqlite(tmp_path):
    path = tmp_path / "junk.db"
    path.write_text("this is not a database, it only has the right name\n" * 50)
    with pytest.raises(ScheduleUnreadable):
        SqliteScheduleRepository(path, TZ)


def test_file_is_opened_read_only(schedule_db, repo):
    with pytest.raises(sqlite3.OperationalError):
        repo._con.execute("DELETE FROM stations")


def test_close_closes_the_connection(schedule_db):
    repo = SqliteScheduleRepository(schedule_db, TZ)
    repo.close()
    with pytest.raises(sqlite3.ProgrammingError):
        repo._con.execute("SELECT 1")


@pytest.fixture
def opened(monkeypatch):
    """Every connection the repository opens, so a test can check each one was closed."""
    connections = []
    real_connect = sqlite3.connect

    def connect(*args, **kwargs):
        connections.append(real_connect(*args, **kwargs))
        return connections[-1]

    monkeypatch.setattr(sqlite_schedule.sqlite3, "connect", connect)
    return connections


def _is_closed(con: sqlite3.Connection) -> bool:
    try:
        con.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


@pytest.fixture
def unknown_version_db(schedule_db):
    with closing(sqlite3.connect(schedule_db)) as con:
        con.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
        con.commit()
    return schedule_db


def test_refused_file_leaves_no_connection_open(unknown_version_db, tmp_path, opened):
    junk = tmp_path / "junk.db"
    junk.write_text("this is not a database, it only has the right name\n" * 50)
    for path in (junk, unknown_version_db):
        with pytest.raises(ScheduleUnreadable):
            SqliteScheduleRepository(path, TZ)
    assert len(opened) == 2 and all(_is_closed(con) for con in opened)


def test_refuses_a_file_with_a_damaged_page_it_would_not_read_at_startup(schedule_db):
    con = sqlite3.connect(schedule_db)
    (page_size,) = con.execute("PRAGMA page_size").fetchone()
    (root,) = con.execute("SELECT rootpage FROM sqlite_master WHERE name='departures_by_train'").fetchone()
    con.close()
    data = bytearray(schedule_db.read_bytes())
    start = (root - 1) * page_size
    data[start : start + page_size] = bytes(range(256)) * (page_size // 256)
    schedule_db.write_bytes(data)
    with pytest.raises(ScheduleUnreadable):
        SqliteScheduleRepository(schedule_db, TZ)


def test_agency_names(repo):
    assert repo.agency_names() == ("Riverbend Rail",)


def test_a_schedule_built_before_agency_names_were_saved_has_none(schedule_db):
    with closing(sqlite3.connect(schedule_db)) as con:
        con.execute("DELETE FROM meta WHERE key='agency_names'")
        con.commit()
    repo = SqliteScheduleRepository(schedule_db, TZ)
    try:
        assert repo.agency_names() == ()
    finally:
        repo.close()
