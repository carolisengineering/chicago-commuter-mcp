# Deploy from the Mac: Design

**Status:** approved December 18, 2026. Plan: `docs/plans/2026-12-18-commuter-mcp-7-deploy-from-mac.md`.

**Builds on:** `docs/design.md`, sections 3 (Architecture), 6 (Static schedule pipeline), 10 (Claude connector compatibility) and 11 (Secrets and config). Those sections still hold. This document decides what they left open for a first, manual deploy.

## Why

Carol is the only user for now. Success is the server working in claude.ai: she adds it as a connector and gets real answers to commuter questions. Getting there first, with as little machinery as possible, means that if claude.ai fails to connect, there is only one new thing to suspect.

## Goals

- The server runs on Google Cloud Run and answers in claude.ai.
- One command on Carol's Mac deploys the current code with a freshly built schedule.
- The API key lives in Secret Manager and never appears in the image, the repo, a log or terminal output.
- The deploy records two facts the main design left open: the cold-start time, and whether claude.ai sends an `Origin` header.

## Non-goals and anti-goals

- **Not in this design:** the scheduled GitHub Actions job, its failure notifications and keep-alive, and Workload Identity Federation. Those come in a second, smaller design that reuses this one's Dockerfile and schedule build.
- **Not now:** a custom domain, user sign-in, listing in Claude's connector directory, and more than one region.
- **Anti-goal:** turning off DNS-rebinding protection to make claude.ai connect. If claude.ai sends an `Origin`, list it instead.
- **Anti-goal:** the API key showing up anywhere it could leak: the image, git, the deploy output, a log, or Cloud Run's revision settings as plain text. The feed URLs are not secret: they are committed in `.env.example`, design section 11 lists them as plain settings, and the key travels in a request header, not in the URLs.

## Approaches

1. **Everything at once:** the GitHub Actions job builds and deploys from the start. This is hands-off, but it is the most setup before anything works in claude.ai. A connection failure would leave the pipeline and the server both in doubt.
2. **Deploy from the Mac only:** a Dockerfile and one deploy script. This is the fastest path, but the schedule goes stale unless Carol reruns the script.
3. **The Mac first, then the automation as a second plan (picked by Carol, December 18, 2026).** This design covers the Mac part. Each plan stays small, and the second reuses the first's Dockerfile and build steps.

## Design

### Google Cloud

- **A new project, just for this server,** for example `chicago-commuter-mcp`, linked to the open billing account "carol". Her other projects are left alone. Creating it is a one-time step, and the builder asks Carol before running it, because it creates billable resources.
- **APIs:** Cloud Run, Artifact Registry, Secret Manager, and Cloud Billing Budgets.
- **A budget alert:** $1 a month (lowered from $5 by Carol, December 19, 2026), emailing at 50%, 90% and 100%. A budget alert does not stop spending; the instance limit below is what caps cost.
- **The image registry:** one Artifact Registry Docker repository in `us-central1`.
- **Old images are deleted:** a cleanup policy on the registry keeps the two newest images and deletes the rest, so storage stays within the free tier and the previous image is still there for a rollback. The policy runs in the background, about once a day, not at the moment of a deploy (Carol, December 19, 2026).
- **A service account for the server,** used only by the Cloud Run service. It can read the one API-key secret and nothing else. The default compute service account is not used.

### The image

- **A Dockerfile** based on a slim Python 3.13 image. Dependencies are installed from `uv.lock` with the dev group left out. The server runs as a non-root user.
- **What goes in:** the code and `data/schedule.db`. `SCHEDULE_PATH` points at the schedule's path in the image.
- **What stays out:** a `.dockerignore` keeps out `.env`, `.git`, the tests, `.superpowers`, `metra-mcp-notes.md`, caches, and any other local file the server doesn't need.
- **Built for Cloud Run's processor:** Carol's Mac is Apple Silicon, so the image is built for `linux/amd64`.
- **The run command** is the one in design section 10, except that it listens on Cloud Run's `PORT` (8080 when unset).

### The deploy script

`scripts/deploy.sh`, run from the repo root on the Mac. Each run:

1. **Builds the schedule** with the existing builder (`python -m commuter_mcp.schedule.build --out data/schedule.db`), using the schedule URLs from `.env`. If the builder rejects the schedule, nothing is deployed. The build also saves the agency's name, which line matching needs.
2. **Builds and pushes the image** to the registry. The tag is the short commit ID, with `-dirty` added when the working tree has uncommitted changes, then the build time (for example `a1b2c3d-20261218-0915`), so every revision can be traced to its code and a rerun that only refreshes the schedule gets its own tag.
3. **Deploys the Cloud Run service** with:
   - public access (no sign-in);
   - min instances 0, max instances 2, 512 MiB of memory, one CPU;
   - `FEED_API_KEY` taken from the secret's latest version;
   - the other server settings from `.env`: the three feed URLs, `DISCLAIMER`, `AGENCY_TIMEZONE`, and, if set, the three timing settings, `STATION_ALIASES` and `ALLOWED_ORIGINS`. Passing a settings file replaces every setting on the service, so anything set by hand in the Cloud Run console would be lost on the next deploy; `.env` is the one place server settings live. They are passed through a settings file in a temporary folder, so commas and quotes in the disclaimer survive, and the file is deleted afterward. The schedule download URLs and the API key are not passed;
   - `ALLOWED_HOSTS` set by the script (below).
4. **Checks the result:** it reads the URLs Cloud Run lists for the service, confirms the host name it set is among them, and prints that URL to use in claude.ai. Cloud Run may also list an older hashed `run.app` address; that one is not in `ALLOWED_HOSTS`, so the script must print the predictable one.

**Never printed:** the script never echoes the key, never runs with shell tracing on, and keeps the key out of the settings file. It doesn't print the feed URLs either, as a courtesy, since they are plain config.

### Putting the key in Secret Manager

A separate one-time step (the builder's choice whether it is part of a setup script) reads `FEED_API_KEY` from `.env` and adds it as a new version of the secret, passing it on standard input so it never appears on a command line or in the terminal. Rerunning the step is how the key is rotated.

### The host name

Cloud Run gives each service a predictable address built from the service name, the project number and the region: `https://<service>-<project number>.<region>.run.app`. The script works the host name out before deploying and sets `ALLOWED_HOSTS` to it. The SDK compares the `Host` header with each allowed host exactly (a trailing `:*` allows any port), so the host is listed without a port. If that host is not among the URLs Cloud Run lists for the service, the script fails and says so rather than leaving a service that answers every request with 421.

### Code changes

- **`ALLOWED_HOSTS` becomes required.** Today it quietly defaults to localhost, which would let a deploy that forgot it start and then reject every request. The server refuses to start without it, as design section 11 already says. `.env.example` already has `ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080`; Carol's `.env` doesn't have it yet, so the same change adds the line there (appending only, never printing the file), or local runs would stop starting.
- **A new `ALLOWED_ORIGINS` setting,** a comma-separated list, empty by default, passed to the SDK's origin check in place of the current empty list. If claude.ai turns out to send an `Origin`, fixing it is a config change and a redeploy, not a code change.
- Both are covered by tests in the existing settings and app tests.

### Running and checking it

The connection test follows design section 10's order:

1. **MCP Inspector,** through its proxy, against the Cloud Run URL: all five tools listed with their annotations, and `next_trains` answering.
2. **Claude Code:** add the URL as an HTTP MCP server and ask one question.
3. **claude.ai:** add it as a custom connector and ask "When's the next Milwaukee North train from Union Station?". Success is a correct answer that names its sources and its scheduled or live times.

Record in `docs/design.md`:

- the cold-start time: the first request after the service has scaled to zero, timed from the Mac;
- whether claude.ai's requests carry an `Origin` header, and which. A rejected request shows as a `403` for `/mcp` in Cloud Run's request logs, and the SDK logs the origin it rejected at WARNING ("Invalid Origin header: ..."), so no extra logging code is needed. If it does, add the origin to `ALLOWED_ORIGINS` in `.env` and redeploy.

**Rolling back:** send traffic back to the previous revision with `gcloud run services update-traffic`. The images stay in the registry.

### Docs

- `docs/design.md`: settle the open cold-start question, record the `Origin` finding, describe `ALLOWED_ORIGINS`, note that `ALLOWED_HOSTS` is now required, and say that until the automation plan, the schedule is as fresh as the last deploy. Every response already shows the schedule's published date in `sources`, so staleness is visible.
- `README` or a short `docs/deploy.md`: how to run the setup once and `scripts/deploy.sh` after that.

## Left to the builder

- The base image and how `uv` gets into it.
- Whether the one-time setup (project, APIs, registry, service account, secret, budget) is a script or written steps. Either way, each step that creates a billable or outward resource is confirmed with Carol before it runs.
- How the script reads `.env` without exposing values, and the exact tests for the two settings.
- Whether the image is built by Docker on the Mac (preferred: the second plan builds the same way in GitHub Actions) or by Cloud Build. If Cloud Build is used, a `.gcloudignore` must keep `.env` out of the upload.
