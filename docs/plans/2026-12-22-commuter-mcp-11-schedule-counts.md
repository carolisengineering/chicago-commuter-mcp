# Commuter MCP, Plan 11: Schedule Counts on the Service

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** GitHub deploys stop downloading the live image from Artifact Registry. The previous schedule's station and departure counts come from two Cloud Run labels instead, so the registry's internet transfer charge goes to zero.

**Architecture:** Task 40 teaches the schedule build to take the previous counts on its command line. Task 41 writes the counts as labels, reads them back in `ci-deploy.sh`, keeps the image download only as a fallback, and updates the docs.

**Tech Stack:** Python 3.13, pytest, httpx, bash.

**Spec:** `docs/specs/2026-12-22-schedule-counts-design.md`, approved December 22, 2026.

**Needs:** Plans 1 to 10.

**Tasks:** 40, 41. Task numbers run across all plans.

## Global Constraints

- American spelling in code, comments, docs and commit messages.
- The upstream agency's name never appears under `src/` or `scripts/`, and no script contains a line name or line ID. Test data is synthetic.
- Write each test before the code it covers. No test touches the network, and no test sleeps.
- pytest runs with `filterwarnings = ["error"]`; output must be clean.
- No script prints `service.json`, a reply body, a feed URL or the feed key. No script runs with `set -x`.
- Shell scripts keep `set -euo pipefail` and stay clean under `bash -n`.
- The sharp-drop thresholds and messages do not change (`MIN_SHARE_OF_PREVIOUS = 0.8`, `The schedule has N departures, down from M.`).
- Label names: `schedule-stations`, `schedule-departures`. Fallback line, exactly: `The service has no schedule-count labels; reading the previous schedule from the live image.`
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. Labels that are present but not usable: `abc`, `0`, `-5`, the empty string, full-width digits such as `１２`, or only one of the two labels. Expected: `previous-counts` prints nothing, and the deploy falls back to the image download. The sharp-drop check is never skipped. Task 41.
2. `service.json` whose `metadata.labels` is `null`, or which has no `metadata`. Expected: `previous-counts` prints nothing and exits 0. Task 41.
3. `--previous-stations` given without `--previous-departures` (or the reverse), or a value of `0`. Expected: exit code 2 before anything is downloaded. Task 40.
4. `--accept-smaller` together with the counts. Expected: the note shows the given counts as the "was" values. Task 40.
5. The counts path in `ci-deploy.sh`. Expected: no `docker pull`, `docker create`, `docker cp` or `docker rm` at all. The image push still runs. Task 41.

---

### Task 40: The build takes the previous counts

**Files:**
- Modify: `src/commuter_mcp/schedule/build.py`
- Test: `tests/schedule/test_build.py`

**Interfaces:**
- Produces: `ScheduleCounts`, a frozen dataclass with `stations: int` and `departures: int`, in `build.py`.
- Produces: `install_schedule(zip_path, published_at, out_path, today, accept_smaller=False, previous: ScheduleCounts | None = None) -> BuildSummary`. When `previous` is given and `accept_smaller` is false, the sharp-drop check compares against `previous` instead of the file at `out_path`.
- Produces: the CLI flags `--previous-stations N` and `--previous-departures N` on `python -m commuter_mcp.schedule.build`. Both are whole numbers greater than 0 and must be given together.
- `check_schedule` and `skipped_comparison_note` accept a `ScheduleCounts` wherever they accept a previous `BuildSummary`. They read only `stations` and `departures`.

- [ ] **Step 1: Write the failing tests** in `tests/schedule/test_build.py`:
  - `test_install_compares_with_the_given_counts_instead_of_the_file`: install `gtfs_zip` at `out`, then install `gtfs_zip` again with `previous=ScheduleCounts(stations=1000, departures=1000)`. It raises `ScheduleRejected` matching `down from 1000`, and `_departures(out) == 21`.
  - `test_install_with_counts_needs_no_existing_file`: with no file at `out`, install `gtfs_zip` with `previous=ScheduleCounts(stations=1, departures=1)`. It succeeds.
  - `test_accept_smaller_ignores_the_given_counts`: install `tiny_zip` with `previous=ScheduleCounts(1000, 1000)` and `accept_smaller=True`. It succeeds.
  - `test_skipped_note_shows_the_given_counts`: `skipped_comparison_note(GOOD, ScheduleCounts(stations=7, departures=9))` contains `(was 7)` and `(was 9)`.
  - `test_main_rejects_partial_or_non_positive_counts`, parametrized over `["--previous-stations", "5"]`, `["--previous-departures", "5"]`, `["--previous-stations", "0", "--previous-departures", "5"]` and `["--previous-stations", "-1", "--previous-departures", "5"]`: `main(["--out", str(path), *extra])` raises `SystemExit` with code 2. Clear the `ENV_NAMES` variables first, as the existing `main` test does, so a pass cannot come from the missing-settings path. That path returns 2 and does not raise.
  - `test_main_passes_the_counts_to_install`: set `SCHEDULE_ZIP_URL` and `SCHEDULE_PUBLISHED_URL` with monkeypatch, and replace `build.httpx.Client` with a factory that returns a real `httpx.Client(transport=httpx.MockTransport(...))`. The transport answers the published URL with `PUBLISHED_TEXT`-style text and the zip URL with the bytes of `gtfs_zip`. Replace `build.install_schedule` with a recorder that returns a `BuildSummary`. `main([... "--previous-stations", "120", "--previous-departures", "3400"])` returns 0, and the recorder got `previous=ScheduleCounts(120, 3400)`. Use `monkeypatch.chdir(tmp_path)` so no `.env` is read.
  - `test_main_note_uses_the_given_counts_with_accept_smaller`: the same setup with `--accept-smaller` and the counts. The printed note contains `(was 120)` and `(was 3400)`.

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/schedule/test_build.py -q`
Expected: the new tests fail, either because `ScheduleCounts` cannot be imported or because the flags are unknown. The existing tests are unchanged.

- [ ] **Step 3: Implement.** Add `ScheduleCounts`, the `previous` parameter, and the two flags. Give the flags an argparse `type` that rejects values that are not whole numbers greater than 0. Check that the flags are given together with `parser.error(...)`, so the exit code is 2. In `main`, build `ScheduleCounts` from the flags. Pass it to `install_schedule`, and use it for the `--accept-smaller` note instead of `_existing_summary(args.out)`. Without the flags, the behavior is exactly as today.

- [ ] **Step 4: Run the tests and watch them pass**

Run: `uv run pytest -q`
Expected: all pass, with no warnings.

- [ ] **Step 5: Commit**

```bash
git add src/commuter_mcp/schedule/build.py tests/schedule/test_build.py
git commit -m "feat: let the schedule build compare with counts given on its command line"
```

---

### Task 41: Labels carry the counts; deploys stop downloading the image

**Files:**
- Modify: `scripts/deploy_steps.py` (`schedule_labels`, new `previous_counts`, new `previous-counts` subcommand, usage docstring)
- Modify: `scripts/ci-deploy.sh` (step 3)
- Modify: `docs/deploy.md` (the labels paragraph, the "previous build" paragraph, the troubleshooting list), `docs/design.md` §9 ("Previous build")
- Test: `tests/test_deploy_steps.py`, `tests/test_ci_deploy.py`

**Interfaces:**
- Consumes: the build flags `--previous-stations N --previous-departures N` (Task 40).
- Produces: `schedule_labels(schedule_db, commit)` returns `schedule-published=<label>,schedule-stations=<S>,schedule-departures=<D>,commit=<commit label>`. S and D are `COUNT(*)` of the file's `stations` and `departures` tables.
- Produces: `previous_counts(labels: Mapping[str, str]) -> tuple[int, int] | None`. It returns the pair only when both labels fully match `[0-9]+` (ASCII digits only) and are greater than 0. Otherwise it returns None.
- Produces: `deploy_steps.py previous-counts --service-json PATH`, which prints `S D` and a newline, or nothing. It always exits 0 for a readable JSON file. Labels are read the way `decide` reads them (`metadata.labels`, where a null or missing value means none).

- [ ] **Step 1: Write the failing tests**
  - `tests/test_deploy_steps.py`:
    - Update `test_schedule_labels_read_the_file` and `test_labels_subcommand_prints_the_labels` to the new four-label string. Count S and D from `schedule_db` with sqlite in the test.
    - Add `test_previous_counts`, parametrized: `{"schedule-stations": "120", "schedule-departures": "3400"}` gives `(120, 3400)`. Each of these gives None: one label missing, `"abc"`, `"0"`, `"-5"`, `""`, `"１２"`, and `{}`.
    - Add subcommand tests: a service JSON with both labels prints `120 3400\n`. One with `"metadata": {"labels": null}`, and one with no `metadata`, each print `""` and return 0.
  - `tests/test_ci_deploy.py`:
    - The fake `uv` gets a `*previous-counts*) echo "$FAKE_COUNTS" ;;` case, placed before the other cases. `FAKE_COUNTS` defaults to empty, so the existing tests keep the fallback path.
    - `test_counts_from_labels_skip_the_image_download`: with `FAKE_COUNTS="120 3400"`, the run succeeds. The log contains `--previous-stations 120 --previous-departures 3400` and none of `docker pull`, `docker create`, `docker cp`, `docker rm`. The image push still happens (`buildx` in the log). The fallback line is not in stdout.
    - `test_missing_counts_fall_back_to_the_image`: with the default empty counts, stdout contains the fallback line exactly, the log contains `docker pull`, and the log does not contain `--previous-stations`.
    - `test_counts_and_accept_smaller_both_reach_the_build`: with `GITHUB_EVENT_NAME=workflow_dispatch`, `ACCEPT_SMALLER=true` and `FAKE_COUNTS="120 3400"`, both `--accept-smaller` and `--previous-stations 120` are in the log.

- [ ] **Step 2: Run the tests and watch them fail**

Run: `uv run pytest tests/test_deploy_steps.py tests/test_ci_deploy.py -q`
Expected: the new and updated tests fail. The other tests still pass.

- [ ] **Step 3: Implement `schedule_labels`, `previous_counts` and the subcommand** in `scripts/deploy_steps.py`, and add the subcommand to the usage docstring.

- [ ] **Step 4: Change `scripts/ci-deploy.sh` step 3.** Run `previous-counts` on `${WORK_DIR}/service.json`. When it prints counts, add both flags to `BUILD_ARGS` and do not touch docker. When it prints nothing, print the fallback line to stdout, then run today's pull, create and copy code unchanged, with the same failure message. Update the step's comment to say why: internet transfer from the registry is billed.

- [ ] **Step 5: Update the docs.**
  - `docs/deploy.md`: the labels paragraph lists all four labels.
  - `docs/deploy.md`: the "previous build" paragraph says the counts come from the `schedule-stations` and `schedule-departures` labels. The image download happens only when they are missing, which is the first deploy after this change or after a deploy by other means. The pull-failure message applies only then.
  - `docs/deploy.md`: the troubleshooting list notes the same about the pull-failure message.
  - `docs/design.md` §9 "Previous build": says the same in one or two sentences.

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q && bash -n scripts/ci-deploy.sh`
Expected: all pass, with no warnings.

- [ ] **Step 7: Commit**

```bash
git add scripts/deploy_steps.py scripts/ci-deploy.sh docs/deploy.md docs/design.md tests/test_deploy_steps.py tests/test_ci_deploy.py
git commit -m "feat: read the previous schedule counts from service labels instead of the live image"
```
