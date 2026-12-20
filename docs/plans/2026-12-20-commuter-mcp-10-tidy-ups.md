# Commuter MCP, Plan 10: Tidy-ups

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Clear the items the plan 9 reviews deferred. The unusual-trips log becomes safe, `check_live` keeps its one-line error promise, the dry run shows the real label, and the stray backup branch is deleted.

**Architecture:** Task 38 is all in the server and its tests. Task 39 is all in the deploy scripts and their tests. The branch deletion is the last step, done in the main session.

**Tech Stack:** Python 3.13, pytest with pytest-asyncio, `gtfs-realtime-bindings`, bash.

**Spec:** `docs/specs/2026-12-20-tidy-ups-design.md`, approved December 20, 2026.

**Needs:** Plans 1 to 9.

**Tasks:** 38, 39. Task numbers run across all plans.

## Global Constraints

- American spelling in code, comments, docs and commit messages.
- The upstream agency's name never appears under `src/` or `scripts/`, and no script contains a line name or line ID. Test data is synthetic.
- Write each test before the code it covers. No test touches the network, and no test sleeps.
- pytest runs with `filterwarnings = ["error"]`; output must be clean.
- No check, script output or log line prints a reply body, a feed URL or the feed key. No script runs with `set -x`.
- Shell scripts keep `set -euo pipefail` and stay clean under `bash -n`.
- `check_live` prints exactly one line to stderr for each failure.
- No message wording changes beyond those the spec lists.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A train label with a newline, a tab, or 200 characters. Expected: one log record on one line, with `?` in place of the control characters and the label cut to 20 characters. Task 38.
2. A hook that raises something other than `ValueError`, such as `KeyError`. Expected: decoding returns the same snapshot as without the hook, with one WARNING. Task 38.
3. curl writes its own message to stderr and fails. Expected: only the script's line reaches stderr, and it includes the exit code. Task 39.
4. `LIVE_FEED_RETRY_SECONDS` set to `abc`, `-1`, `1.5` or the empty string. Expected: one stderr line, no request sent, no temporary file left. The default of 60 applies only when the variable is unset. Task 39.
5. The dry run on a 64-character commit ID. Expected: `commit label:` shows the first 40 characters. Task 39.

---

### Task 38: Safer unusual-trips logging, and tidier tests

**Files:**
- Modify: `src/commuter_mcp/adapters/protobuf_feed.py` (`_decode`, `_log_unusual_trips`)
- Test: `tests/adapters/test_protobuf_feed.py`, `tests/adapters/test_caching_feed.py`, `tests/services/test_next_trains.py`

**Interfaces:**
- Produces: `_log_safe(number: str) -> str` in `protobuf_feed.py`. It replaces each non-printable character (`not ch.isprintable()`) with `?` and keeps the first 20 characters.

- [ ] **Step 1: Write the failing tests**
  - `test_unusual_trip_labels_are_made_safe` in `test_protobuf_feed.py`: canceled trips whose vehicle labels are `"10\n1"` and `"9" * 200`. There is one record, `"\n"` is not in its message, `10?1` is in it, and the longest run of `9`s is 20.
  - `test_unusual_trips_without_numbers_omit_the_trains_clause`: only a deleted entity with no `trip_update` gives one record that contains `deleted=1` and not `trains`.
  - `test_a_failing_inspect_hook_does_not_change_decoding`: call `_decode` directly with a hook that raises `KeyError`. The snapshot equals the one from decoding with no hook, and there is one WARNING from this module whose message contains `KeyError`.
  - In `test_caching_feed.py`, `test_stale_last_good_rejection_is_logged` also asserts `"300"` is in the record's message.
  - In `test_next_trains.py`:
    - `test_departure_with_a_stop_update_but_no_times_is_scheduled` builds `TripUpdate` and `StopUpdate` with named arguments.
    - `test_departure_with_a_live_time_is_running` picks the departure with `train_number == "101"` and `service_date == NOW.date()`.

- [ ] **Step 2: Run them and see the new ones fail**

Run: `uv run pytest tests/adapters tests/services/test_next_trains.py -q`
Expected: the three new protobuf tests and the `"300"` assertion FAIL. The two readability edits pass.

- [ ] **Step 3: Implement**
  - Add `_log_safe` and apply it to each train number before it is collected.
  - Leave out `; trains …` when the list is empty.
  - In `_decode`, run `inspect(message)` inside `try`/`except Exception`, and log a WARNING: `The unusual-trips check failed: %s` with `type(error).__name__`.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/commuter_mcp/adapters/protobuf_feed.py tests
git commit -m "fix: keep the unusual-trips log safe and out of the way of decoding"
```

---

### Task 39: Deploy script tidy-ups

**Files:**
- Modify: `scripts/deploy-lib.sh` (`post_mcp`, `check_live`)
- Modify: `scripts/deploy_steps.py` (new `commit-label` subcommand)
- Modify: `scripts/deploy.sh` (the `commit label:` line)
- Modify: `scripts/setup-gcp.sh` (the cleanup-policy comment only)
- Test: `tests/test_deploy_lib.py`, `tests/test_deploy_steps.py`, `tests/test_deploy_files.py` or the existing dry-run test, wherever `deploy.sh` output is already tested

**Interfaces:**
- Consumes: `commit_label(commit: str) -> str` in `deploy_steps.py` (existing).
- Produces: the subcommand `deploy_steps.py commit-label --commit SHA`, which prints `commit_label(SHA)`.

- [ ] **Step 1: Write the failing tests**
  - In `test_deploy_lib.py`, make the fake `curl` write `curl: (7) Failed to connect` to stderr when `FAKE_CURL_FAIL` is set. The existing failure case then also asserts stderr has exactly one line and contains `curl exit 28`. The fake exits 28, so use whatever code the fake uses.
  - In `test_deploy_lib.py`, add a parametrized `test_check_live_rejects_a_bad_retry_wait` with `LIVE_FEED_RETRY_SECONDS` set to `abc`, `-1`, `1.5` and `""`. Each exits 1 with one stderr line containing `LIVE_FEED_RETRY_SECONDS must be a whole number of seconds.`, and the fake curl log shows no request.
  - In `test_deploy_lib.py`, add `test_check_live_leaves_no_temp_file`: point `TMPDIR` at an empty folder. After one passing run and one failing run (`FAKE_STATUS=403`), the folder is still empty.
  - In `test_deploy_steps.py`, add `test_cli_commit_label`: `commit-label --commit` with a 64-character ID prints its first 40 characters.
  - Add `test_dry_run_prints_the_real_commit_label`: `scripts/deploy.sh` prints `commit label:` from the `commit-label` subcommand, not the raw `${COMMIT}`. Use a static check if no test runs `deploy.sh` yet; the existing deploy-file tests read scripts as text.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_deploy_lib.py tests/test_deploy_steps.py tests/test_deploy_files.py -q`
Expected: the new tests FAIL.

- [ ] **Step 3: Implement**
  - `post_mcp`: add `2>/dev/null` to the curl call, keep `-sS`, capture curl's exit code, and print the spec's message with `curl exit N`.
  - `check_live`:
    - Before `mktemp`, reject `LIVE_FEED_RETRY_SECONDS` when it is set and does not match `^[0-9]+$`. An empty value is set, so it fails too. Only an unset variable gets the default of 60.
    - Keep one cleanup path for the temporary file. Either wrap the body in a helper that runs between `mktemp` and one `rm -f`, or use a small failure helper.
  - `deploy_steps.py`: add the `commit-label` subcommand.
  - `deploy.sh`: print `commit label: $(uv run python scripts/deploy_steps.py commit-label --commit "$COMMIT")`. If `COMMIT` is `unreleased`, `commit_label` returns it unchanged, so nothing special is needed.
  - `setup-gcp.sh`: re-wrap the three cleanup-policy comment lines to the width of the surrounding comments, keeping the same words.

- [ ] **Step 4: Run the full suite and the syntax checks**

Run: `uv run pytest -q && bash -n scripts/deploy-lib.sh scripts/deploy.sh scripts/ci-deploy.sh scripts/setup-gcp.sh`
Expected: all pass, and `bash -n` prints nothing.

- [ ] **Step 5: Check against the live service** (read-only; main session)

Run: `bash -c 'set -euo pipefail; source scripts/deploy-lib.sh; check_live commuter-mcp-767275750117.us-central1.run.app'`
Expected: `Live check: … lists 5 tools, and the alerts feed answered.`

Then run `scripts/deploy.sh --dry-run`. Expected: `commit label:` shows 40 characters, and the guard says it would stop, because this runs on a branch.

- [ ] **Step 6: Commit**

```bash
git add scripts tests
git commit -m "fix: one error line from check_live, and the real label in the dry run"
```

---

### Finish (main session)

- [ ] **Whole-branch review:** one reviewer on the most capable model reads the branch diff against this plan and the spec. Fix what it finds in one pass.
- [ ] **PR:** push and open the PR when Carol chooses it. The Test workflow must pass. After she merges, check that the push deploy succeeds and its log shows the `Live check:` line.
- [ ] **Delete the backup branch:** run `git branch -D backup-before-rewrite`, which is local only. First confirm once more that `git diff backup-before-rewrite 52cc812` is empty.
