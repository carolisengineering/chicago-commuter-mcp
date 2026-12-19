# Commuter MCP, Plan 8: Deploy Automation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make main what's live: GitHub Actions tests every pull request, deploys every merge to main, and refreshes the schedule on a timer, with no Google key or feed key in GitHub.

**Architecture:** The schedule builder learns a deliberate override (Task 28). Small, tested Python helpers decide labels, whether a timer run deploys, the keep-alive notice and the live check (Task 29). The Mac script and the workflow share one bash library for pushing the image, sending all traffic to it and checking it (Task 30). Then Google sign-in for GitHub (Task 31), the workflows (Task 32), and the first automated runs with the docs (Task 33).

**Tech Stack:** Python 3.13, bash, GitHub Actions, Workload Identity Federation, `gcloud`, Docker buildx, `gh`.

**Spec:** `docs/specs/2026-12-18-deploy-automation-design.md`, approved December 18, 2026. It builds on `docs/specs/2026-12-18-deploy-from-mac-design.md`.

**Needs:** Plan 7 built and deployed: the project, registry, server service account, secret, `Dockerfile`, `scripts/setup-gcp.sh`, `scripts/deploy.sh` and a running `commuter-mcp` service.

**Tasks:** 28 to 33. Task numbers run across all plans.

## Global Constraints

- Everything in plan 7's Global Constraints still holds: the key is never printed or passed on a command line; credentials stay with the main session; ask Carol before each step that creates something billable or visible outside the Mac; the agency's name never appears under `src/` or `scripts/`; never `cat` `.env`.
- **Tasks 31 and 33 stay in the main session.** They touch Google Cloud and GitHub settings.
- **GitHub holds no secrets for this.** Repository variables only: `GCP_PROJECT_ID`, `GCP_PROJECT_NUMBER`, `WIF_PROVIDER` (the provider's full resource name), `DEPLOY_SERVICE_ACCOUNT`, `SCHEDULE_ZIP_URL`, `SCHEDULE_PUBLISHED_URL`.
- Names: pool `github`, provider `github-main`, deploy service account `commuter-mcp-deploy`. Labels `schedule-published` and `commit` (lowercase letters, digits, `_`, `-`; at most 63 characters).
- Provider condition, exactly: `assertion.repository == 'carolisengineering/chicago-commuter-mcp' && assertion.ref == 'refs/heads/main'`.
- Timer: `30 1,5,9,13,17,21 * * *` (UTC). The 09:30 UTC run is the daily one after the 3:00 AM Central publish; the others are every 4 hours.
- Deploy runs share `concurrency: { group: deploy, cancel-in-progress: false }`.
- Third-party actions are pinned to full commit IDs, with the version in a comment.
- American spelling. pytest runs with `filterwarnings = ["error"]`. No test touches the network.

## Review Focus

1. A timer run where the "published" file can't be fetched or parsed. Expected: the run fails (and emails Carol); it never reads as "nothing changed". Task 29 test.
2. A live service with no labels, or no `labels` key at all (as plan 7 left it). Expected: the timer deploys. Task 29 test.
3. The live check answered as server-sent events rather than plain JSON. Expected: both count five tools. Task 29 test.
4. `--accept-smaller` with a schedule whose calendar doesn't cover today. Expected: still rejected. Task 28 test.
5. A Mac deploy from a branch or a dirty tree with `--allow-branch`. Expected: the commit label is `unreleased`, so the next timer run replaces it as the warning says. Task 30 verification.

---

### Task 28: Accept a smaller schedule on purpose

**Files:**
- Modify: `src/commuter_mcp/schedule/build.py`
- Test: `tests/schedule/test_build.py`

**Interfaces:**
- Produces: `install_schedule(zip_path, published_at, out_path, today, accept_smaller: bool = False) -> BuildSummary`; when `accept_smaller` is true it calls `check_schedule` with `previous=None`. `skipped_comparison_note(summary: BuildSummary, previous: BuildSummary | None) -> str`. The command line gains `--accept-smaller`; with it, `main` reads the previous summary before installing and prints the note to standard output after the usual "Wrote …" line.

- [ ] **Step 1: Write the failing tests.** Move the tiny-zip construction from `test_install_keeps_the_old_file_when_departures_drop_sharply` into a `tiny_zip` fixture (three stop times) and use it there too.

```python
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
```

- [ ] **Step 2: Run** `uv run pytest tests/schedule/test_build.py -q`. Expected: the three new tests fail; the rest pass.
- [ ] **Step 3: Implement** the parameter, the note function and the flag (`help="skip only the comparison with the previous build"`).
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat: let the schedule builder accept a smaller schedule on purpose`.

---

### Task 29: Deploy helpers

**Files:**
- Create: `scripts/deploy_steps.py`
- Test: `tests/test_deploy_steps.py` (loads the module the way `tests/test_cloud_run_env.py` does)

**Interfaces:**
- Consumes: `parse_published` from `commuter_mcp.schedule.build`.
- Produces, all in `scripts/deploy_steps.py`:
  - `published_label(published_at: datetime) -> str`: the time in UTC as `%Y%m%dt%H%M%Sz`, for example `20261218t090000z`.
  - `schedule_labels(schedule_db: Path, commit: str) -> str`: `schedule-published=<label>,commit=<commit>`, with the label from the file's `meta.published_at`.
  - `needs_deploy(live_labels: Mapping[str, str], published_at: datetime, commit: str) -> bool`: true unless both labels match.
  - `keepalive_notice(last_change: datetime, now: datetime) -> str | None`: `None` before day 50; otherwise the issue body, which names the days left (`60 - days`, not below 0), and says to merge anything or press "Enable workflow". `KEEPALIVE_TITLE = "Deploy timer turns off soon"`.
  - `tool_count(body: str) -> int`: the number of tools in a `tools/list` reply, whether it is plain JSON or server-sent events (the last `data:` line).
  - `main(argv) -> int` with subcommands, each printing only its answer:
    - `labels --schedule PATH --commit SHA`: prints the result of `schedule_labels`.
    - `decide --published-file PATH --service-json PATH --commit SHA`: prints `deploy` or `skip`. It returns 1, with the reason on standard error, if the published file doesn't parse.
    - `keepalive --last-change ISO8601`: prints the notice or nothing.
    - `count-tools`: reads standard input and prints the count.

- [ ] **Step 1: Write the failing tests.**

```python
def test_published_label_is_utc_and_label_safe():
    assert published_label(datetime(2026, 12, 18, 3, 0, tzinfo=ZoneInfo("America/Chicago"))) == "20261218t090000z"

def test_schedule_labels_read_the_file(schedule_db):
    assert schedule_labels(schedule_db, "abc123") == f"schedule-published={published_label(PUBLISHED)},commit=abc123"

@pytest.mark.parametrize("live, expected", [
    ({"schedule-published": LABEL, "commit": "abc"}, False),
    ({"schedule-published": LABEL, "commit": "old"}, True),
    ({"schedule-published": "20200101t000000z", "commit": "abc"}, True),
    ({}, True),
])
def test_needs_deploy_unless_both_labels_match(live, expected):
    assert needs_deploy(live, PUBLISHED, "abc") is expected

def test_decide_deploys_when_the_service_has_no_labels(tmp_path, capsys):
    (tmp_path / "pub").write_text(PUBLISHED_TEXT)  # a "published" file body that parse_published accepts
    (tmp_path / "svc.json").write_text('{"metadata": {"name": "commuter-mcp"}}')
    assert main(["decide", "--published-file", str(tmp_path / "pub"),
                 "--service-json", str(tmp_path / "svc.json"), "--commit", "abc"]) == 0
    assert capsys.readouterr().out == "deploy\n"

def test_decide_fails_on_an_unreadable_published_file(tmp_path, capsys):
    (tmp_path / "pub").write_text("<html>Service Unavailable</html>")
    (tmp_path / "svc.json").write_text('{"metadata": {"labels": {}}}')
    assert main(["decide", "--published-file", str(tmp_path / "pub"),
                 "--service-json", str(tmp_path / "svc.json"), "--commit", "abc"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "published" in err

@pytest.mark.parametrize("days, expected", [(49, None), (50, "10 days"), (61, "0 days")])
def test_keepalive_notice_starts_at_day_50(days, expected):
    now = datetime(2027, 3, 1, tzinfo=UTC)
    notice = keepalive_notice(now - timedelta(days=days), now)
    assert notice is None if expected is None else expected in notice

def test_tool_count_reads_json_and_event_streams():
    reply = {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": n} for n in "abcde"]}}
    assert tool_count(json.dumps(reply)) == 5
    assert tool_count(f"event: message\ndata: {json.dumps(reply)}\n\n") == 5
```

  `LABEL = published_label(PUBLISHED)`. Build `PUBLISHED_TEXT` from the format `parse_published` already accepts in `tests/schedule/test_build.py`.

- [ ] **Step 2: Run** `uv run pytest tests/test_deploy_steps.py -q`. Expected: FAIL, no module.
- [ ] **Step 3: Implement `scripts/deploy_steps.py`** with `argparse` subparsers and only the standard library plus `commuter_mcp`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat: helpers for deciding and checking deploys`.

---

### Task 30: Share the deploy steps with the Mac script

**Files:**
- Create: `scripts/deploy-lib.sh` (sourced, not run)
- Modify: `scripts/deploy.sh`

**Interfaces:**
- Consumes: `scripts/deploy_steps.py` (Task 29); plan 7's tag format and settings file.
- Produces, as bash functions in `scripts/deploy-lib.sh` (constants `REGION=us-central1`, `SERVICE=commuter-mcp`):
  - `image_tag` prints the plan 7 tag (short commit, `-dirty` if needed, `-YYYYMMDD-HHMM`).
  - `push_image PROJECT_ID TAG` builds for `linux/amd64`, pushes, and prints the image reference.
  - `serve_all_traffic` runs `gcloud run services update-traffic "$SERVICE" --region "$REGION" --to-latest`.
  - `service_host PROJECT_NUMBER` prints `commuter-mcp-<number>.us-central1.run.app`.
  - `check_live HOST` POSTs `tools/list` to `https://HOST/mcp` with `Accept: application/json, text/event-stream`, pipes the body to `deploy_steps.py count-tools`, and fails unless the status is 200 and the count is 5.

- [ ] **Step 1: Write `scripts/deploy-lib.sh`** and move plan 7's tag, build and push code from `deploy.sh` into it.
- [ ] **Step 2: Change `scripts/deploy.sh`:**
  - **Guard first:** `git fetch origin main`; unless the branch is `main`, `git status --porcelain` is empty and `HEAD` equals `origin/main`, stop with "Deploy from a clean main that matches origin/main, or pass --allow-branch." With `--allow-branch`, print "Warning: the next automated deploy will replace this one." and use `unreleased` as the commit label. Otherwise the label is `git rev-parse HEAD`, the full ID, which is what `GITHUB_SHA` holds.
  - `--accept-smaller` is passed to the schedule builder.
  - The deploy adds `--update-labels "$(uv run python scripts/deploy_steps.py labels --schedule data/schedule.db --commit "$COMMIT")"`, then calls `serve_all_traffic` and `check_live`.
  - `--dry-run` also prints whether the guard would pass.
- [ ] **Step 3: Check:** `bash -n` both files, and `shellcheck` if installed. On this branch, `scripts/deploy.sh --dry-run` reports the guard would stop; with `--allow-branch` it prints the warning and the commit label `unreleased`. Nothing deploys.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass. **Commit:** `feat: share deploy steps and guard Mac deploys to main`.

---

### Task 31: Let GitHub sign in to Google

**Files:**
- Modify: `scripts/setup-gcp.sh`

**Interfaces:**
- Produces: API `iamcredentials.googleapis.com` enabled; pool `github` and OIDC provider `github-main` (issuer `https://token.actions.githubusercontent.com`, attribute mapping `google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref`, the Global Constraints condition); service account `commuter-mcp-deploy` with `roles/artifactregistry.writer` on the `commuter-mcp` registry, `roles/run.developer` on the `commuter-mcp` service, `roles/iam.serviceAccountUser` on `commuter-mcp-server`, and `roles/iam.workloadIdentityUser` for `principalSet://iam.googleapis.com/projects/<number>/locations/global/workloadIdentityPools/github/attribute.repository/carolisengineering/chicago-commuter-mcp`. No project-wide roles, and no access to the secret.

- [ ] **Step 1: Add the steps** to `scripts/setup-gcp.sh` after plan 7's, each one checking before it creates, as the rest of the script does. At the end, print the six repository variable values (none is a credential).
- [ ] **Step 2: Check:** `bash -n` and `shellcheck` if installed.
- [ ] **Step 3: Ask Carol** to approve: enable the IAM Credentials API, create the pool, the provider limited to this repo's main branch, and the deploy service account with the four roles above. Wait for a yes, then run `scripts/setup-gcp.sh`. Expected: earlier steps say already present; the new ones say created.
- [ ] **Step 4: Check** `gcloud iam service-accounts get-iam-policy` on both service accounts, `gcloud run services get-iam-policy commuter-mcp`, and `gcloud secrets get-iam-policy feed-api-key`. Expected: the deploy account appears where listed above and nowhere on the secret.
- [ ] **Step 5: Ask Carol** to approve setting the six repository variables on `carolisengineering/chicago-commuter-mcp`. Then set each with `gh variable set NAME --body VALUE --repo carolisengineering/chicago-commuter-mcp` (with the per-command `GH_TOKEN`). The schedule URLs come from `.env` with `grep '^NAME=' .env | cut -d= -f2-`, never shown. Check with `gh variable list`.
- [ ] **Step 6: Commit:** `feat: let GitHub Actions deploy with no stored key`.

---

### Task 32: The workflows

**Files:**
- Create: `.github/workflows/test.yml`, `.github/workflows/deploy.yml`, `scripts/ci-deploy.sh`

**Interfaces:**
- Consumes: `scripts/deploy-lib.sh` (Task 30), `scripts/deploy_steps.py` (Task 29), the repository variables (Task 31).
- Produces:
  - `test.yml`: on `pull_request` and `workflow_call`, with `permissions: contents: read`. Checkout, `astral-sh/setup-uv`, `uv sync --frozen`, `uv run pytest -q`.
  - `deploy.yml`: on `push` to `main`, `schedule` (the Global Constraints cron), and `workflow_dispatch` with a boolean input `accept_smaller_schedule` (default false, description "Accept a schedule much smaller than the last one (see docs/deploy.md)"). Job `test` uses `./.github/workflows/test.yml`. Job `deploy` needs `test`, with `permissions: contents: read, id-token: write, issues: write`, the Global Constraints concurrency group, and these steps: checkout; setup-uv and `uv sync --frozen`; `google-github-actions/auth` with `WIF_PROVIDER` and `DEPLOY_SERVICE_ACCOUNT`; `google-github-actions/setup-gcloud`; `gcloud auth configure-docker us-central1-docker.pkg.dev`; `docker/setup-buildx-action`; keep-alive (schedule only); `scripts/ci-deploy.sh`.
  - Keep-alive step: `uv run python scripts/deploy_steps.py keepalive --last-change "$(git log -1 --format=%cI)"`; if it prints a notice and `gh issue list --state open --search "in:title \"Deploy timer turns off soon\""` finds none, `gh issue create --title "Deploy timer turns off soon" --body "$NOTICE"`. `GH_TOKEN: ${{ github.token }}`.
  - `scripts/ci-deploy.sh` (environment: `GITHUB_EVENT_NAME`, `GITHUB_SHA`, `ACCEPT_SMALLER`, the repository variables), `set -euo pipefail`, in order:
    1. `gcloud run services describe commuter-mcp --region us-central1 --format=json > service.json`; if the service is not found, stop with "Run scripts/deploy.sh first."; any other failure stops with gcloud's own message.
    2. On `schedule` only: `curl -fsS "$SCHEDULE_PUBLISHED_URL" > published.txt`, then `decide`; on `skip`, print "Schedule and commit unchanged; nothing to deploy." and exit 0.
    3. Pull the image in `service.json` (`spec.template.spec.containers[0].image`) and `docker cp` its `/app/data/schedule.db` to `data/schedule.db`.
    4. Build the schedule, with `--accept-smaller` only when `GITHUB_EVENT_NAME` is `workflow_dispatch` and `ACCEPT_SMALLER` is `true`.
    5. `push_image`, then `gcloud run deploy commuter-mcp --image REF --region us-central1 --update-labels "$(… labels --schedule data/schedule.db --commit "$GITHUB_SHA")"` with no settings flags; `serve_all_traffic`; `check_live "$(service_host "$GCP_PROJECT_NUMBER")"`. Use that host, not `status.url`, which may be the other URL form that `ALLOWED_HOSTS` doesn't list.
  - Tests on a push to main run through `deploy.yml`'s call to `test.yml`, so they run once per push.

- [ ] **Step 1: Write the three files.** Pin each action to the commit ID of its current release tag (`gh api repos/OWNER/REPO/git/ref/tags/vN.N.N`; dereference annotated tags), with `# vN.N.N` after it.
- [ ] **Step 2: Check:** `bash -n scripts/ci-deploy.sh`, `shellcheck` if installed, and `actionlint` if installed (if either is missing, say so in the ledger). `grep -n '@' .github/workflows/*.yml` shows only 40-character commit IDs.
- [ ] **Step 3: Run** `uv run pytest -q`. Expected: all pass. **Commit:** `feat: test pull requests and deploy main from GitHub Actions`.

---

### Task 33: First automated runs and the docs

**Files:**
- Modify: `docs/design.md` (section 6), `docs/deploy.md`

- [ ] **Step 1: Write the docs.** `docs/design.md` section 6, "Static schedule pipeline": replace the bullets about the job, failures and credentials with what was built: main is what's live; the three triggers; the timer's two labels; the previous build taken from the live image; `--accept-smaller` on manual runs only; failure email and the day-50 issue; Workload Identity limited to main. `docs/deploy.md` gains: what runs automatically; how to run it by hand (the Actions tab, or `gh workflow run deploy.yml`); reading a failure; "When the schedule shrinks sharply" (the failure says `The schedule has N departures, down from M.`, check the agency's service notices, then Run workflow with the box checked); rolling back (revert on main; an emergency traffic switch lasts until the next deploy); and that `scripts/deploy.sh` now refuses anything but a clean, current main.
- [ ] **Step 2: Run** `uv run pytest -q`. Expected: all pass. **Commit:** `docs: describe the automated deploys`.
- [ ] **Step 3: Pull request.** Offer Carol the usual choice for the branch. On a pull request, the `test` workflow runs. Expected: green.
- [ ] **Step 4: After Carol merges,** watch the push run with `gh run watch`. Expected: tests pass, the deploy job deploys, and the live check finds five tools. `gcloud run services describe commuter-mcp` shows both labels, the commit being the merge commit.
- [ ] **Step 5: Ask Carol** to approve one manual run (`gh workflow run deploy.yml --ref main`). Expected: it deploys again and passes.
- [ ] **Step 6: Check the next timer run** with `gh run list --workflow deploy.yml --event schedule`. Expected: it ends with "Schedule and commit unchanged; nothing to deploy." Record what happened in the pull request or a follow-up commit to `docs/deploy.md` if anything differed.

## Notes from plan 7's final review (December 19, 2026)

- T30 `push_image`: use `docker buildx build --platform linux/amd64 --push -t "$IMAGE" .` (or `--load` then push). On GitHub, `docker/setup-buildx-action` selects a docker-container builder, so plan 7's `docker build` + `docker push` would fail with "image does not exist".
- T30: plan 7's tag already uses UTC (`date -u`), so the Mac and CI agree.
- T30: plan 7's post-deploy URL check reports "host not among the URLs" if `uv`/Python itself fails, and iterates a string-valued `run.googleapis.com/urls` annotation by character. Both fail closed; when moving the check, give a crash its own exit code and require a list, with tests.
- T30: until `serve_all_traffic` exists, a rollback with `update-traffic --to-revisions` pins traffic and later deploys get none (docs/deploy.md warns).
- T31: `retry` in setup-gcp.sh prints its progress on stdout, so the IAM binding's `>/dev/null` swallows it; make `retry` print to stderr. Update the script's header comment (it omits the cleanup policy).
- T32 step 3: with the keep-2 cleanup policy, the live revision's image can be deleted (for example after two pushes whose deploys failed). Then pulling it fails; make the message say "live image not in the registry; run scripts/deploy.sh".
- Optional once CI builds unattended: pin `python:3.13-slim` by digest.
- Plan 7 set `--timeout 60` and `subscriptions=False` and answers GET `/mcp` with 405; keep all three.
