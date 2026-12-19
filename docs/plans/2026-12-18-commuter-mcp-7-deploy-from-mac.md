# Commuter MCP, Plan 7: Deploy from the Mac

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the server on Cloud Run, deployed by one script on Carol's Mac, and connect it to claude.ai.

**Architecture:** Settings first (Task 23), so a deploy can't start without its host and can accept an origin. Then the image (Task 24), the one-time Google Cloud setup (Task 25), the deploy script (Task 26), and the connection test that ends the plan (Task 27).

**Tech Stack:** Python 3.13, pydantic-settings, Docker (buildx, `linux/amd64`), `gcloud` (Cloud Run, Artifact Registry, Secret Manager, Billing Budgets), bash.

**Spec:** `docs/specs/2026-12-18-deploy-from-mac-design.md`, approved December 18, 2026. It builds on `docs/design.md` sections 3, 6, 10 and 11.

**Needs:** Plans 1 to 6.

**Tasks:** 23 to 27. Task numbers run across all plans.

## Global Constraints

- **The API key is never printed, logged, committed, put in the image, or passed on a command line.** It reaches Google only through Secret Manager, on standard input. No script runs with `set -x`.
- **Credentials stay with the main session.** Tasks 25, 26 and 27 touch the real `.env` and Google Cloud; no subagent runs them.
- **Ask Carol before each step that creates something billable or visible outside the Mac:** the project, the billing link, the budget, the secret, and each deploy. Name the action and its target, then wait.
- The upstream agency's name never appears under `src/` or `scripts/`; it comes from `.env`.
- Never print or `cat` `.env`. Changes to it only append.
- American spelling. pytest runs with `filterwarnings = ["error"]`.
- Names: project `chicago-commuter-mcp` (or the ID Carol picks if taken), region `us-central1`, service `commuter-mcp`, registry `commuter-mcp`, image `server`, secret `feed-api-key`, service account `commuter-mcp-server`, billing account display name "carol", budget $1 a month at 50%, 90% and 100% (lowered from $5 by Carol, December 19, 2026).
- Cloud Run: public, min instances 0, max 2, 512 MiB, 1 CPU, port from `PORT`.

## Review Focus

1. A disclaimer with commas, quotes, a `$` or a newline. Expected: it reaches Cloud Run unchanged. Task 26 test.
2. An `.env` with optional settings missing, or with `ALLOWED_ORIGINS` set. Expected: missing ones are left out, set ones are passed, and `FEED_API_KEY` and the schedule download URLs never are. Task 26 test.
3. The schedule builder rejecting the schedule. Expected: the script stops before building an image. Task 26 verification.
4. A request from claude.ai carrying an `Origin`. Expected: 403 unless that origin is in `ALLOWED_ORIGINS`, then 200. Task 23 test.
5. Running the server with no `ALLOWED_HOSTS`. Expected: it refuses to start, naming the setting. Task 23 test.

---

### Task 23: Required hosts, optional origins

**Files:**
- Modify: `src/commuter_mcp/settings.py`, `src/commuter_mcp/app.py`, `tests/doubles.py` (`BASE`), `.env.example`, `.env` (append only)
- Test: `tests/test_settings.py`, `tests/test_app.py`

**Interfaces:**
- Produces: `Settings.allowed_hosts: list[str]` with no default; `Settings.allowed_origins: list[str] = []`, parsed like `allowed_hosts` (comma list or JSON list). `create_app` passes `settings.allowed_origins` to `TransportSecuritySettings`.

- [ ] **Step 1: Write the failing tests.** Add `allowed_hosts=["testserver"]` to `BASE` and drop the now-duplicate `allowed_hosts=` arguments in `tests/test_app.py`.

```python
# tests/test_settings.py
def test_allowed_hosts_is_required():
    without = {k: v for k, v in BASE.items() if k != "allowed_hosts"}
    with pytest.raises(ValidationError, match="allowed_hosts"):
        Settings(_env_file=None, **without)

def test_allowed_origins_default_to_none_and_split_commas(monkeypatch):
    assert make().allowed_origins == []
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.example, https://b.example")
    assert make().allowed_origins == ["https://a.example", "https://b.example"]

# tests/test_app.py
@pytest.mark.parametrize("allowed, status", [([], 403), (["https://claude.ai"], 200)])
def test_origin_is_checked_against_allowed_origins(allowed, status):
    settings = Settings(_env_file=None, **(BASE | {"allowed_origins": allowed}))
    app = create_app(settings, schedule=sample_schedule(), feed=sample_feed(), clock=FixedClock())
    with TestClient(app) as c:
        r = c.post("/mcp", headers=HEADERS | {"Origin": "https://claude.ai"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == status
```

- [ ] **Step 2: Run** `uv run pytest tests/test_settings.py tests/test_app.py -q`. Expected: the three new tests fail; the rest pass.
- [ ] **Step 3: Implement.** Remove the `allowed_hosts` default; add `allowed_origins`; apply the split validator to both fields; wire it in `app.py`. In `.env.example`, add a commented line under `ALLOWED_HOSTS`: `# Comma-separated Origin header values to accept (default none)` and `# ALLOWED_ORIGINS=`. Append `ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080` to `.env` only if `grep -q '^ALLOWED_HOSTS=' .env` fails.
- [ ] **Step 4: Update `docs/design.md`:** section 11's table gains "Allowed origins | Environment variable; comma-separated, default none", and section 10's Origin bullet names `ALLOWED_ORIGINS`.
- [ ] **Step 5: Run** `uv run pytest -q`. Expected: all pass. Then `uv run python -c "from commuter_mcp.settings import Settings; Settings()"` from the repo root. Expected: no error (the real `.env` now has the line).
- [ ] **Step 6: Commit:** `feat: require ALLOWED_HOSTS and accept configured origins`.

---

### Task 24: The container image

**Files:**
- Create: `Dockerfile`, `.dockerignore`
- Test: `tests/test_deploy_files.py`

**Interfaces:**
- Produces: an image that runs `uvicorn commuter_mcp.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8080}` as a non-root user, with the schedule at `/app/data/schedule.db` and `SCHEDULE_PATH=/app/data/schedule.db` set in the image. Task 26 builds it with `docker buildx build --platform linux/amd64`.

- [ ] **Step 1: Write the failing test.** `test_dockerignore_keeps_local_files_out`: `.dockerignore` lists `.env`, `.git`, `tests`, `.superpowers`, `metra-mcp-notes.md`, `.venv`, `**/__pycache__`. `test_image_runs_as_a_non_root_user`: the Dockerfile has a `USER` line that is not `root`.
- [ ] **Step 2: Run** `uv run pytest tests/test_deploy_files.py -q`. Expected: FAIL, the files don't exist.
- [ ] **Step 3: Write the Dockerfile and `.dockerignore`.** Base `python:3.13-slim`; `uv` copied from its official image; `uv sync --frozen --no-dev` into `/app/.venv`; copy `src/`, `pyproject.toml`, `uv.lock`, `data/schedule.db`. Python output unbuffered so logs reach Cloud Run promptly.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Check the image locally, with made-up settings only:**
  - `docker buildx build --platform linux/amd64 -t commuter-mcp:local --load .` Expected: builds.
  - `docker run --rm commuter-mcp:local sh -c 'ls -a /app; id -u'`. Expected: no `.env`, `tests` or `.git`; a user ID other than 0.
  - Run it with `-e` values from `tests/doubles.py` `BASE` (fake key and URLs), `-e ALLOWED_HOSTS=localhost:8080 -p 8080:8080`, then POST `tools/list` to `http://localhost:8080/mcp` with the `HEADERS` from `tests/test_app.py`. Expected: 200 and five tools. Stop the container.
- [ ] **Step 6: Commit:** `feat: container image for Cloud Run`.

---

### Task 25: One-time Google Cloud setup

**Files:**
- Create: `scripts/setup-gcp.sh`

**Interfaces:**
- Consumes: Global Constraints names. Reads `PROJECT_ID` (default `chicago-commuter-mcp`) from the environment.
- Produces: the project, with the Cloud Run, Artifact Registry, Secret Manager and Billing Budgets APIs enabled; registry `us-central1-docker.pkg.dev/$PROJECT_ID/commuter-mcp`, with a cleanup policy keeping the two newest images; service account `commuter-mcp-server@$PROJECT_ID.iam.gserviceaccount.com` with `roles/secretmanager.secretAccessor` on `feed-api-key` only; the secret's first version; the budget.

The script is idempotent: each step checks whether its resource exists before creating it, so a rerun after a failure picks up where it stopped. It takes the key with `grep '^FEED_API_KEY=' .env | cut -d= -f2- | tr -d '\n' | gcloud secrets versions add feed-api-key --data-file=-`, and only when the secret has no version yet or `--rotate-key` is passed. It runs `set -euo pipefail` and never `set -x`.

- [ ] **Step 1: Write the script.** Run `bash -n scripts/setup-gcp.sh` (and `shellcheck` if installed). Expected: no errors.
- [ ] **Step 2: Ask Carol** to approve: create project `chicago-commuter-mcp`, link it to billing account "carol", enable the four APIs, create the registry, set the registry to keep only the two newest images, create the service account and secret, upload the key from `.env`, and set a $1 monthly budget. Wait for a yes.
- [ ] **Step 3: Run** `scripts/setup-gcp.sh`. Expected: each step reports created or already present.
- [ ] **Step 4: Check** with `gcloud secrets versions list feed-api-key`, `gcloud artifacts repositories list --location us-central1`, `gcloud artifacts repositories describe commuter-mcp --location us-central1 --format='json(cleanupPolicies)'`, `gcloud billing budgets list --billing-account <id>`, and the secret's IAM policy. Expected: one enabled version, the registry, the keep-2 policy, the budget, and only the server's service account as accessor. Never run `gcloud secrets versions access`.
- [ ] **Step 5: Commit:** `feat: one-time Google Cloud setup script`.

---

### Task 26: The deploy script

**Files:**
- Create: `scripts/deploy.sh`, `scripts/cloud_run_env.py`
- Test: `tests/test_cloud_run_env.py` (loads the module from `scripts/` with `importlib.util.spec_from_file_location`)

**Interfaces:**
- Produces: `cloud_run_env(dotenv: Mapping[str, str | None], allowed_hosts: str) -> dict[str, str]` and `main(argv: Sequence[str] | None = None) -> int`, the command line `python scripts/cloud_run_env.py --env-file .env --allowed-hosts HOST --out PATH` that writes the result as JSON (valid YAML for `--env-vars-file`) with file mode 600 and prints nothing.

`cloud_run_env` passes `FEED_TRIP_UPDATES_URL`, `FEED_VEHICLE_POSITIONS_URL`, `FEED_ALERTS_URL`, `DISCLAIMER` and `AGENCY_TIMEZONE` when present, and `REALTIME_TTL_SECONDS`, `UPSTREAM_TIMEOUT_SECONDS`, `REALTIME_MAX_STALE_SECONDS`, `STATION_ALIASES`, `ALLOWED_ORIGINS` when set and not blank. It sets `ALLOWED_HOSTS` to the argument and `SCHEDULE_PATH` to `/app/data/schedule.db`. Nothing else passes; in particular `FEED_API_KEY`, `SCHEDULE_ZIP_URL` and `SCHEDULE_PUBLISHED_URL` never do.

- [ ] **Step 1: Write the failing tests.**

```python
DOTENV = {"FEED_API_KEY": "secret", "FEED_TRIP_UPDATES_URL": "https://x/t", "FEED_VEHICLE_POSITIONS_URL": "https://x/p",
          "FEED_ALERTS_URL": "https://x/a", "DISCLAIMER": 'Not "official", costs $0,\nsee site.',
          "SCHEDULE_ZIP_URL": "https://x/z", "SCHEDULE_PUBLISHED_URL": "https://x/pub", "STATION_ALIASES": "",
          "ALLOWED_ORIGINS": "https://claude.ai", "ALLOWED_HOSTS": "localhost:8080", "SCHEDULE_PATH": "data/schedule.db"}

def test_passes_server_settings_and_never_the_key():
    env = cloud_run_env(DOTENV, "commuter-mcp-123.us-central1.run.app")
    assert "FEED_API_KEY" not in env and "SCHEDULE_ZIP_URL" not in env and "SCHEDULE_PUBLISHED_URL" not in env
    assert env["ALLOWED_HOSTS"] == "commuter-mcp-123.us-central1.run.app"
    assert env["SCHEDULE_PATH"] == "/app/data/schedule.db" and env["ALLOWED_ORIGINS"] == "https://claude.ai"
    assert "STATION_ALIASES" not in env

def test_disclaimer_survives_the_file(tmp_path, capsys):
    dotenv = tmp_path / ".env"
    dotenv.write_text("".join(f"{k}={json.dumps(v)}\n" for k, v in DOTENV.items()))
    out = tmp_path / "env.yaml"
    assert main(["--env-file", str(dotenv), "--allowed-hosts", "h.run.app", "--out", str(out)]) == 0
    assert json.loads(out.read_text())["DISCLAIMER"] == DOTENV["DISCLAIMER"]
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert capsys.readouterr() == ("", "")
```

- [ ] **Step 2: Run** `uv run pytest tests/test_cloud_run_env.py -q`. Expected: FAIL, no module.
- [ ] **Step 3: Implement `scripts/cloud_run_env.py`** using `dotenv_values` from `python-dotenv` (already installed with pydantic-settings).
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Write `scripts/deploy.sh`**, `set -euo pipefail`, in this order, stopping at the first failure:
  1. Read `PROJECT_ID` (default `chicago-commuter-mcp`); get the project number; host = `commuter-mcp-<number>.us-central1.run.app`.
  2. `uv run python -m commuter_mcp.schedule.build --out data/schedule.db` (it reads the schedule URLs from `.env`).
  3. Tag = short commit ID, `-dirty` if `git status --porcelain` is not empty, then `-YYYYMMDD-HHMM`. Build and push `us-central1-docker.pkg.dev/$PROJECT_ID/commuter-mcp/server:$TAG` for `linux/amd64`.
  4. Write the settings file to a `mktemp -d` folder removed by a `trap`, then `gcloud run deploy commuter-mcp` with the image, `--region us-central1 --allow-unauthenticated --min-instances 0 --max-instances 2 --memory 512Mi --cpu 1 --service-account commuter-mcp-server@… --env-vars-file <file> --set-secrets FEED_API_KEY=feed-api-key:latest`.
  5. Read the service's URLs from Cloud Run; fail with a clear message unless `https://<host>` is among them; print it as "Connector URL: https://<host>/mcp".
  - `--dry-run` prints the project, host and tag, then stops before step 2.
- [ ] **Step 6: Check:** `bash -n` and `shellcheck` if installed; `scripts/deploy.sh --dry-run` prints the predicted host and a tag. To see the rejection path, run with `SCHEDULE_PUBLISHED_URL=not-a-url` exported. Expected: the builder fails and no `docker` command runs.
- [ ] **Step 7: Ask Carol** to approve the first deploy of `commuter-mcp` to Cloud Run in `chicago-commuter-mcp`. Then run `scripts/deploy.sh`. Expected: "Connector URL: https://commuter-mcp-….us-central1.run.app/mcp".
- [ ] **Step 8: Commit:** `feat: deploy to Cloud Run from the Mac`.

---

### Task 27: Connect and record

**Files:**
- Modify: `docs/design.md` (sections 10 and 12)
- Create: `docs/deploy.md`

- [ ] **Step 1: MCP Inspector** through its proxy (`npx @modelcontextprotocol/inspector`), Streamable HTTP, the connector URL. Expected: five tools with `readOnlyHint` and `openWorldHint`; `next_trains` for `CUS` answers with two sources.
- [ ] **Step 2: Claude Code:** `claude mcp add --transport http commuter <connector URL>` in a scratch folder; ask for the next train from Union Station. Expected: an answer citing the tool. Remove it afterward if Carol prefers.
- [ ] **Step 3: claude.ai:** Carol adds the URL as a custom connector and asks "When's the next Milwaukee North train from Union Station?". Expected: a correct answer with sources and time labels. If it fails, check the Cloud Run logs for `403` or "Invalid Origin header" first; if there is one, add that origin to `ALLOWED_ORIGINS` in `.env` (append) and redeploy after asking Carol.
- [ ] **Step 4: Measure the cold start:** after at least 15 minutes with no requests (`gcloud run services describe` shows no instances, or the logs show shutdown), time one `tools/list` POST with `curl -w '%{time_total}'`, then time a second right after.
- [ ] **Step 5: Record** in `docs/design.md`: the cold-start time (first and warm) in section 12, settling that open decision; whether claude.ai sends `Origin` and which, in section 10; and that until the automation plan, the schedule is as fresh as the last deploy, which every response's `sources` shows. Write `docs/deploy.md`: prerequisites, `scripts/setup-gcp.sh` once, `scripts/deploy.sh` after that, rotating the key with `--rotate-key`, rolling back with `gcloud run services update-traffic commuter-mcp --to-revisions <revision>=100`.
- [ ] **Step 6: Run** `uv run pytest -q`. Expected: all pass. **Commit:** `docs: record the first deploy`.
