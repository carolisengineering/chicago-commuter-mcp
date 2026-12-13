# Commuter MCP, Plan 2: Schedule Data

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the GTFS zip into a SQLite schedule file, read it back through the `ScheduleRepository` port, and look up stations by name.

**Architecture:** A builder writes the SQLite file using a schema module that the repository also imports, so the layout is defined once. A contract test proves the builder's output behaves like the in-memory test double.

**Spec:** `docs/design.md`

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` holds the tech stack, the global constraints, the file structure and the shared test fixture. Read it first; every task here assumes it.

**Needs:** Plan 1 (Foundation).

**Done when:** `uv run pytest` passes. Optional hand check, once `.env` has the two schedule URLs from `.env.example`: `uv run python -m commuter_mcp.schedule.build --out data/schedule.db` prints a summary with about 240 stations, 11 lines and about 70,000 departures.

**Tasks:** 6, 7, 8. Task numbers run across all five plans, so a reference such as "Task 5" means the same task everywhere.

## Review Focus

- A blank or whitespace-only station name. Expected: a `not_found` error, not a crash or a match on everything. Task 8.

---

### Task 6: Schedule schema and builder

**Files:**
- Create: `src/commuter_mcp/adapters/upstream_ids.py`, `src/commuter_mcp/schedule/__init__.py`, `schedule/schema.py`, `schedule/build.py`, `tests/fixtures/gtfs/*.txt`, `tests/conftest.py`
- Test: `tests/adapters/test_upstream_ids.py`, `tests/schedule/test_build.py`

**Interfaces:**
- Produces, in `upstream_ids.py` (the only place that knows upstream ID formats):

```python
def train_number_from_trip_id(trip_id: str) -> str   # trailing digits of the second "_" part;
                                                     # that whole part if it has none; the whole id if there is no "_"
def direction_from_id(direction_id: str) -> Direction    # "1" inbound, anything else outbound
```

- Produces, in `schema.py`: `SCHEMA_VERSION = 1` and `DDL: str` creating:

```sql
meta(key TEXT PRIMARY KEY, value TEXT)            -- schema_version, published_at (ISO 8601)
stations(id TEXT PRIMARY KEY, name TEXT)
lines(id TEXT PRIMARY KEY, name TEXT)
services(service_id TEXT PRIMARY KEY, weekdays TEXT, start_date TEXT, end_date TEXT)  -- weekdays like "01234"
service_exceptions(service_id TEXT, date TEXT, added INTEGER)
departures(trip_id TEXT, service_id TEXT, line_id TEXT, train_number TEXT, direction TEXT,
           headsign TEXT, station_id TEXT, stop_sequence INTEGER, departure_time TEXT, terminates INTEGER)
-- indexes on departures(station_id, service_id), departures(trip_id), departures(train_number)
```

- Produces, in `build.py`:

```python
BuildSummary(stations: int, lines: int, departures: int, calendar_start: date, calendar_end: date)
class ScheduleRejected(Exception): ...
def parse_published(text: str) -> datetime      # "12/10/26 02:20:03 AM America/Chicago"
def build_schedule(zip_path: Path, published_at: datetime, out_path: Path) -> BuildSummary
def check_schedule(summary: BuildSummary, today: date, previous: BuildSummary | None = None) -> None
def main(argv: Sequence[str] | None = None) -> int   # python -m commuter_mcp.schedule.build --out PATH
```

- `build_schedule` strips every field and header, writes to a temporary file and renames it into place, and uses `shapes.txt` and fare files for nothing.
- `check_schedule` raises `ScheduleRejected` when: there are no stations; there are no departures; `today` is outside the calendar range; or, with `previous`, stations or departures fall below 80% of the previous count.
- `main` reads `SCHEDULE_ZIP_URL` and `SCHEDULE_PUBLISHED_URL` from `BuildSettings` (which needs no feed settings), downloads both with httpx, builds, checks against today's date, and prints the summary. Exit code 1 on `ScheduleRejected`. It has no automated test for the download; Task 16 runs it by hand.
- Produces, in `conftest.py`: fixtures `gtfs_zip(tmp_path) -> Path` (zips `tests/fixtures/gtfs`) and `schedule_db(gtfs_zip, tmp_path) -> Path` (built with `published_at` of `2027-03-09T02:20:03` Central).

- [ ] **Step 1: Write the fixture files** exactly as in "Shared test fixture", plus `trips.txt` headsigns (`Central Terminal` for inbound, the last stop's name for outbound) and `stop_sequence` starting at 1.

- [ ] **Step 2: Write the failing tests**

```python
@pytest.mark.parametrize("trip_id, number", [("RED_RD100_V1_A", "100"), ("MD-N_MN2152_V3_A", "2152"),
                                             ("X_ABC_V1_A", "ABC"), ("plain", "plain")])
def test_train_number_from_trip_id(trip_id, number):
    assert train_number_from_trip_id(trip_id) == number

def test_direction(): assert direction_from_id("1") == "inbound" and direction_from_id("0") == "outbound"

def test_parse_published():
    assert parse_published("12/10/26 02:20:03 AM America/Chicago\n") == datetime(
        2026, 12, 10, 2, 20, 3, tzinfo=ZoneInfo("America/Chicago"))

def test_build_summary(gtfs_zip, tmp_path):
    s = build_schedule(gtfs_zip, PUBLISHED, tmp_path / "s.db")
    assert (s.stations, s.lines, s.departures) == (5, 2, 21)
    assert (s.calendar_start, s.calendar_end) == (date(2027, 1, 4), date(2027, 12, 31))

def test_build_strips_padded_fields_and_marks_last_stop(schedule_db):
    rows = sqlite3.connect(schedule_db).execute(
        "SELECT station_id, train_number, direction, terminates FROM departures "
        "WHERE trip_id='RED_RD100_V1_A' ORDER BY stop_sequence").fetchall()
    assert rows == [("NORTHFIELD", "100", "inbound", 0), ("NORTHGATE", "100", "inbound", 0),
                    ("CENTRAL", "100", "inbound", 1)]

def test_meta_records_version_and_published(schedule_db):
    meta = dict(sqlite3.connect(schedule_db).execute("SELECT key, value FROM meta"))
    assert meta["schema_version"] == "1" and meta["published_at"].startswith("2027-03-09T02:20:03")

GOOD = BuildSummary(5, 2, 21, date(2027, 1, 4), date(2027, 12, 31))
@pytest.mark.parametrize("summary, today, previous", [
    (dataclasses.replace(GOOD, stations=0), date(2027, 3, 10), None),
    (dataclasses.replace(GOOD, departures=0), date(2027, 3, 10), None),
    (GOOD, date(2028, 1, 1), None),
    (dataclasses.replace(GOOD, departures=16), date(2027, 3, 10), GOOD),
])
def test_check_schedule_rejects(summary, today, previous):
    with pytest.raises(ScheduleRejected): check_schedule(summary, today, previous)

def test_check_schedule_accepts_good_build(): check_schedule(GOOD, date(2027, 3, 10), GOOD)
```

- [ ] **Step 3: Run** `uv run pytest tests/adapters/test_upstream_ids.py tests/schedule -v`. Expected: FAIL on import.
- [ ] **Step 4: Implement** the three modules.
- [ ] **Step 5: Run** again. Expected: PASS.
- [ ] **Step 6: Commit:** `feat: build SQLite schedule from GTFS zip`.


---

### Task 7: SqliteScheduleRepository

**Files:**
- Create: `src/commuter_mcp/adapters/sqlite_schedule.py`
- Test: `tests/adapters/test_sqlite_schedule.py`

**Interfaces:**
- Consumes: `schema.SCHEMA_VERSION`, the `schedule_db` fixture, `ScheduleRepository` port.
- Produces:

```python
class ScheduleUnreadable(Exception): ...
SqliteScheduleRepository(path: Path, tz: ZoneInfo)   # implements ScheduleRepository
```

- The constructor raises `ScheduleUnreadable` when the file is missing, is not SQLite, or has a `schema_version` other than `SCHEMA_VERSION`. Open the file read-only. `stations()`, `lines()` and `calendar()` are loaded once and cached on the instance. `stamp()` is `SourceStamp("schedule", published_at)`. `Station.line_ids` comes from the lines that stop there, sorted.

- [ ] **Step 1: Write the failing tests.** This is the pipeline contract test: the builder's output must behave like `sample_schedule()`.

```python
@pytest.fixture
def repo(schedule_db): return SqliteScheduleRepository(schedule_db, TZ)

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
        con.execute("INSERT INTO departures VALUES (?, 'WK', ?, ?, 'outbound', 'Somewhere', 'CENTRAL', 1, '09:00:00', 0)",
                    (f"{line}_X{number}_V1_A", line, number))
    con.commit(); con.close()
    got = SqliteScheduleRepository(schedule_db, TZ).departures("CENTRAL", ServiceDay(NOW.date(), TZ))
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

def test_refuses_missing_file_and_unknown_version(schedule_db, tmp_path):
    with pytest.raises(ScheduleUnreadable): SqliteScheduleRepository(tmp_path / "none.db", TZ)
    con = sqlite3.connect(schedule_db)
    con.execute("UPDATE meta SET value='999' WHERE key='schema_version'"); con.commit(); con.close()
    with pytest.raises(ScheduleUnreadable): SqliteScheduleRepository(schedule_db, TZ)
```

- [ ] **Step 2: Run** `uv run pytest tests/adapters/test_sqlite_schedule.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** the repository.
- [ ] **Step 4: Run** again. Expected: PASS. If the first test fails, fix whichever of the in-memory schedule or the repository disagrees with "Shared test fixture".
- [ ] **Step 5: Commit:** `feat: add SQLite schedule repository`.


---

### Task 8: Station lookup service

**Files:**
- Create: `src/commuter_mcp/services/__init__.py`, `services/station_lookup.py`
- Test: `tests/services/test_station_lookup.py`

**Interfaces:**
- Consumes: `ScheduleRepository`.
- Produces:

```python
StationLookup(schedule: ScheduleRepository, aliases: Mapping[str, str] | None = None)   # alias name -> station ID
    .resolve(query: str) -> Station              # raises NotFound or Ambiguous, both with station names as candidates
    .search(query: str, limit: int = 5) -> ToolResult   # data: {"query": str, "stations": [Station, ...]}
```

- Matching, on text lowercased with punctuation and the word "station" removed:
  - score 1.0 when the query equals a station's code or name;
  - score 0.9 when every query word is the start of a word in the name, in order (so `north` scores 0.9 against both `North Gate` and `Northfield`);
  - score 0.9 too when the query and name have the same letters with different spacing (`la salle` for `LaSalle`);
  - otherwise `difflib.SequenceMatcher` ratio against the name.
  - A configured alias counts as another name for its station. Apostrophes are dropped, not turned into spaces.
- A query with no words left after cleaning matches nothing.
- `resolve`: keep scores of 0.75 or more (raised from 0.6 after a check against real station names). None: `NotFound`, with up to three names scoring 0.5 or more as candidates. Top score is 1.0, or beats the second by 0.15 or more: return it. Otherwise `Ambiguous` with up to five names, best first.
- `search` returns matches scoring 0.75 or more, best first, with `sources=(schedule.stamp(),)`. It never raises for no match; it returns an empty list and the notice `No station matched "<query>".`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.fixture
def lookup(): return StationLookup(sample_schedule())

@pytest.mark.parametrize("query, station_id", [
    ("CENTRAL", "CENTRAL"), ("central", "CENTRAL"), ("Central Terminal", "CENTRAL"),
    ("central terminal station", "CENTRAL"), ("harbor", "HARBOR"), ("Lakeside.", "LAKESIDE")])
def test_resolve(lookup, query, station_id): assert lookup.resolve(query).id == station_id

def test_ambiguous_lists_candidates(lookup):
    with pytest.raises(Ambiguous) as e: lookup.resolve("north")
    assert set(e.value.candidates) == {"North Gate", "Northfield"}

@pytest.mark.parametrize("query", ["", "   ", "zzzzqq"])
def test_blank_or_unknown_is_not_found(lookup, query):
    with pytest.raises(NotFound): lookup.resolve(query)

def test_search_returns_result_with_schedule_source(lookup):
    r = lookup.search("north")
    assert {s.id for s in r.data["stations"]} == {"NORTHGATE", "NORTHFIELD"}
    assert r.sources == (sample_schedule().stamp(),)

def test_search_no_match_is_empty_with_notice(lookup):
    r = lookup.search("zzzzqq")
    assert r.data["stations"] == [] and r.notices == ('No station matched "zzzzqq".',)
```

- [ ] **Step 2: Run** `uv run pytest tests/services/test_station_lookup.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add station lookup service`.

