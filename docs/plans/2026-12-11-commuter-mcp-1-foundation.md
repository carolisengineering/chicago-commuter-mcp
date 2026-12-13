# Commuter MCP, Plan 1: Foundation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create the project, its settings, the domain objects, the three ports and the test doubles.

**Architecture:** Nothing runs yet. This plan produces the types and test doubles every later plan builds on.

**Spec:** `docs/design.md`

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` holds the tech stack, the global constraints, the file structure and the shared test fixture. Read it first; every task here assumes it.

**Needs:** None.

**Done when:** `uv run pytest` passes, and `tests/doubles.py` provides `sample_schedule()`, `InMemoryFeed` and `FixedClock`.

**Tasks:** 1, 2, 3, 4, 5. Task numbers run across all five plans, so a reference such as "Task 5" means the same task everywhere.

## Review Focus

- None of the five review-focus inputs falls in this plan. Its own edge cases (naive datetimes, malformed GTFS times, clock-change days, dates outside the calendar) are in the task tests.

---

### Task 1: Project scaffold and settings

**Files:**
- Create: `pyproject.toml`, `.env.example`, `src/commuter_mcp/__init__.py`, `src/commuter_mcp/settings.py`
- Modify: `.gitignore` (add `data/`)
- Test: `tests/test_settings.py`

**Interfaces:**
- Produces: `Settings` (pydantic-settings `BaseSettings`, reads the environment and `.env`), with fields:

| Field | Environment variable | Default |
| --- | --- | --- |
| `feed_api_key: str` | `FEED_API_KEY` | required |
| `feed_trip_updates_url: str` | `FEED_TRIP_UPDATES_URL` | required |
| `feed_vehicle_positions_url: str` | `FEED_VEHICLE_POSITIONS_URL` | required |
| `feed_alerts_url: str` | `FEED_ALERTS_URL` | required |
| `schedule_zip_url: str` | `SCHEDULE_ZIP_URL` | required; moved to `BuildSettings` in Plan 2 |
| `schedule_published_url: str` | `SCHEDULE_PUBLISHED_URL` | required; moved to `BuildSettings` in Plan 2 |
| `disclaimer: str` | `DISCLAIMER` | required, not blank |
| `agency_timezone: str` | `AGENCY_TIMEZONE` | `America/Chicago` |
| `realtime_ttl_seconds: int` | `REALTIME_TTL_SECONDS` | `30`, minimum 30 |
| `upstream_timeout_seconds: float` | `UPSTREAM_TIMEOUT_SECONDS` | `5` |
| `realtime_max_stale_seconds: int` | `REALTIME_MAX_STALE_SECONDS` | `300` |
| `schedule_path: Path` | `SCHEDULE_PATH` | `data/schedule.db` |
| `allowed_hosts: list[str]` | `ALLOWED_HOSTS` (comma-separated) | `localhost:8080`, `127.0.0.1:8080` |

- Also `Settings.tz -> ZoneInfo` property.

- [ ] **Step 1: Create the project.** `uv init --lib --name commuter-mcp --python 3.13`, then `uv add 'mcp>=2.3,<3' httpx gtfs-realtime-bindings pydantic-settings` and `uv add --dev pytest pytest-asyncio`. In `pyproject.toml` set `[tool.pytest.ini_options]` with `asyncio_mode = "auto"`, `testpaths = ["tests"]`, `pythonpath = ["."]` (so tests can `from tests.doubles import ...`).

- [ ] **Step 2: Write `.env.example`** with every variable from the table and no secret. Fill the three feed URLs and two schedule URLs with the real upstream addresses from the local research notes ("Getting a key", newer API; the notes file is kept out of git). Leave `FEED_API_KEY=` empty. Set `DISCLAIMER` to the "not affiliated" line from the notes.

- [ ] **Step 3: Write the failing tests**

```python
BASE = dict(feed_api_key="k", feed_trip_updates_url="https://x/t",
            feed_vehicle_positions_url="https://x/p", feed_alerts_url="https://x/a",
            disclaimer="Not affiliated with the agency.")

def make(**over): return Settings(_env_file=None, **(BASE | over))

def test_defaults():
    s = make()
    assert s.realtime_ttl_seconds == 30 and s.upstream_timeout_seconds == 5
    assert s.realtime_max_stale_seconds == 300
    assert s.tz == ZoneInfo("America/Chicago")

@pytest.mark.parametrize("over", [{"disclaimer": "  "}, {"realtime_ttl_seconds": 29},
                                  {"feed_alerts_url": ""}, {"agency_timezone": "Mars/Base"}])
def test_rejects_bad_config(over):
    with pytest.raises(ValidationError): make(**over)

def test_allowed_hosts_splits_commas(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", "a.example, b.example")
    assert make().allowed_hosts == ["a.example", "b.example"]
```

- [ ] **Step 4: Run** `uv run pytest tests/test_settings.py -v`. Expected: FAIL, `Settings` not defined.
- [ ] **Step 5: Implement `Settings`** in `src/commuter_mcp/settings.py`.
- [ ] **Step 6: Run** the same command. Expected: PASS.
- [ ] **Step 7: Commit** everything, including `docs/` and `.gitignore`: `chore: scaffold project and settings`. Confirm first that `git status` lists neither `.env` nor the research notes file; both stay out of git.


---

### Task 2: Domain errors and value objects

**Files:**
- Create: `src/commuter_mcp/domain/__init__.py`, `domain/errors.py`, `domain/model.py`
- Test: `tests/domain/test_model.py`

**Interfaces:**
- Produces, in `errors.py`:

```python
class DomainError(Exception):
    kind: ClassVar[str]
    def __init__(self, message: str, candidates: Sequence[str] = ()): ...
    message: str; candidates: tuple[str, ...]
class NotFound(DomainError):    kind = "not_found"
class Ambiguous(DomainError):   kind = "ambiguous"
class Unavailable(DomainError): kind = "unavailable"
```

- Produces, in `model.py`:

```python
Direction = Literal["inbound", "outbound"]
TimeSource = Literal["live", "scheduled"]
DepartureStatus = Literal["running", "canceled", "skipped"]

Line(id: str, name: str)
Station(id: str, name: str, line_ids: tuple[str, ...])
TimeReading(time: datetime, source: TimeSource)
SourceStamp(name: str, last_updated: datetime)
Departure(line_id: str, train_number: str, direction: Direction, headsign: str,
          station_id: str, service_date: date, scheduled: TimeReading,
          live: TimeReading | None = None, status: DepartureStatus = "running",
          terminates: bool = False)
    .effective_time -> datetime          # live time if present, else scheduled
StopUpdate(stop_id: str, arrival: datetime | None, departure: datetime | None,
           skipped: bool = False, no_data: bool = False)
TripUpdate(line_id: str, train_number: str, service_date: date,
           canceled: bool, stops: tuple[StopUpdate, ...])
VehiclePosition(line_id: str, train_number: str, service_date: date,
                latitude: float, longitude: float, bearing: float | None,
                reported_at: datetime)
Alert(id: str, line_ids: tuple[str, ...], station_ids: tuple[str, ...],
      header: str, description: str, url: str | None)
FeedSnapshot[T](items: tuple[T, ...], stamp: SourceStamp)
ToolResult(data: Any, sources: tuple[SourceStamp, ...], notices: tuple[str, ...] = ())
```

- `TimeReading` and `SourceStamp` raise `ValueError` for a naive `datetime`.

- [ ] **Step 1: Write the failing tests**

```python
def test_error_kinds_and_candidates():
    e = Ambiguous("which one?", ["RED", "BLUE"])
    assert isinstance(e, DomainError) and e.kind == "ambiguous"
    assert e.candidates == ("RED", "BLUE") and str(e) == "which one?"
    assert NotFound("x").kind == "not_found" and Unavailable("x").kind == "unavailable"

def test_time_reading_rejects_naive_datetime():
    with pytest.raises(ValueError): TimeReading(datetime(2027, 3, 10, 17, 0), "live")

def test_departure_effective_time_prefers_live():
    sched = TimeReading(NOW, "scheduled"); live = TimeReading(NOW + timedelta(minutes=4), "live")
    d = Departure("RED", "101", "outbound", "Northfield", "CENTRAL", NOW.date(), sched)
    assert d.effective_time == NOW
    assert dataclasses.replace(d, live=live).effective_time == live.time

def test_value_objects_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError): Line("RED", "Red Line").id = "X"
```

(`NOW` here is a local constant: `datetime(2027, 3, 10, 17, 15, tzinfo=ZoneInfo("America/Chicago"))`. Task 5 moves it to `tests/doubles.py`.)

- [ ] **Step 2: Run** `uv run pytest tests/domain/test_model.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** both modules as specified.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add domain errors and value objects`.


---

### Task 3: ServiceDay

**Files:**
- Create: `src/commuter_mcp/domain/service_day.py`
- Test: `tests/domain/test_service_day.py`

**Interfaces:**
- Produces:

```python
ServiceDay(date: date, tz: ZoneInfo)
    .at(gtfs_time: str) -> datetime      # "HH:MM:SS", hours may exceed 23
    @classmethod around(now: datetime) -> tuple[ServiceDay, ServiceDay, ServiceDay]
                                         # yesterday, today, tomorrow in now's zone
```

- `at` follows the GTFS rule: the time counts from noon minus 12 hours on the service date. Compute in UTC so clock-change days come out right. A malformed string raises `ValueError`.

- [ ] **Step 1: Write the failing tests**

```python
TZ = ZoneInfo("America/Chicago")
def local(y, mo, d, h, mi=0): return datetime(y, mo, d, h, mi, tzinfo=TZ)

def test_ordinary_time():
    assert ServiceDay(date(2027, 3, 10), TZ).at("17:40:00") == local(2027, 3, 10, 17, 40)

def test_time_past_midnight_belongs_to_next_calendar_day():
    assert ServiceDay(date(2027, 3, 10), TZ).at("25:10:00") == local(2027, 3, 11, 1, 10)

def test_spring_forward_day():      # clocks change on 2027-03-14
    assert ServiceDay(date(2027, 3, 14), TZ).at("08:00:00") == local(2027, 3, 14, 8)

def test_fall_back_day():           # clocks change on 2027-11-07
    assert ServiceDay(date(2027, 11, 7), TZ).at("08:00:00") == local(2027, 11, 7, 8)

def test_around_returns_yesterday_today_tomorrow():
    days = ServiceDay.around(local(2027, 3, 10, 0, 30))
    assert [d.date for d in days] == [date(2027, 3, 9), date(2027, 3, 10), date(2027, 3, 11)]

@pytest.mark.parametrize("bad", ["", "5:40", "17:60:00", "ab:cd:ef"])
def test_rejects_malformed_time(bad):
    with pytest.raises(ValueError): ServiceDay(date(2027, 3, 10), TZ).at(bad)
```

- [ ] **Step 2: Run** `uv run pytest tests/domain/test_service_day.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** `ServiceDay`.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add ServiceDay with GTFS time conversion`.


---

### Task 4: ServiceCalendar

**Files:**
- Create: `src/commuter_mcp/domain/service_calendar.py`
- Test: `tests/domain/test_service_calendar.py`

**Interfaces:**
- Produces:

```python
WeeklyService(service_id: str, weekdays: frozenset[int], start: date, end: date)  # Monday is 0
CalendarException(service_id: str, date: date, added: bool)
ServiceCalendar(weekly: tuple[WeeklyService, ...], exceptions: tuple[CalendarException, ...])
    .services_on(day: date) -> frozenset[str]
    .covers(day: date) -> bool    # day is inside the earliest start and latest end
```

- [ ] **Step 1: Write the failing tests** using the fixture's calendar (`WK`, `WE`, and the two exceptions on 2027-07-05):

```python
def test_weekday_and_weekend():
    assert CAL.services_on(date(2027, 3, 10)) == {"WK"}      # Wednesday
    assert CAL.services_on(date(2027, 3, 13)) == {"WE"}      # Saturday

def test_exception_removes_and_adds():
    assert CAL.services_on(date(2027, 7, 5)) == {"WE"}       # a Monday

def test_outside_range_has_no_service_and_is_not_covered():
    assert CAL.services_on(date(2028, 1, 3)) == frozenset()
    assert not CAL.covers(date(2028, 1, 3)) and not CAL.covers(date(2027, 1, 3))
    assert CAL.covers(date(2027, 1, 4)) and CAL.covers(date(2027, 12, 31))

def test_empty_calendar_covers_nothing():
    assert not ServiceCalendar((), ()).covers(date(2027, 3, 10))
```

- [ ] **Step 2: Run** `uv run pytest tests/domain/test_service_calendar.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add ServiceCalendar`.


---

### Task 5: Ports and test doubles

**Files:**
- Create: `src/commuter_mcp/ports.py`, `src/commuter_mcp/adapters/__init__.py`, `adapters/system_clock.py`, `tests/doubles.py`
- Test: `tests/test_doubles.py`

**Interfaces:**
- Consumes: everything from Tasks 2 to 4.
- Produces, in `ports.py` (all `typing.Protocol`):

```python
class Clock(Protocol):
    def now(self) -> datetime: ...
class RealtimeFeed(Protocol):
    async def trip_updates(self) -> FeedSnapshot[TripUpdate]: ...
    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]: ...
    async def alerts(self) -> FeedSnapshot[Alert]: ...       # each may raise Unavailable
class ScheduleRepository(Protocol):
    def stations(self) -> Sequence[Station]: ...
    def lines(self) -> Sequence[Line]: ...
    def calendar(self) -> ServiceCalendar: ...
    def departures(self, station_id: str, day: ServiceDay,
                   to_station_id: str | None = None) -> Sequence[Departure]: ...
    def lines_for_train(self, train_number: str, day: ServiceDay) -> Sequence[str]: ...
    def stamp(self) -> SourceStamp: ...
```

- `departures` returns only trains whose service runs on `day`, with `live=None`, sorted by scheduled time. With `to_station_id`, only trains that reach that station later on the same trip.
- `SystemClock(tz: ZoneInfo).now()`.
- Produces, in `tests/doubles.py`:

```python
TZ; NOW                                   # 2027-03-10T17:15 Central
FixedClock(now: datetime = NOW)           # .now(); .advance(seconds)
InMemoryFeed(trip_updates=(), positions=(), alerts=(), at: datetime = NOW)
    .calls: Counter[str]                  # fetch count by feed name
    .fail: bool                           # when True every method raises Unavailable
    .gate: asyncio.Event | None           # when set, methods wait on it before returning
InMemorySchedule(stations, lines, calendar, departures, published: datetime)
    # departures: a list of (Departure, later_station_ids) pairs; implements the port by filtering
sample_schedule() -> InMemorySchedule         # the trains from "Shared test fixture", as objects
dep(line, number, station, hhmm, *, direction="outbound", day=NOW.date(), terminates=False) -> Departure
```

- [ ] **Step 1: Write the failing tests** for the test doubles, so later tasks can trust them:

```python
def test_sample_schedule_departures_at_central():
    got = sample_schedule().departures("CENTRAL", ServiceDay(NOW.date(), TZ))
    assert [(d.line_id, d.train_number) for d in got] == [
        ("RED", "100"), ("RED", "101"), ("BLUE", "100"), ("BLUE", "102"), ("RED", "103"), ("RED", "199")]
    assert [d.terminates for d in got] == [True, False, False, True, False, False]

def test_sample_schedule_to_station_filter():
    got = sample_schedule().departures("CENTRAL", ServiceDay(NOW.date(), TZ), "HARBOR")
    assert [(d.line_id, d.train_number) for d in got] == [("BLUE", "100")]

def test_sample_schedule_respects_calendar():
    saturday = ServiceDay(date(2027, 3, 13), TZ)
    assert [d.train_number for d in sample_schedule().departures("CENTRAL", saturday)] == ["901"]

def test_lines_for_train():
    assert sorted(sample_schedule().lines_for_train("100", ServiceDay(NOW.date(), TZ))) == ["BLUE", "RED"]

async def test_in_memory_feed_counts_and_fails():
    feed = InMemoryFeed()
    await feed.alerts(); assert feed.calls["alerts"] == 1
    feed.fail = True
    with pytest.raises(Unavailable): await feed.alerts()
```

- [ ] **Step 2: Run** `uv run pytest tests/test_doubles.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** the ports, `SystemClock`, and the test doubles. Replace the local `NOW` in `tests/domain/test_model.py` with the import.
- [ ] **Step 4: Run** `uv run pytest -v`. Expected: all PASS.
- [ ] **Step 5: Commit:** `feat: add ports, system clock and test doubles`.

