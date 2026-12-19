# Deploy Automation: Design

**Status:** approved by Carol, December 18, 2026. Plan: `docs/plans/2026-12-18-commuter-mcp-8-deploy-automation.md`.

**Builds on:** `docs/specs/2026-12-18-deploy-from-mac-design.md` (plan 7), which must be built first: it creates the Google Cloud project, the image registry, the server's service account, the Dockerfile and the deploy script. It also builds on `docs/design.md` section 6 (Static schedule pipeline).

## Why

After plan 7, the schedule on Cloud Run is only as fresh as Carol's last run of `scripts/deploy.sh`. An emergency timetable change could then give her wrong times in claude.ai. This design keeps the schedule fresh with no manual step, and makes the rule for what is live simple: **main is what's live.**

## Goals

- Every merge to main runs the tests and, if they pass, deploys.
- A timer checks for a new schedule daily after the 3:00 AM Central publish and every few hours after that, and deploys only when the schedule's published date has changed.
- A "Run workflow" button deploys on demand, with a switch that accepts a schedule much smaller than the last one when Carol judges the cut is real.
- Every pull request shows whether the tests pass.
- A failed run emails Carol. The timer keeps running indefinitely.
- GitHub holds no Google key and no feed API key.

## Non-goals and anti-goals

- **Not here:** preview deploys for pull requests, staging environments, Slack or other notification services, branch protection rules.
- **Anti-goal:** GitHub holding the feed API key or the server's `.env`. Server settings stay owned by the Mac deploy.
- **Anti-goal:** the timer deploying when nothing changed, or skipping the schedule sanity checks because there is no previous build to compare with.
- **Anti-goal:** a pull request, especially one from a fork, being able to deploy or obtain Google credentials.

## Approaches

The question was what the automation deploys, given that it builds from main.

1. **Schedule refreshes only:** rebuild the schedule into the code already live. Merged code ships only from the Mac. Predictable, but the job has to find and rebuild the live commit, which adds moving parts.
2. **Main is what's live (picked by Carol, December 18, 2026):** every merge to main is tested and deployed, and the timer deploys main too. One rule to remember; the tests guard it; rollback is a traffic switch to an earlier revision.
3. **Schedule refreshes that ship main as a side effect:** simplest to build, but code merged days ago could go live at 3 AM unannounced.

## Design

### Workflows

Two workflow files in `.github/workflows/`:

- **`test.yml`:** on every pull request and every push to main, install with `uv` from `uv.lock` and run `uv run pytest`. No Google access and no secrets.
- **`deploy.yml`**, triggered by:
  1. a push to main, after the same tests pass in the same workflow;
  2. a schedule: once daily after 3:00 AM Central, then every few hours. GitHub's timer runs in UTC and can start late, so the daily run is set at 09:30 UTC, which is after 3:00 AM Central in both standard and daylight time. The builder picks the follow-up interval (about every 3 or 4 hours);
  3. a manual "Run workflow" button, with one checkbox input, `accept_smaller_schedule`, off by default (see "When the schedule shrinks sharply").

  Deploy runs never overlap: a second one waits for the first rather than canceling it.

### What a deploy does

1. **Decides whether to deploy (timer runs only).** It fetches the schedule's "published" file and compares it with the published date recorded on the live Cloud Run service as a label, and compares main's latest commit with the commit recorded in a second label. If both match, the run ends successfully without deploying. A commit mismatch means a push deploy failed or was dropped (GitHub keeps only one waiting run per concurrency group, so a newer waiting run replaces an older one); deploying then keeps main live. Pushes and manual runs always deploy.
2. **Gets the previous schedule.** It pulls the live image and copies `data/schedule.db` out of it, so the builder's existing comparison with the previous build (the sharp-drop check in `install_schedule`) works unchanged. If there is no `commuter-mcp` service yet, the run fails with "Run scripts/deploy.sh first": a service created here would have none of the settings, the secret or the service account, and would refuse to start.
3. **Builds the schedule** with the existing builder. The two schedule URLs come from repository variables. A rejected schedule fails the run and deploys nothing; the live service keeps the schedule it has.
4. **Builds and pushes the image** with plan 7's Dockerfile, for `linux/amd64`, tagged as plan 7 tags it (short commit ID plus build time).
5. **Deploys only the new image** to the `commuter-mcp` service, updates the published-date and commit labels, and sends all traffic to the new revision. It passes no settings, so Cloud Run keeps the ones from the last Mac deploy, including `FEED_API_KEY` from Secret Manager and `ALLOWED_HOSTS`. Sending all traffic matters: after a rollback pins traffic to an old revision, Cloud Run would otherwise give new revisions none, and the schedule would silently stop refreshing.
6. **Checks the service answers:** one `tools/list` request to the service's `/mcp` returns 200 and lists five tools. If it doesn't, the run fails and emails Carol; it does not roll back on its own. A revision whose server fails to start never receives traffic, because Cloud Run keeps the previous one, so this check only catches a server that starts and then misbehaves.

### When the schedule shrinks sharply

The builder rejects a schedule with fewer than 80% of the previous build's stations or departures (`MIN_SHARE_OF_PREVIOUS` in `schedule/build.py`). Departures are counted across every service pattern in the file, so an added storm-day schedule doesn't trip it; a real service cut that removes a fifth of the trains does. Without an override, every timer run would then fail and email Carol every few hours, and the Mac deploy would fail the same way.

Decided by Carol, December 18, 2026: an explicit, deliberate override.

- **The builder** gains an `--accept-smaller` flag. It skips only the comparison with the previous build; every other check (stations and departures present, today inside the calendar, skipped stop times) still runs. Without the flag, behavior is unchanged.
- **The workflow** passes `--accept-smaller` only on a manual run with `accept_smaller_schedule` checked. Pushes and timer runs never pass it. The run's log says the comparison was skipped and gives the old and new counts.
- **The Mac script** takes the same flag (`scripts/deploy.sh --accept-smaller`), for the case where the automation isn't set up or Carol is deploying settings at the same time.
- **After an accepted deploy**, the smaller schedule is the previous build for the next run, so later timer runs compare against it and pass.
- **`docs/deploy.md`** gets a short section: what the failure email looks like, how to judge whether the cut is real (check the agency's service notices), and which button to press.

### Signing in to Google

- **Workload Identity Federation:** a pool and a GitHub provider in the project, so GitHub gets short-lived Google credentials and no key is stored anywhere.
- **Only this repo's main branch** can use it: the provider's condition checks the repository (`carolisengineering/chicago-commuter-mcp`) and the ref (`refs/heads/main`). Pull requests, forks and other branches cannot get credentials.
- **A deploy service account,** separate from the server's, that can push to the image registry, deploy the `commuter-mcp` service and act as the server's service account for that deploy. Nothing else; in particular it cannot read the API-key secret.
- **Repository variables, not secrets:** the project ID, project number, region, the pool provider's name, the deploy account's email, and the two schedule URLs. None of these is a credential, and the repo is public.

### Failures and keeping the timer alive

- **Email:** GitHub emails the person who triggered a failed run, and for timer runs the person who last edited the schedule, which is Carol in both cases. No other notification service.
- **Keep-alive:** GitHub turns off scheduled workflows in a public repo after 60 days without repository activity. Re-enabling the workflow through GitHub's API from inside the workflow was considered and rejected: whether it resets the 60-day clock can't be checked without waiting 60 days, and GitHub sends a re-enabled schedule's failure emails to whoever re-enabled it, which would quietly be the bot instead of Carol. Instead, each timer run checks how long it has been since main last changed. From 50 days on, it opens one GitHub issue (only if none is open) saying the timer stops in N days unless something is merged or the workflow is re-enabled. Carol watches her own repo, so the issue reaches her by email. Merges are the normal activity here, so in practice the issue should be rare.

### Rolling back

Rollback is "revert on main": the revert merges, tests, and deploys like any change. For an emergency, switching traffic to an earlier revision works at once, but it lasts only until the next automated deploy, which takes all the traffic back. `docs/deploy.md` says both.

### The Mac script after this

`scripts/deploy.sh` stays for first-time setup and settings changes. It refuses to deploy unless the checkout is main, clean, and the same commit as `origin/main`, because anything else would be replaced at the next timer run. A `--allow-branch` flag allows a deliberate exception and prints a warning that the next automated deploy will replace it. It also sets the same published-date and commit labels, so a Mac deploy doesn't trigger a needless timer deploy.

### Docs

- `docs/design.md` section 6: replace the pipeline description with what was built, including "main is what's live" and the published-date label.
- `docs/deploy.md` (from plan 7): what runs automatically, how to run it by hand, how to read a failure, how to accept a smaller schedule, and how to roll back.

## Left to the builder

- The follow-up timer interval, and the labels' names and formats (labels allow only lowercase letters, digits, `_` and `-`).
- Whether the deploy steps live in the workflow file or in a script the workflow calls. A script that both the workflow and `scripts/deploy.sh` share is preferred where they overlap.
- Pinning third-party actions to commit IDs, and the exact roles that give the deploy account the access described above and no more.
- How the Workload Identity pool, provider and deploy account are created: added to `scripts/setup-gcp.sh` (preferred, since it is already idempotent) or a second setup script. Each step that creates something is confirmed with Carol before it runs.
