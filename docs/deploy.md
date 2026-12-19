# Deploying to Cloud Run

Deploys run from the Mac. Settings come from `.env`; the schedule database is built and baked into the image on each deploy.

## Prerequisites

- `gcloud`, signed in to the account that owns the project.
- Docker Desktop, running.
- `uv`.
- A `.env` with the three feed URLs and `DISCLAIMER` (a deploy needs these), `FEED_API_KEY` (read only by `scripts/setup-gcp.sh`, for the secret), and the schedule download URLs (read by the schedule builder). `STATION_ALIASES`, `ALLOWED_ORIGINS`, `AGENCY_TIMEZONE` and the timing settings are optional (the deploy passes `ALLOWED_ORIGINS` and `AGENCY_TIMEZONE` when set). `ALLOWED_HOSTS` is not read from `.env`; the deploy script sets it. Compare with `.env.example`.
- For setup: exactly one open billing account whose display name is "carol" (the script looks it up by that name).

## One-time setup

Run `scripts/setup-gcp.sh`. It skips anything that already exists, so it is safe to rerun. It creates or checks:

- the project, linked to the billing account;
- five APIs: Cloud Run, IAM, Artifact Registry, Secret Manager and the billing budget API;
- a Docker registry, with a cleanup policy that keeps the 2 newest images (so the previous one stays for rollback) and runs about daily;
- a service account for the server;
- the secret holding the feed key, access granted to that service account only;
- a budget of $1 a month for this project, with alerts at 50%, 90% and 100%.

On a brand-new project the first run can stop at the registry step with `PERMISSION_DENIED`. The owner role takes about a minute and a half to reach Artifact Registry. Wait and rerun the script.

## Every deploy

1. `scripts/deploy.sh --dry-run` checks the project, the predicted host, the image tag and that `.env` gives a complete settings file. Nothing is built or pushed.
2. `scripts/deploy.sh` builds the schedule database, builds the image, pushes it and deploys a new revision. It also runs `gcloud auth configure-docker` for the registry (it adds the registry to `~/.docker/config.json` once).

The script ends by printing the connector URL.

## Which URL to use in claude.ai

Use the line the script prints as "Connector URL (use this one in claude.ai)":

`https://commuter-mcp-767275750117.us-central1.run.app/mcp`

Cloud Run's own output also prints a "Service URL"; use the script's line, not that one.

## Settings live in `.env`

`.env` is the source of every server setting. Each deploy replaces all the plain settings on the service with what `.env` holds, plus `ALLOWED_HOSTS` and `SCHEDULE_PATH`, which the script sets itself. A setting changed in the Cloud Run console is lost on the next deploy. Change it in `.env` and redeploy. The feed key is the exception: it comes from Secret Manager.

## Rotating the key

1. Put the new key in `.env`, unquoted (the script refuses a quoted key, which would work locally but fail upstream).
2. Run `scripts/setup-gcp.sh --rotate-key`. It uploads a new secret version.
3. Run `scripts/deploy.sh` so a new revision picks up the latest version.
4. Older versions stay enabled. Find the old version's number `<N>` with `gcloud secrets versions list feed-api-key --project chicago-commuter-mcp`, then disable it with `gcloud secrets versions disable <N> --secret feed-api-key --project chicago-commuter-mcp`.

## Rolling back

List revisions with `gcloud run revisions list --service commuter-mcp --region us-central1 --project chicago-commuter-mcp`, then send all traffic to the one you want:

`gcloud run services update-traffic commuter-mcp --region us-central1 --project chicago-commuter-mcp --to-revisions <revision>=100`

The registry keeps the 2 newest images, so the previous revision's image is still there.

**Warning:** this pins traffic to that revision. Until you undo the pin, new deploys do not receive traffic: `scripts/deploy.sh` still looks like it worked, but the old revision keeps serving. Once the problem is fixed, undo the pin with:

`gcloud run services update-traffic commuter-mcp --region us-central1 --project chicago-commuter-mcp --to-latest`

The automation plan (plan 8) makes deploys send all traffic to the new revision.

## Checking

- Read the logs with `gcloud run services logs read commuter-mcp --region us-central1 --project chicago-commuter-mcp`.
- If a client fails to connect, look in the logs for `403` or "Invalid Origin header", then for 421 (a host problem: check `ALLOWED_HOSTS`).
- Expect about 6 s for the first request after the service has been idle, and about 0.1 s after that.
- The schedule is as fresh as the last deploy. Each response's `sources` shows the schedule's published time.
- The server serves no long-lived streams: it has no `subscriptions/listen` (protocol 2026-07-28), it answers `GET /mcp` with 405 (older protocol versions), and the service has a 60 s request timeout. If the service stops scaling to zero, look for requests that stay open.

## Where it lives

| Thing | Name |
| --- | --- |
| Project | `chicago-commuter-mcp` |
| Region | `us-central1` |
| Service | `commuter-mcp` |
| Registry | `commuter-mcp` (Artifact Registry, Docker) |
| Secret | `feed-api-key` |
| Service account | `commuter-mcp-server` |
| Connector URL | `https://commuter-mcp-767275750117.us-central1.run.app/mcp` |
