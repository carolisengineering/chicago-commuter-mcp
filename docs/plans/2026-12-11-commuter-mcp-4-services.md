# Commuter MCP, Plan 4: Services

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the services that answer rider questions: departures (`next_trains` and `train_status`), line status and train location.

**Architecture:** Each service receives its ports through the constructor and combines the schedule with the live feeds. `next_trains` and `train_status` share one departures service. Everything is tested against the in-memory test doubles with a fixed clock.

**Spec:** `docs/design.md`

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` holds the tech stack, the global constraints, the file structure and the shared test fixture. Read it first; every task here assumes it.

**Needs:** Plan 1 (Foundation) and Task 8 from Plan 2 (station lookup). Plan 3 (for Task 12's decoder change); the tests use `InMemoryFeed`.

**Done when:** `uv run pytest` passes.

**Tasks:** 10, 11, 12. Task numbers run across all five plans, so a reference such as "Task 5" means the same task everywhere.

## Review Focus

1. A blank or whitespace-only line or train number. Expected: a `not_found` error. Tasks 11 and 12.
2. A realtime update for a train that is not in the schedule. Expected: ignored when listing departures, no crash. Task 10.
3. A station with no departures left in the days searched. Expected: an empty list plus a notice, not an error. Task 10.

---

### Task 10: Departures service, `next_trains`

**Files:**
- Create: `src/commuter_mcp/services/departures.py`
- Test: `tests/services/test_next_trains.py`

**Interfaces:**
- Consumes: `ScheduleRepository`, `RealtimeFeed`, `Clock`, `StationLookup`.
- Produces:

```python
DeparturesService(schedule, feed, clock, stations: StationLookup)
    async def next_trains(self, station: str, to_station: str | None = None,
                          direction: Direction | None = None, after: str | None = None,
                          limit: int = 5) -> ToolResult
    async def _merged(self, station: Station, to_station: Station | None) -> tuple[list[Departure], tuple[SourceStamp, ...], tuple[str, ...]]
        # schedule + live for yesterday, today and tomorrow; returns departures, sources, notices. Task 11 reuses it.
```

- `next_trains` data: `{"station": Station, "departures": [Departure, ...]}`.
- Rules, in order:
  1. If `schedule.calendar().covers(today)` is false, raise `Unavailable("The schedule has expired.")`.
  2. Resolve `station` and `to_station` through `StationLookup` (errors pass through).
  3. Load scheduled departures for `ServiceDay.around(clock.now())`.
  4. Fetch trip updates. On `Unavailable`: keep scheduled times, sources are the schedule only, add the notice `Live data is unavailable; times are scheduled.`
  5. Match each update to a departure on `(line_id, train_number, service_date)`. Canceled trip: `status="canceled"`, no live time. Stop update for this station: `skipped` gives `status="skipped"`; `no_data` or no update gives no live time; otherwise `live = TimeReading(departure or arrival, "live")`. An update that matches nothing is ignored.
  6. Skew: when the feed has five or more trips and fewer than half are found on their own line by `schedule.lines_for_train` on their service date, add the notice `The schedule may have changed; some trains may be missing.`
  7. `next_trains` only: drop `terminates` departures; filter by `direction`; keep those with `effective_time` at or after the start time; sort by `effective_time`; take `limit`.
  8. Start time is `clock.now()`, or today's date at `after` (`HH:MM`) in the agency zone. When that moment is more than 1 hour before `clock.now()`, use tomorrow's date at `after` instead.
  9. No departures left: empty list plus the notice `No departures found.`
- Sources: the schedule stamp, plus the trip updates stamp when the feed answered.

- [ ] **Step 1: Write the failing tests.** Put two helpers in `tests/doubles.py`. `svc(feed=None, clock=None)` builds the service over `sample_schedule()`, a `FixedClock()` and an empty `InMemoryFeed`. `update(line, number, stop_id, minutes_late, *, canceled=False, skipped=False, no_data=False)` builds a `TripUpdate` for today whose live time at `stop_id` is the sample schedule's time plus `minutes_late`. Results include tomorrow's trains once today's run out, so several tests look only at the first entries.

```python
def numbers(result): return [(d.line_id, d.train_number) for d in result.data["departures"]]

async def test_lists_upcoming_non_terminating_trains_in_time_order():
    r = await svc().next_trains("Central Terminal")
    assert numbers(r) == [("RED", "101"), ("BLUE", "100"), ("RED", "103"), ("RED", "199"), ("RED", "101")]
    assert [d.service_date for d in r.data["departures"]] == [NOW.date()] * 4 + [date(2027, 3, 11)]
    assert all(d.live is None and d.status == "running" for d in r.data["departures"])
    assert [s.name for s in r.sources] == ["schedule", "trip_updates"]

async def test_live_time_applied_and_reorders():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 10),))
    d = (await svc(feed).next_trains("CENTRAL")).data["departures"]
    assert [(x.line_id, x.train_number) for x in d][:2] == [("BLUE", "100"), ("RED", "101")]
    assert d[1].live == TimeReading(datetime(2027, 3, 10, 17, 50, tzinfo=TZ), "live")
    assert d[1].scheduled.source == "scheduled"

async def test_canceled_and_skipped_are_shown_with_status():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 0, canceled=True),
                                  update("BLUE", "100", "CENTRAL", 0, skipped=True)))
    d = (await svc(feed).next_trains("CENTRAL")).data["departures"]
    assert [(x.train_number, x.status, x.live) for x in d[:2]] == [("101", "canceled", None), ("100", "skipped", None)]

async def test_no_data_stop_keeps_scheduled_time():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "CENTRAL", 0, no_data=True),))
    assert (await svc(feed).next_trains("CENTRAL")).data["departures"][0].live is None

async def test_to_station_direction_limit_and_after():
    s = svc()
    assert set(numbers(await s.next_trains("CENTRAL", to_station="Harbor Point"))) == {("BLUE", "100")}
    assert numbers(await s.next_trains("NORTHGATE", direction="inbound", after="17:00"))[0] == ("RED", "100")
    assert numbers(await s.next_trains("CENTRAL", limit=1)) == [("RED", "101")]
    assert numbers(await s.next_trains("CENTRAL", after="18:30"))[0] == ("RED", "103")

async def test_feed_down_falls_back_to_scheduled_with_notice():
    feed = InMemoryFeed(); feed.fail = True
    r = await svc(feed).next_trains("CENTRAL")
    assert numbers(r)[0] == ("RED", "101") and [s.name for s in r.sources] == ["schedule"]
    assert r.notices == ("Live data is unavailable; times are scheduled.",)

async def test_update_for_unscheduled_train_is_ignored():
    feed = InMemoryFeed(trip_updates=(update("RED", "777", "CENTRAL", 5),))
    assert ("RED", "777") not in numbers(await svc(feed).next_trains("CENTRAL"))

async def test_skew_notice_when_most_updates_match_nothing():
    feed = InMemoryFeed(trip_updates=tuple(update("RED", str(n), "CENTRAL", 0) for n in (701, 702, 703, 704, 101)))
    assert "The schedule may have changed; some trains may be missing." in (await svc(feed).next_trains("CENTRAL")).notices

@pytest.mark.parametrize("kwargs", [{"direction": "outbound"}, {"to_station": "NORTHFIELD"}])
async def test_no_departures_gives_empty_list_and_notice(kwargs):
    r = await svc().next_trains("HARBOR", **kwargs)      # outbound trains only end at HARBOR
    assert r.data["departures"] == [] and r.notices == ("No departures found.",)

async def test_expired_schedule_is_unavailable():
    with pytest.raises(Unavailable): await svc(clock=FixedClock(datetime(2028, 2, 1, 9, 0, tzinfo=TZ))).next_trains("CENTRAL")

async def test_unknown_station_passes_through():
    with pytest.raises(NotFound): await svc().next_trains("zzzzqq")
```

- [ ] **Step 2: Run** `uv run pytest tests/services/test_next_trains.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** `DeparturesService` with `_merged` and `next_trains`.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add departures service with next_trains`.



---

### Task 11: Departures service, `train_status`

**Files:**
- Modify: `src/commuter_mcp/services/departures.py`
- Test: `tests/services/test_train_status.py`

**Interfaces:**
- Consumes: `DeparturesService._merged` from Task 10.
- Produces: `async def train_status(self, train_number: str, station: str, line: str | None = None) -> ToolResult`
- Data: `{"station": Station, "train": Departure}`. The `Departure` carries its `service_date`, which states which run is meant.
- Rules:
  1. Same expiry check and station resolution as `next_trains`.
  2. Normalize `train_number`: strip whitespace and a leading `#`. Blank: `NotFound("No train number given.")`.
  3. Normalize `line` by matching a line ID or name without regard to case. No match: `NotFound`, with all line IDs as candidates.
  4. From `_merged`, keep departures at this station with this number (and line, if given). Terminating trains are kept.
  5. More than one line among them: `Ambiguous`, candidates are the line IDs, sorted.
  6. None: if `lines_for_train` finds nothing today, `NotFound("No train <n> runs today.")`. If `line` was given and the number runs today but not on it, `NotFound("Train <n> does not run on the <line name> today.")` with the lines it does run on as candidates, sorted. Otherwise `NotFound("Train <n> does not stop at <station name>.")`.
  7. Choose the run: the earliest whose `effective_time` is no more than 30 minutes before `clock.now()`. If there is none, the latest.

- [ ] **Step 1: Write the failing tests**

```python
async def test_reports_scheduled_and_live_time():
    feed = InMemoryFeed(trip_updates=(update("RED", "101", "NORTHGATE", 6),))
    r = await svc(feed).train_status("101", "North Gate")
    t = r.data["train"]
    assert (t.line_id, t.service_date, t.status) == ("RED", NOW.date(), "running")
    assert t.scheduled == TimeReading(datetime(2027, 3, 10, 18, 0, tzinfo=TZ), "scheduled")
    assert t.live == TimeReading(datetime(2027, 3, 10, 18, 6, tzinfo=TZ), "live")

async def test_station_narrows_a_number_used_on_two_lines():
    assert (await svc().train_status("100", "Northgate")).data["train"].line_id == "RED"

async def test_number_on_two_lines_at_shared_station_is_ambiguous():
    with pytest.raises(Ambiguous) as e: await svc().train_status("100", "Central Terminal")
    assert e.value.candidates == ("BLUE", "RED")

async def test_line_parameter_resolves_ambiguity_and_includes_terminating_train():
    t = (await svc().train_status(" #100 ", "CENTRAL", line="red line")).data["train"]
    assert (t.line_id, t.terminates) == ("RED", True)

async def test_picks_next_run_once_todays_is_long_past():
    late = FixedClock(datetime(2027, 3, 10, 23, 0, tzinfo=TZ))
    assert (await svc(clock=late).train_status("101", "CENTRAL")).data["train"].service_date == date(2027, 3, 11)

async def test_keeps_todays_run_when_it_left_under_30_minutes_ago():
    just_after = FixedClock(datetime(2027, 3, 10, 18, 0, tzinfo=TZ))
    assert (await svc(clock=just_after).train_status("101", "CENTRAL")).data["train"].service_date == NOW.date()

@pytest.mark.parametrize("number, station, text", [
    ("101", "Harbor Point", "does not stop at Harbor Point"), ("4242", "CENTRAL", "No train 4242"), ("  ", "CENTRAL", "No train number")])
async def test_not_found_messages(number, station, text):
    with pytest.raises(NotFound, match=text): await svc().train_status(number, station)

async def test_unknown_line_lists_lines():
    with pytest.raises(NotFound) as e: await svc().train_status("101", "CENTRAL", line="green")
    assert set(e.value.candidates) == {"RED", "BLUE"}
```

- [ ] **Step 2: Run** `uv run pytest tests/services/test_train_status.py -v`. Expected: FAIL, `train_status` missing.
- [ ] **Step 3: Implement** `train_status`. Put the train number and line normalization in small module-level functions; Task 12 imports them.
- [ ] **Step 4: Run** `uv run pytest tests/services -v`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add train_status to departures service`.



---

### Task 12: Line status and train location services

**Files:**
- Create: `src/commuter_mcp/services/line_status.py`, `services/train_location.py`
- Modify: `src/commuter_mcp/domain/model.py`, `src/commuter_mcp/adapters/protobuf_feed.py`
- Test: `tests/services/test_line_status.py`, `tests/services/test_train_location.py`, `tests/adapters/test_protobuf_feed.py`

**Interfaces:**
- Consumes: `normalize_train_number(text) -> str` and `resolve_line(schedule, text) -> Line` from `services/departures.py`.
- Produces:

```python
LineStatusService(schedule, feed, clock)
    async def line_status(self, line: str) -> ToolResult
        # data: {"line": Line, "alerts": [{"header": str, "description": str, "url": str | None}, ...]}
TrainLocationService(schedule, feed, clock)
    async def train_location(self, train_number: str, line: str | None = None) -> ToolResult
        # data: {"train_number": str, "line": Line, "latitude": float, "longitude": float,
        #        "bearing": float | None, "reported_at": TimeReading(..., "live")}
```

- `line_status`: alerts whose `line_ids` contain the line. No alerts gives an empty list and the notice `No alerts are posted for this line.` It never says the line is running normally. Sources: the alerts stamp only. `Unavailable` from the feed passes through.
- `Alert` gains a last field `active_periods: tuple[tuple[datetime | None, datetime | None], ...] = ()`, each pair a start and an end, timezone-aware, `None` for an open side. `decode_alerts` fills it from `active_period`, with a `start` or `end` of zero as `None`.
- `line_status` leaves out an alert that is not in effect at `clock.now()`. An alert with no periods is always in effect; otherwise it is in effect when any period has `start <= now < end`, an open side always matching.
- `train_location`: with no `line`, if `lines_for_train` finds more than one line today, `Ambiguous` with those line IDs, sorted, before fetching positions. Then positions with this train number (and line, if given). More than one line: `Ambiguous` with line IDs. A matching position is reported even for a number the schedule does not know; its line comes from the schedule's lines, or `Line(id, id)` for a line the schedule does not know. None: the same `No train <n> runs today.` and `does not run on the <line name> today` errors as `train_status`, otherwise `NotFound("Train <n> is not reporting a position.")`. Sources: the vehicle positions stamp only.

- [ ] **Step 1: Write the failing tests.** Also add `test_line_status_leaves_out_an_ended_alert`, `test_line_status_leaves_out_an_alert_not_yet_started` and `test_alert_with_no_periods_is_always_listed` to the line status tests, and `test_alert_active_periods_are_read` to the decoder's test file. Add to `tests/doubles.py`: `pos(line, number, latitude, longitude)`, a `VehiclePosition` for today reported at `NOW`; and `loc(positions=())`, a `TrainLocationService` over `sample_schedule()`, an `InMemoryFeed` with those positions, and a `FixedClock()`.

```python
async def test_line_status_filters_by_line_and_accepts_name():
    feed = InMemoryFeed(alerts=(Alert("1", ("RED",), (), "Track work", "Expect delays.", None),
                            Alert("2", ("BLUE",), (), "Elevator out", "At Harbor Point.", "https://x")))
    r = await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("red line")
    assert r.data["line"].id == "RED"
    assert r.data["alerts"] == [{"header": "Track work", "description": "Expect delays.", "url": None}]
    assert [s.name for s in r.sources] == ["alerts"]

async def test_line_status_no_alerts_gives_notice_not_a_claim():
    r = await LineStatusService(sample_schedule(), InMemoryFeed(), FixedClock()).line_status("BLUE")
    assert r.data["alerts"] == [] and r.notices == ("No alerts are posted for this line.",)

@pytest.mark.parametrize("line", ["green", "", "  "])
async def test_line_status_unknown_or_blank_line(line):
    with pytest.raises(NotFound): await LineStatusService(sample_schedule(), InMemoryFeed(), FixedClock()).line_status(line)

async def test_line_status_feed_down_is_unavailable():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable): await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("RED")

async def test_location_reports_position_with_live_label():
    r = await loc(positions=(pos("RED", "101", 41.9, -87.7),)).train_location("101")
    assert (r.data["line"].id, r.data["latitude"], r.data["longitude"]) == ("RED", 41.9, -87.7)
    assert r.data["reported_at"].source == "live" and [s.name for s in r.sources] == ["vehicle_positions"]

async def test_location_ambiguous_across_lines_then_resolved_by_line():
    service = loc(positions=(pos("RED", "100", 1.0, 1.0), pos("BLUE", "100", 2.0, 2.0)))
    with pytest.raises(Ambiguous) as e: await service.train_location("100")
    assert e.value.candidates == ("BLUE", "RED")
    assert (await service.train_location("100", line="blue")).data["latitude"] == 2.0

@pytest.mark.parametrize("number, text", [("4242", "No train 4242"), ("103", "not reporting a position"), (" ", "No train number")])
async def test_location_not_found(number, text):
    with pytest.raises(NotFound, match=text): await loc().train_location(number)
```

- [ ] **Step 2: Run** `uv run pytest tests/services/test_line_status.py tests/services/test_train_location.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** both services.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add line status and train location services`.


