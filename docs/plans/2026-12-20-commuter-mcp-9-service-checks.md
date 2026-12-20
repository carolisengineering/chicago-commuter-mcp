# Commuter MCP, Plan 9: Service Checks

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Check the live service and one live feed on every timer run, give departures with no live time a `scheduled` status, keep 4 images, and log unusual trips and stale feeds.

**Architecture:** The status change is in the domain model and the departures service (Task 34). The two log lines go in the two realtime adapters (Task 35). The feed check extends `check_live` in `scripts/deploy-lib.sh`, with reply parsing in `scripts/deploy_steps.py`, and the timer's "nothing to deploy" path calls it (Task 36). The cleanup policy change and the live steps that need Carol's approval come last (Task 37).

**Tech Stack:** Python 3.13, pytest with pytest-asyncio, `gtfs-realtime-bindings`, bash, GitHub Actions, gcloud.

**Spec:** `docs/specs/2026-12-20-service-checks-design.md`, approved December 20, 2026. `docs/design.md` is the project spec; `docs/specs/2026-12-18-deploy-automation-design.md` is plan 8's.

**Needs:** Plans 1 to 8.

**Tasks:** 34, 35, 36, 37. Task numbers run across all plans.

## Global Constraints

- American spelling in code, comments, docs and commit messages.
- The upstream agency's name never appears under `src/` or `scripts/`, and no script contains a line name or line ID. Test data is synthetic: never use real line names or IDs in tests.
- Write each test before the code it covers. No test touches the network, and no test sleeps.
- pytest runs with `filterwarnings = ["error"]`; output must be clean.
- No check, script output or log line prints a reply body, a feed URL or the feed key. No script runs with `set -x`.
- Shell scripts keep `set -euo pipefail` and stay clean under `bash -n`. No `${{ }}` inside workflow `run:` blocks.
- `check_live` prints exactly one line to stderr for each failure, as now.
- Only the main session runs gcloud, gh mutations, or `scripts/setup-gcp.sh` or `scripts/deploy.sh` for real (Task 37), and only after Carol approves each step.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. The live feed answers "unavailable" once and then works (a blip). Expected: the check waits, tries once more, and passes; stderr stays empty. Task 36.
2. A line ID in the server's reply that would break the JSON of the next request (a quote or backslash). Expected: the check fails with "could not read", and never sends malformed JSON. Task 36.
3. A reply sent as server-sent events instead of plain JSON. Expected: the parsers read the last `data:` line, as `tool_count` already does. Task 36.
4. A departure whose stop update says `NO_DATA`, or has no arrival or departure time. Expected: status `scheduled`, never `running`. Task 34.
5. A trip updates feed with more than 5 unusual trips. Expected: one log line with the full counts and only 5 train numbers. Task 35.

---

### Task 34: A `scheduled` status for departures with no live time

**Files:**
- Modify: `src/commuter_mcp/domain/model.py` (`DepartureStatus`, `Departure.status` default)
- Modify: `src/commuter_mcp/services/departures.py` (`DeparturesService._with_live`)
- Modify: `tests/domain/test_model.py`, `tests/test_doubles.py`, `tests/services/test_next_trains.py`, `tests/services/test_train_status.py`
- Modify: `docs/design.md` (section 4 `Departure` row; section 8 failure table)

**Interfaces:**
- Produces: `DepartureStatus = Literal["scheduled", "running", "canceled", "skipped"]`; `Departure.status` defaults to `"scheduled"`.

- [ ] **Step 1: Change the four existing assertions from `"running"` to `"scheduled"`, and add these tests to `tests/services/test_next_trains.py`**
  - `test_departure_with_a_live_time_is_running`: a trip update with a departure time at the station gives `status == "running"` and a `live` time.
  - `test_departure_with_no_data_stop_is_scheduled`: a stop update marked no-data gives `status == "scheduled"` and `live is None`.
  - `test_departure_with_a_stop_update_but_no_times_is_scheduled`: a stop update with neither arrival nor departure gives `status == "scheduled"`.
  - `test_unavailable_feed_gives_scheduled_departures`: with the feed failing, every departure has `status == "scheduled"`.
  - `test_canceled_and_skipped_are_unchanged`: a canceled trip gives `"canceled"` and a skipped stop gives `"skipped"`. Keep any existing tests that already cover these.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/services tests/domain tests/test_doubles.py -q`
Expected: FAIL on the new and changed assertions.

- [ ] **Step 3: Implement**

Change `DepartureStatus` and the default in `model.py`. In `_with_live`, the line that lays the live time over the departure also sets `status="running"`. No other path sets `running`.

- [ ] **Step 4: Update `docs/design.md`**
  - Section 4, `Departure` row: a status of `scheduled` (no live time), `running` (a live time from the feed), `canceled` or `skipped`.
  - Section 8: the row "Realtime marks a trip canceled or a stop skipped" keeps "Never present it as running". The row for a failed realtime refresh adds that departures have status `scheduled`.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/commuter_mcp/domain/model.py src/commuter_mcp/services/departures.py tests docs/design.md
git commit -m "feat: say scheduled, not running, when a train has no live time"
```

---

### Task 35: Log unusual trips and stale feeds

**Files:**
- Modify: `src/commuter_mcp/adapters/protobuf_feed.py`
- Modify: `src/commuter_mcp/adapters/caching_feed.py` (`_usable` and its callers)
- Test: `tests/adapters/test_protobuf_feed.py`, `tests/adapters/test_caching_feed.py`
- Modify: `docs/design.md` (section 11, the "Logging" item)

**Interfaces:**
- Produces: `_log_unusual_trips(message: pb.FeedMessage) -> None` in `protobuf_feed.py`, called once for each decoded trip updates message, including entities marked deleted. `decode_vehicle_positions` and `decode_alerts` never call it.
- Produces: `CachingRealtimeFeed._usable(name: str, snapshot)` logs before raising.

- [ ] **Step 1: Write the failing tests in `tests/adapters/test_protobuf_feed.py`** (use `message()` and `trip()`, with `caplog.set_level(logging.INFO)`; select records with `r.name == protobuf_feed.__name__`)
  - `test_normal_trip_updates_log_nothing`: two scheduled trips with plain stop updates give no INFO or higher record.
  - `test_unusual_trips_are_logged_once_with_counts`: trip 101 canceled, trip 102 added, trip 103 with one skipped stop, and one entity with `is_deleted = True` for trip 104. Exactly one record, at INFO. Its message contains `canceled=1`, `added=1`, `skipped stops=1`, `deleted=1`, `101`, `102`, `103` and `104`.
  - `test_unusual_trip_log_lists_at_most_five_trains`: 7 canceled trips (201 to 207). One record containing `canceled=7`, with `201` to `205` present and `206` and `207` absent.
  - `test_no_data_stops_are_not_unusual`: a trip whose stops are all no-data logs nothing.
  - `test_other_feeds_never_log_unusual_trips`: decoding vehicle positions and alerts logs no INFO record from this module.

- [ ] **Step 2: Write the failing tests in `tests/adapters/test_caching_feed.py`** (`caplog.set_level(logging.WARNING)`; records with `r.name == caching_feed.__name__`)
  - `test_stale_snapshot_rejection_is_logged`: `InMemoryFeed(at=NOW - timedelta(minutes=40))`. `alerts()` raises `Unavailable`, and a WARNING record names `alerts` and the age `2400`.
  - `test_stale_last_good_rejection_is_logged`: the setup of `test_last_good_past_max_stale_by_its_stamp_is_not_served_on_failure`, plus a WARNING naming `trip_updates`.
  - `test_slightly_old_snapshot_logs_nothing`: a 40-second-old snapshot is served with no WARNING record.

- [ ] **Step 3: Run them and see them fail**

Run: `uv run pytest tests/adapters -q`
Expected: the new tests FAIL.

- [ ] **Step 4: Implement**
  - `_log_unusual_trips`: count each trip-level schedule relationship other than `SCHEDULED` by its lowercase name (`pb.TripDescriptor.ScheduleRelationship.Name`), plus stops marked `SKIPPED` and entities marked deleted. Collect train numbers with `_train_number`, unique and in feed order, and keep the first 5. When every count is zero, log nothing. Otherwise log one INFO line in this form:
    `Unusual trips in the trip_updates feed: canceled=2, skipped stops=1, deleted=1; trains 101, 103, 104`
  - Call it from the trip updates decode, on the parsed message, before entities are read. Pass it into `_decode` as an optional hook so the message is parsed only once.
  - `_usable(name, snapshot)`: before raising, log a WARNING in this form:
    `The %s feed's data is %d seconds old (limit %d); not serving it`
    Pass the feed name from `_get` and `_last_good`.

- [ ] **Step 5: Update `docs/design.md` section 11, "Logging"**: an INFO line when the trip updates feed holds unusual trips, and a WARNING when a feed's data is turned down as too old. Neither line contains a URL or the token.

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add src/commuter_mcp/adapters tests/adapters docs/design.md
git commit -m "feat: log unusual trips and feeds turned down as too old"
```

---

### Task 36: Check a live feed in `check_live`, and on every timer run

**Files:**
- Modify: `scripts/deploy_steps.py`
- Modify: `scripts/deploy-lib.sh` (`check_live`)
- Modify: `scripts/ci-deploy.sh` (the "nothing to deploy" path)
- Test: `tests/test_deploy_steps.py`, `tests/test_deploy_lib.py`, `tests/test_ci_deploy.py`
- Modify: `docs/deploy.md`

**Interfaces:**
- Produces in `deploy_steps.py`:
  - `tool_envelope(body: str) -> dict`: the tool result's envelope from a `tools/call` reply, plain JSON or server-sent events (the last `data:` line), read from `result.content[0].text`. Raises `ValueError` (or `KeyError`, `IndexError`, `json.JSONDecodeError`) on anything else. Share the reply-reading part with `tool_count`.
  - `first_line(envelope: Mapping) -> str`: the first entry of `error.candidates` when `error.kind == "not_found"`. Raises `ValueError` otherwise, or when there are no candidates.
  - `feed_state(envelope: Mapping) -> str`: `"ok"` when `data` is present, `"unavailable"` when `error.kind == "unavailable"`, `"error"` otherwise.
  - Subcommands `first-line` and `feed-state`, which read the reply on stdin and print the result. An unreadable reply exits 1 with one stderr line that never contains the reply.
- Produces in `deploy-lib.sh`: `check_live HOST`, same name and arguments, now also checking the feed. The wait between tries is `${LIVE_FEED_RETRY_SECONDS:-60}`.

- [ ] **Step 1: Write the failing tests in `tests/test_deploy_steps.py`**
  - `test_tool_envelope_reads_json_and_events`: the same envelope as a plain JSON reply and as an event-stream reply with two `data:` lines (the last wins).
  - `test_first_line_takes_the_first_candidate`: `{"error": {"kind": "not_found", "candidates": ["LINE-A", "LINE-B"]}}` gives `"LINE-A"`.
  - `test_first_line_rejects_other_replies`: `{"data": {}}`, `{"error": {"kind": "unavailable", "candidates": []}}` and `{"error": {"kind": "not_found", "candidates": []}}` each raise `ValueError`.
  - `test_feed_state_values`: `{"data": {}}` gives `"ok"`, unavailable gives `"unavailable"`, and not_found gives `"error"`.
  - `test_cli_unreadable_reply_exits_1_without_echoing`: `first-line` and `feed-state` given `SECRET-BODY` on stdin exit 1, and `SECRET-BODY` is not in their output.

- [ ] **Step 2: Write the failing tests in `tests/test_deploy_lib.py`**

Extend the fakes:
- Fake `curl` appends its `-d` payload to `$FAKE_LOG`.
- Fake `uv` answers by subcommand: `count-tools` gives `$FAKE_COUNT`; `first-line` gives `${FAKE_FIRST_LINE-LINE-A}`, or exits 1 when `FAKE_FIRST_LINE_FAIL` is set; `feed-state` gives the next word of `${FAKE_FEED_STATES-ok}` on each call (keep a counter file under `$HOME`).
- `run()` sets `LIVE_FEED_RETRY_SECONDS=0`.

Tests:
- `test_check_live_passes_quietly`: also asserts stdout contains `Live check: https://example.run.app/mcp lists 5 tools, and the alerts feed answered.`, and that the log shows a `line_status` call with `"line":""` followed by one with `"line":"LINE-A"`.
- `test_check_live_retries_a_feed_blip`: `FAKE_FEED_STATES="unavailable ok"` passes, with empty stderr and two `feed-state` calls.
- Add to the parametrized `test_check_live_failures_each_say_why`:
  - `{"FAKE_FEED_STATES": "unavailable unavailable"}` gives `its alerts feed is unavailable (checked twice, 60 seconds apart)`;
  - `{"FAKE_FEED_STATES": "error"}` gives `answered line_status with an error`;
  - `{"FAKE_FIRST_LINE_FAIL": "1"}` gives `could not read the line_status reply`;
  - `{"FAKE_FIRST_LINE": 'BAD"ID'}` gives `could not read the line_status reply`.

  Each still has exactly one stderr line and no `SECRET-BODY`.

- [ ] **Step 3: Write the failing tests in `tests/test_ci_deploy.py`**

In the fake `uv`, `*first-line*` echoes `LINE-A`, and `*feed-state*` echoes `${FAKE_FEED_STATE-ok}`. `run_ci` sets `LIVE_FEED_RETRY_SECONDS=0`.
- `test_unchanged_schedule_event_skips`: also asserts `Live check:` is in stdout, `tools/list` is in the log, and still no `docker`.
- `test_unchanged_schedule_event_fails_when_the_live_feed_is_down`: `FAKE_DECIDE="skip"` with `FAKE_FEED_STATE="unavailable"` exits non-zero with `alerts feed is unavailable` in stderr.

- [ ] **Step 4: Run them and see them fail**

Run: `uv run pytest tests/test_deploy_steps.py tests/test_deploy_lib.py tests/test_ci_deploy.py -q`
Expected: the new tests FAIL.

- [ ] **Step 5: Implement `deploy_steps.py`** per the Interfaces block.

- [ ] **Step 6: Implement `check_live`**

After the tool count passes:
1. POST `{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"line_status","arguments":{"line":""}}}` and get the line ID with `first-line`.
2. Accept the ID only if it matches `^[A-Za-z0-9._ -]+$`.
3. POST the same request with that ID as `line`, and read it with `feed-state`.
4. On `unavailable`, print `Live check: the alerts feed is unavailable; trying again in N seconds.` to stdout, sleep `LIVE_FEED_RETRY_SECONDS`, and try step 3 once more.

Use the same curl flags, timeout and HTTP checks as the `tools/list` call, so a curl failure or a non-200 reply gives the existing messages. Write a shared helper if it keeps the function short.

Exact stderr lines for the new failures:
- `error: could not read the line_status reply of https://HOST/mcp.` (the first call is unreadable, or the ID fails the pattern)
- `error: the live service answered, but its alerts feed is unavailable (checked twice, 60 seconds apart).` (write the configured seconds in place of 60)
- `error: https://HOST/mcp answered line_status with an error other than unavailable.`

On success, print `Live check: https://HOST/mcp lists 5 tools, and the alerts feed answered.`

- [ ] **Step 7: Implement the timer path in `ci-deploy.sh`**: after printing `Schedule and commit unchanged; nothing to deploy.`, run `check_live "$(service_host "$GCP_PROJECT_NUMBER")"` before `exit 0`, so a failed check fails the run.

- [ ] **Step 8: Update `docs/deploy.md`**
  - Timer runs: if both labels match, the run prints "Schedule and commit unchanged; nothing to deploy." and then runs the live check, so a broken service or feed fails the run and GitHub emails within about 4 hours.
  - The live check, wherever it is described: it also asks `line_status` about the first line and expects alerts. It tries once more after 60 seconds if the feed is unavailable.
  - "When a run fails": add the feed message and what it usually means (the upstream feed is down, or the feed key no longer works).
  - Timer timing: GitHub may start timer runs late, or skip one, under load.

- [ ] **Step 9: Run the full suite and the syntax checks**

Run: `uv run pytest -q && bash -n scripts/deploy-lib.sh scripts/ci-deploy.sh scripts/deploy.sh`
Expected: all pass, no output from `bash -n`.

- [ ] **Step 10: Commit**

```bash
git add scripts/deploy_steps.py scripts/deploy-lib.sh scripts/ci-deploy.sh tests docs/deploy.md
git commit -m "feat: check a live feed after every deploy and on every timer run"
```

---

### Task 37: Keep 4 images, then the live steps

**Files:**
- Modify: `scripts/setup-gcp.sh` (header comment, cleanup policy block)
- Modify: `docs/deploy.md` (each "2 newest images")
- Test: `tests/test_deploy_files.py`

Steps 1 to 5 can go to a subagent. Steps 6 to 9 stay in the main session.

- [ ] **Step 1: Write the failing test** `test_cleanup_policy_keeps_four_images` in `tests/test_deploy_files.py`: `scripts/setup-gcp.sh` contains `"keepCount": 4` and `keep-newest-4`, and neither `keepCount": 2` nor `2 newest` appears in `scripts/setup-gcp.sh` or `docs/deploy.md`.

- [ ] **Step 2: Run it and see it fail**

Run: `uv run pytest tests/test_deploy_files.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement**
  - `setup-gcp.sh`: rule `keep-newest-4` with `keepCount: 4`. Step title `Cleanup policy (keep 4 newest images)`. Comments say 4, so the last 3 revisions stay available for rollback.
  - `docs/deploy.md`: 4 images, and the rollback paragraph says so.

- [ ] **Step 4: Run the full suite and `bash -n scripts/setup-gcp.sh`**

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add scripts/setup-gcp.sh docs/deploy.md tests/test_deploy_files.py
git commit -m "feat: keep the 4 newest images for rollback"
```

- [ ] **Step 6 (main session, after Carol approves): apply the policy**

Run `scripts/setup-gcp.sh` from the branch. Expected: the policy step prints "applied", and every other step says it already exists.

Then check the result: `gcloud artifacts repositories list-cleanup-policies commuter-mcp --location us-central1 --project chicago-commuter-mcp` shows `keepCount: 4`.

- [ ] **Step 7 (main session): push and open the PR when Carol chooses it.** The Test workflow must pass.

- [ ] **Step 8 (main session, after Carol merges): watch the push-triggered deploy.**
  - Expected: success, with the log line `Live check: … lists 5 tools, and the alerts feed answered.`
  - A live `next_trains` reply shows `scheduled` for a train with no live time.

- [ ] **Step 9 (main session): check the next timer run.**

Run: `gh run list --workflow deploy.yml --event schedule`
Expected: "Schedule and commit unchanged; nothing to deploy." followed by the `Live check:` line, and success.
