# Commuter MCP, Plan 3b: Realtime Hardening

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the open items from the plan 3 review: a refresh that survives a canceled caller and has a total deadline, a decoder that skips bad entities, and written homes in plans 4 and 5 for everything not built here.

**Architecture:** `CachingRealtimeFeed` replaces its per-feed lock with one shielded refresh task per feed, run under a deadline. `protobuf_feed.py` reads entities one at a time so a bad one is skipped, and reads the response body as a capped stream. No domain model changes.

**Tech Stack:** Python 3.13, asyncio, httpx, `gtfs-realtime-bindings`, pytest with pytest-asyncio. No new dependencies.

**Spec:** `docs/specs/2026-12-13-realtime-hardening-design.md`, a follow-up to `docs/design.md`. Read both.

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` holds the global constraints and the shared test fixture.

**Needs:** Plan 3 (PR #6) merged to `main`. Independent of plans 4 and 5, which have not started.

**Done when:** `uv run pytest` passes and plans 4 and 5 carry the edits from Task 19.

**Tasks:** 17, 18, 19. Task numbers continue from the first five plans.

**Setup:** cut the branch `plan-3b-realtime-hardening` from `main`. Commit this plan and the spec first: `docs: add realtime hardening design and plan`.

## Global Constraints

- Python `>=3.13`. Run everything through `uv run`. Add no dependencies.
- Write each test before the code it covers. No test touches the network.
- Test data is synthetic: made-up stations, lines and trains. Never check in data copied from the upstream feeds.
- The upstream agency's name never appears under `src/`.
- American spelling in code, comments, copy and commit messages.
- All datetimes are timezone-aware.
- Realtime time-to-live is 30 seconds and never lower. Upstream timeout 5 seconds. Maximum age of a last good entry 5 minutes.
- An instance never fetches a realtime feed more often than the time-to-live, for any reason, including a canceled caller.
- `Unavailable` messages are plain and never include the token, the URL or upstream error text.
- No domain model changes and no logging in this plan.
- Test output is pristine: no warnings, no "Task exception was never retrieved".
- Commit after each task. End every commit message with the attribution lines the session provides.

## Review Focus

1. Every caller waiting on a refresh is canceled, and the refresh then fails with an unexpected error. Expected: nothing is reported to the event loop's exception handler, and later callers within the time-to-live get `Unavailable`. Task 17.
2. `fetch_timeout` is longer than the time-to-live, and a refresh is still in flight when the time-to-live passes. Expected: the new caller joins that refresh; no second upstream request. Task 17.
3. A feed whose only entities of its kind are marked deleted. Expected: an empty snapshot, not `Unavailable`. Task 18.
4. A response body of exactly 10 MB. Expected: accepted; one byte more is `Unavailable`. Task 18.
5. The connection drops partway through the body. Expected: `Unavailable` with the usual message. Task 18.

---

### Task 17: Shielded refresh task with a deadline

**Files:**
- Modify: `src/commuter_mcp/adapters/caching_feed.py`
- Modify: `tests/adapters/test_caching_feed.py`
- Modify: `docs/design.md` (section 6, "Realtime cache")

**Interfaces:**
- Consumes: `RealtimeFeed`, `Clock`, `Unavailable`, `InMemoryFeed` (`calls`, `fail`, `gate`), `FixedClock`.
- Produces: `CachingRealtimeFeed(inner: RealtimeFeed, clock: Clock, ttl: timedelta, max_stale: timedelta, fetch_timeout: timedelta)`. Plan 5's Task 16 constructs it.
- Per feed, the entry keeps: the last good fetch (snapshot and fetch time), the time of the last attempt, the refresh task in flight or `None`, and the error from the last failed refresh or `None`. The `asyncio.Lock` is removed. Rules, in order:
  1. A snapshot fetched less than `ttl` ago is fresh: return it.
  2. A refresh task is in flight: wait on it.
  3. The last attempt is `None` or at least `ttl` old: stamp the attempt time, start a refresh task, wait on it.
  4. Otherwise do not fetch.
  - Waiting is `await asyncio.shield(task)`. A canceled caller stops waiting; the task runs on.
  - The task calls the inner feed under `asyncio.timeout(fetch_timeout.total_seconds())`. Success stores the snapshot with the attempt time as its fetch time and clears the stored error. `Unavailable` or `TimeoutError` is stored as the last error; the task itself does not raise for these. Any other exception is stored as the last error too, then leaves the task and reaches every caller waiting on it.
  - After a wait that did not produce a fresh snapshot, and in rule 4: return the last good snapshot if it was fetched less than `max_stale` ago, otherwise raise `Unavailable("Live train data is not available right now.")` with the stored error as its `__cause__`.
  - Every returned snapshot still passes the existing stamp-age check (`_usable`).
  - The entry drops its reference to the task when the task finishes. The task's exception is always retrieved, even when no caller is left waiting.

- [ ] **Step 1: Change the tests.** `make(feed, clock, fetch_timeout=timedelta(seconds=5))` passes the new argument. Delete `test_canceled_fetch_counts_toward_the_polling_limit`. Give the test file's `_BrokenFeed` an optional `gate` like `InMemoryFeed`'s. Every other existing test stays unchanged and must still pass. Add:

```python
async def test_canceled_caller_does_not_stop_the_fetch():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event(); cache = make(feed, clock)
    first = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); first.cancel()
    with pytest.raises(asyncio.CancelledError): await first
    feed.gate.set(); clock.advance(5)
    assert (await cache.alerts()).stamp.name == "alerts" and feed.calls["alerts"] == 1

async def test_other_waiters_survive_a_canceled_caller():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event(); cache = make(feed, clock)
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(5)]
    await asyncio.sleep(0); tasks[0].cancel(); feed.gate.set()
    results = await asyncio.gather(*tasks[1:])
    assert len(results) == 4 and feed.calls["alerts"] == 1

async def test_fetch_past_the_deadline_is_a_failed_refresh():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event()   # never set
    cache = make(feed, clock, fetch_timeout=timedelta(milliseconds=10))
    for _ in range(2):
        with pytest.raises(Unavailable): await cache.alerts()
    assert feed.calls["alerts"] == 1

async def test_deadline_failure_serves_last_good():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock, fetch_timeout=timedelta(milliseconds=10))
    first = await cache.trip_updates(); clock.advance(30); feed.gate = asyncio.Event()
    assert await cache.trip_updates() is first and feed.calls["trip_updates"] == 2

async def test_unavailable_carries_the_inner_error_as_its_cause():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable) as e: await make(feed, FixedClock()).alerts()
    assert str(e.value) == "Live train data is not available right now."
    assert isinstance(e.value.__cause__, Unavailable) and str(e.value.__cause__) == "The alerts feed is unavailable."

async def test_unexpected_error_reaches_every_waiter():
    feed = _BrokenFeed(); feed.gate = asyncio.Event(); cache = make(feed, FixedClock())
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(5)]
    await asyncio.sleep(0); feed.gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(r, RuntimeError) for r in results) and feed.calls == 1

async def test_refresh_in_flight_past_the_ttl_is_joined_not_doubled():      # Review Focus 2
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event()
    cache = make(feed, clock, fetch_timeout=timedelta(seconds=60))
    first = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); clock.advance(31)
    second = asyncio.create_task(cache.alerts()); await asyncio.sleep(0); feed.gate.set()
    await asyncio.gather(first, second); assert feed.calls["alerts"] == 1
```

  `test_unexpected_error_with_no_waiter_left_is_retrieved` (Review Focus 1): install a loop exception handler that records its calls; start one caller on a gated `_BrokenFeed`, cancel it, set the gate, let the task finish, run `gc.collect()`. Assert the handler was never called, and that a second call 5 seconds later raises `Unavailable` with `feed.calls == 1`.

- [ ] **Step 2: Run** `uv run pytest tests/adapters/test_caching_feed.py -v`. Expected: FAIL, `make` passes an unknown argument.
- [ ] **Step 3: Implement** the rules above in `_get`. Keep one private method for all three feeds and the one-line public methods.
- [ ] **Step 4: Run** `uv run pytest -v`. Expected: all PASS, no warnings.
- [ ] **Step 5: Update `docs/design.md` section 6.** Rewrite "One refresh at a time" (a shared refresh task per feed; callers wait through a shield, so a canceled caller does not stop the fetch or cost other riders live data). Rewrite "Upstream timeout" (a total deadline on the refresh, default 5 seconds, in addition to the client's per-phase timeout). Add two bullets: a snapshot whose own timestamp is at least the maximum age old is never served, even when just fetched; and a known limit, that an instance clock more than the maximum age ahead of the feed's clock would refuse live data, with no allowance because one would weaken the age check.
- [ ] **Step 6: Commit:** `feat: refresh realtime feeds in a shielded task with a deadline`.

---

### Task 18: Entity-level decoding and a capped response body

**Files:**
- Modify: `src/commuter_mcp/adapters/protobuf_feed.py`
- Modify: `tests/adapters/test_protobuf_feed.py`
- Modify: `docs/design.md` (section 8, "Failure behavior")

**Interfaces:**
- Consumes: nothing new.
- Produces: the same public names and signatures as today. Behavior changes:
  - **Malformed entity.** An entity that raises `ValueError`, `OverflowError` or `OSError` while being read is skipped; the others are returned. The feed is `Unavailable("The live feed returned unreadable data.")` when the bytes do not decode, the header timestamp is missing or out of range, or at least one entity of the feed's kind was malformed and none was read successfully.
  - **Not malformed:** an entity of another kind, an entity with no train number, and a deleted entity are skipped without counting toward that rule. A feed left with nothing is an empty snapshot.
  - **Deleted.** An entity with `is_deleted` true is skipped, in all three decoders.
  - **Alert language.** For `header_text`, `description_text` and `url`, pick the first translation whose `language`, lowercased, is `en` or starts with `en-`; otherwise the first with an empty `language`; otherwise the first. No translations: `""` for text and `None` for the URL, as today.
  - **Size cap.** `_MAX_BODY_BYTES = 10 * 1024 * 1024`. `_get` checks the status first, then reads the body with `client.stream("GET", ...)` and `aiter_bytes()`. More than `_MAX_BODY_BYTES` raises `Unavailable("The live feed returned unreadable data.")` without reading the rest. An `httpx.HTTPError` at any point, including mid-body, raises `Unavailable("The live feed could not be reached.")`.

- [ ] **Step 1: Write the failing tests.** `test_bad_start_date_is_unavailable` and `test_out_of_range_timestamp_is_unavailable` stay as they are: each has only malformed entities, so the feed is still `Unavailable`. Add `trip(m, number, start_date="20270310")`, a helper that adds a RED trip update with that vehicle label and start date. Add:

```python
def test_one_malformed_trip_update_is_skipped_and_the_rest_kept():
    m = message(); trip(m, "101", start_date="not-a-date"); trip(m, "103")
    assert [u.train_number for u in decode_trip_updates(m.SerializeToString(), TZ).items] == ["103"]

def test_one_malformed_position_is_skipped_and_the_rest_kept():
    m = message(); vehicle_entity(m, timestamp=2**62); vehicle_entity(m, timestamp=1_804_000_100)
    assert len(decode_vehicle_positions(m.SerializeToString(), TZ).items) == 1

def test_feed_with_only_malformed_entities_is_unavailable():
    m = message(); trip(m, "101", start_date="x"); trip(m, "103", start_date="y"); m.entity.add(id="a").alert.SetInParent()
    with pytest.raises(Unavailable): decode_trip_updates(m.SerializeToString(), TZ)

def test_deleted_entities_are_skipped():                                     # Review Focus 3
    m = message(); trip(m, "101"); m.entity[0].is_deleted = True
    assert decode_trip_updates(m.SerializeToString(), TZ).items == ()

@pytest.mark.parametrize("translations, expected", [
    ([("es", "Obras"), ("en-US", "Track work")], "Track work"),
    ([("es", "Obras"), ("", "Track work")], "Track work"),
    ([("es", "Obras"), ("fr", "Travaux")], "Obras"),
    ([("EN", "Track work"), ("en", "Other")], "Track work"),
])
def test_alert_text_prefers_english(translations, expected): ...
    # one alert whose header_text, description_text and url carry these translations;
    # assert header, description and url all equal `expected`

async def test_body_at_the_cap_is_accepted_and_one_byte_more_is_not(monkeypatch):   # Review Focus 4
    ...  # monkeypatch protobuf_feed._MAX_BODY_BYTES to len(body) for a valid alerts message: decodes.
         # Then to len(body) - 1: raises Unavailable, message "The live feed returned unreadable data."

async def test_connection_dropped_mid_body_is_unavailable():                 # Review Focus 5
    ...  # the handler returns a 200 whose body stream yields one chunk, then raises httpx.ReadError
         # assert Unavailable with "The live feed could not be reached."; no token or host in the message
```

  Also add the `is_deleted` case for a position and an alert to `test_deleted_entities_are_skipped`, by parametrizing over the three decoders.

- [ ] **Step 2: Run** `uv run pytest tests/adapters/test_protobuf_feed.py -v`. Expected: the new tests FAIL; the existing ones pass.
- [ ] **Step 3: Implement.** Catch the per-entity errors in one shared place, not in each of the three readers. Replace `_first_text` with the language rule.
- [ ] **Step 4: Run** `uv run pytest -v`. Expected: all PASS, no warnings.
- [ ] **Step 5: Update `docs/design.md` section 8.** Add a row: "A realtime feed has entities that cannot be read" with the behavior "Skip them and use the rest. If none of that feed's entities can be read, treat the feed as unavailable". In section 5, add to the decoder bullet that alert text prefers an English translation and that deleted entities are ignored.
- [ ] **Step 6: Commit:** `feat: skip unreadable feed entities and cap the response body`.

---

### Task 19: Give the deferred items a home in plans 4 and 5

Documentation only. No code and no tests.

**Files:**
- Modify: `docs/plans/2026-12-11-commuter-mcp-4-services.md` (Task 12)
- Modify: `docs/plans/2026-12-11-commuter-mcp-5-tools-and-server.md` (Task 16)
- Modify: `docs/plans/2026-12-11-commuter-mcp-0-overview.md` (the plans table)

- [ ] **Step 1: Plan 4, Task 12, alert active periods.** Add to **Files**: modify `src/commuter_mcp/domain/model.py`, `src/commuter_mcp/adapters/protobuf_feed.py`, and their tests. Add to **Interfaces**:
  - `Alert` gains a last field `active_periods: tuple[tuple[datetime | None, datetime | None], ...] = ()`, each pair a start and an end, timezone-aware, `None` for an open side.
  - `decode_alerts` fills it from `active_period`, with a `start` or `end` of zero as `None`.
  - The constructor becomes `LineStatusService(schedule, feed, clock)`.
  - `line_status` leaves out an alert that is not in effect at `clock.now()`. An alert with no periods is always in effect; otherwise it is in effect when any period has `start <= now < end`, an open side always matching.
  - Add test names to Step 1: `test_line_status_leaves_out_an_ended_alert`, `test_line_status_leaves_out_an_alert_not_yet_started`, `test_alert_with_no_periods_is_always_listed`, and, in the decoder's test file, `test_alert_active_periods_are_read`.
- [ ] **Step 2: Plan 5, Task 16, wiring.** In the `create_app` bullet, change the cache construction to `CachingRealtimeFeed(inner, clock, ttl, max_stale, fetch_timeout)`, with `fetch_timeout` from `settings.upstream_timeout_seconds`, and say the `httpx` client keeps the same value as its per-phase timeout. In the `build_server` bullet, note that `LineStatusService` takes the clock.
- [ ] **Step 3: Plan 5, Task 16, logging.** Add a bullet and matching test names:
  - `create_app` configures logging once at `INFO`, and sets the `httpx` logger to `WARNING` so request URLs are not logged.
  - `protobuf_feed.py` logs a warning for a non-200 response, naming the feed and the status code, never the URL or the token (`test_bad_status_is_logged_without_the_url_or_token`, using `caplog`).
  - `protobuf_feed.py` logs a warning with the count when it skips unreadable entities (`test_skipped_entities_are_logged_with_a_count`).
  - `caching_feed.py` logs a warning when a refresh fails, with the stored error's message (`test_failed_refresh_is_logged`).
- [ ] **Step 4: Plan 5, Task 16, Step 5, real-feed checks.** Add two things to look for while running against the real feeds, each built only if seen, as Step 6 already describes:
  - Stop updates that carry a `delay` and no `time`. If seen: `StopUpdate` gains `delay: timedelta | None`, and the departures service applies it to the scheduled time.
  - Trips with an empty `start_date`. If seen: `TripUpdate.service_date` becomes `date | None`, and the departures service matches such an update against the service days in progress.
- [ ] **Step 5: Overview.** Add a row to the plans table: Plan 3b, this file, "Realtime Hardening", tasks 17, 18, 19, 3 commits, needs Plan 3.
- [ ] **Step 6: Commit:** `docs: carry the plan 3 review items into plans 4 and 5`.
