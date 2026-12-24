# Deploying to Cloud Run

Main is what's live. GitHub Actions deploys main automatically (see "What runs automatically"). The Mac script `scripts/deploy.sh` does the first deploy and any change to settings. Settings come from `.env`; the schedule database is built and baked into the image on each deploy.

## Prerequisites

- `gcloud`, signed in to the account that owns the project.
- Docker Desktop, running.
- `uv`.
- A `.env` with the three feed URLs and `DISCLAIMER` (a deploy needs these), `FEED_API_KEY` (read only by `scripts/setup-gcp.sh`, for the secret), and the schedule download URLs (read by the schedule builder). `STATION_ALIASES`, `ALLOWED_ORIGINS`, `AGENCY_TIMEZONE` and the timing settings are optional (the deploy passes `ALLOWED_ORIGINS` and `AGENCY_TIMEZONE` when set). `ALLOWED_HOSTS` is not read from `.env`; the deploy script sets it. Compare with `.env.example`.
- For setup: exactly one open billing account whose display name is "carol" (the script looks it up by that name).

## One-time setup

Run `scripts/setup-gcp.sh`. It skips anything that already exists, so it is safe to rerun. It creates or checks:

- the project, linked to the billing account;
- seven APIs: Cloud Run, IAM, Artifact Registry, Secret Manager, the billing budget API, IAM Service Account Credentials and Security Token Service (the last two are for the GitHub sign-in);
- a Docker registry, with a cleanup policy that keeps the 4 newest images (so the last 3 revisions stay available for rollback) and runs about daily;
- a service account for the server;
- the secret holding the feed key, access granted to that service account only;
- a budget of $1 a month for this project, with alerts at 50%, 90% and 100%;
- the GitHub sign-in: a Workload Identity pool `github` and provider `github-main`, usable only from `carolisengineering/chicago-commuter-mcp` on `refs/heads/main`, and a deploy account `commuter-mcp-deploy` with four resource-level grants (registry writer, Cloud Run developer on the service, service account user on the server account, and the sign-in binding). It has no access to the key. If the service does not exist yet, the Cloud Run grant is skipped: run `scripts/deploy.sh`, then rerun the setup script.

At the end the script prints four repository variable values (`GCP_PROJECT_ID`, `GCP_PROJECT_NUMBER`, `WIF_PROVIDER`, `DEPLOY_SERVICE_ACCOUNT`). Set those and the two schedule URLs from `.env` (`SCHEDULE_ZIP_URL`, `SCHEDULE_PUBLISHED_URL`) as GitHub repository variables, six in all. None is a credential, and GitHub holds no secrets:

`gh variable set NAME --repo carolisengineering/chicago-commuter-mcp`

On a brand-new project the first run can stop at the registry step with `PERMISSION_DENIED`. The owner role takes about a minute and a half to reach Artifact Registry. Wait and rerun the script.

## Every deploy

Normal deploys need nothing from you: merge to main. Use the Mac script for the first deploy and for changes to settings.

1. `scripts/deploy.sh --dry-run` checks the project, the predicted host, the image tag and that `.env` gives a complete settings file, and reports whether the guard would pass. Nothing is built or pushed.
2. `scripts/deploy.sh` refuses unless the branch is main, the tree is clean and HEAD equals `origin/main`. It then builds the schedule database, builds the image, pushes it and deploys a new revision. It also runs `gcloud auth configure-docker` for the registry (it adds the registry to `~/.docker/config.json` once).

`--allow-branch` overrides the guard. It prints "Warning: the next automated deploy will replace this one." and labels the commit `unreleased`, so the next timer run redeploys main. `--accept-smaller` accepts a much smaller schedule (see "When the schedule shrinks sharply").

The script ends by printing the connector URL.

## What runs automatically

`.github/workflows/deploy.yml` deploys main:

- on every push to main;
- on a timer, `17 1,5,9,10,11,13,17,21 * * *` UTC: the 09:17, 10:17 and 11:17 UTC runs follow the 3:00 AM Central schedule publish (08:00 UTC in daylight time, 09:00 UTC in standard time), so one should start before the morning rush, and the rest are about every 4 hours. The minute is 17 because GitHub delays timer runs most at busy times, such as the start of every hour;
- from the Run workflow button.

Every deploy run (push, timer or manual) runs the tests first, through `test.yml`, and deploys only if they pass.

`test.yml` runs on every pull request. Deploy runs never overlap (concurrency group `deploy`). GitHub keeps only one waiting run per group, so a newer run replaces a waiting one. If a waiting manual run with the box checked is replaced, run it again.

Timer runs compare two labels on the live service, `schedule-published` (UTC, `YYYYMMDDtHHMMSSz`) and `commit` (the first 40 characters of the commit ID; Cloud Run label values allow at most 63, and this repo's IDs have 64), with the published file and main's commit. If both match, the run prints "Schedule and commit unchanged; nothing to deploy." and then runs the live check (see below). A broken service or feed fails the run, and GitHub emails when the run ends. GitHub does not promise to start timer runs on time: under load it starts them late or skips them. With the old timer, at :30 every 4 hours, it ran about 3 of the 6 runs a day from December 19 to 24, 2026, and all but the 01:30 runs started 1 to 3 hours late. So a break is usually reported within a few hours, but it can take longer. Every deploy also sets `schedule-stations` and `schedule-departures`, the schedule's station and departure counts, for the sharp-drop check (see below).

A CI deploy changes only the image and the labels. It sends all traffic to the new revision and runs the live check at the service's predictable host: `tools/list` must return five tools, and `line_status` about the first line must answer from the alerts feed (no alerts posted is fine). It tries once more after 60 seconds if the feed is unavailable. Settings, the key from Secret Manager, the service account, `--timeout 60` and the scaling settings stay as the last Mac deploy set them, so settings changes still go through `scripts/deploy.sh`.

The previous build's counts, for the sharp-drop check, come from the service's `schedule-stations` and `schedule-departures` labels, so a CI deploy downloads nothing from the registry. (Downloading the live image to a GitHub runner is internet transfer from Artifact Registry, which Google bills.) Only when those labels are missing or are not whole numbers above 0 does the run print "The service has no schedule-count labels; reading the previous schedule from the live image." and read `/app/data/schedule.db` from the live image instead. That happens once, on the first deploy after the labels were added. Both deploy scripts set the labels on every deploy. A deploy by other means, such as `gcloud run deploy` by hand, leaves the old counts in place, and the next CI run compares with them. The registry keeps only the 4 newest images. If the live image is needed and gone, the run fails with "could not pull the live image (deleted from the registry?); see the error above. If it is gone, run scripts/deploy.sh". If the service cannot be read (it does not exist yet, or the account lacks access), it fails with gcloud's error and "Could not read the commuter-mcp service. If it does not exist yet, run scripts/deploy.sh first, then rerun scripts/setup-gcp.sh."

GitHub signs in to Google Cloud with Workload Identity Federation, with no stored key. Only a run on main can do it.

GitHub turns off scheduled workflows in a public repo after 60 days without activity. From day 50, a separate `keepalive` job opens one issue, "Deploy timer turns off soon". Merge something or re-enable the workflow.

## Running it by hand

Open the Actions tab, choose Deploy, then Run workflow. Or run `gh workflow run deploy.yml --ref main`. Watch with `gh run watch`. List timer runs with `gh run list --workflow deploy.yml --event schedule`.

## Reading a failure

GitHub emails the person who triggered the run. For timer runs, that is the person who last edited the schedule line. Open the run and see which step failed:

- **Tests:** a test failed. Nothing was deployed.
- **The Google sign-in step (google-github-actions/auth):** the sign-in was refused. Check that the repository variables are set and that `scripts/setup-gcp.sh` ran (see "One-time setup").
- **Deploy:** read the last lines of the log. Common messages: "Could not read the commuter-mcp service. If it does not exist yet, run scripts/deploy.sh first, then rerun scripts/setup-gcp.sh." (no service yet, or no access to it), "could not pull the live image (deleted from the registry?); see the error above. If it is gone, run scripts/deploy.sh" (only when the count labels are missing; run the Mac script once), `The schedule has N departures, down from M.` (see the next section), a failed five-tool check after the deploy, and "the live service answered, but its alerts feed is unavailable (checked twice, 60 seconds apart)." (usual causes: the upstream feed is down, the feed key no longer works (see "Rotating the key"), or the feed's own timestamp is more than 5 minutes old; the service's logs say which: look for "not serving it" or "Refresh of the alerts feed failed").

## When the schedule shrinks sharply

A new schedule with far fewer departures or stations than the last one fails the run with `The schedule has N departures, down from M.` (or stations). Nothing is deployed. Check the agency's service notices. If the cut is real, use Run workflow with "Accept a schedule much smaller than the last one" checked, or run `gh workflow run deploy.yml -f accept_smaller_schedule=true`. The log then notes the skipped comparison with the old and new counts. Every other check still runs. Afterward the smaller schedule is the new baseline. The Mac script has the same option, `--accept-smaller`.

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

The normal way is to revert on main. The revert merges, tests and deploys like any change.

For an emergency, list revisions with `gcloud run revisions list --service commuter-mcp --region us-central1 --project chicago-commuter-mcp`, then send all traffic to the one you want:

`gcloud run services update-traffic commuter-mcp --region us-central1 --project chicago-commuter-mcp --to-revisions <revision>=100`

This works at once, but only until the next automated deploy, which sends all traffic to the newest revision again. A timer run deploys only when the schedule's published time or the commit differs from the live service's labels, and pinning traffic changes neither. So a pin lasts until the next push to main, the next new schedule publish, or a manual run, whichever comes first. To hold a rollback, revert on main. The registry keeps only the 4 newest images, which limits how far back a revision's image still exists.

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
| Deploy account | `commuter-mcp-deploy` |
| GitHub sign-in | pool `github`, provider `github-main` |
| Connector URL | `https://commuter-mcp-767275750117.us-central1.run.app/mcp` |
