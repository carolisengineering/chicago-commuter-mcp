# Schedule Counts on the Service: Design

**Status:** approved by Carol, December 22, 2026. Plan: `docs/plans/2026-12-22-commuter-mcp-11-schedule-counts.md`.

**Builds on:** `docs/specs/2026-12-18-deploy-automation-design.md` (plan 8), which added the GitHub deploy and its sharp-drop check.

## Why

Every real deploy from GitHub downloads the whole live image (about 93 MB) from Artifact Registry. It does this only to read the previous schedule's station and departure counts for the sharp-drop check. A GitHub runner is on the internet, so Google bills the download as "Artifact Registry Network Internet Egress North America to North America". The three deploys on December 19 and 20 cost $0.03. Carol wants that charge to be zero, not just smaller.

## Goals

- A GitHub deploy reads the previous counts from the Cloud Run service's labels and downloads nothing from the registry.
- The sharp-drop check behaves exactly as before: same thresholds, same messages, same `--accept-smaller` escape.
- Deploys from the Mac and from GitHub both write the counts.

## Non-goals and anti-goals

- **Not here:** changes to the image, the server, the thresholds, the registry's cleanup policy, or any Google Cloud or GitHub setting.
- **Anti-goal:** a deploy that skips the sharp-drop check without `--accept-smaller` because the counts are missing or unreadable.
- **Anti-goal:** printing the service's settings (`service.json`), a feed URL or the feed key (the existing rule).

## Approaches

1. **Counts as service labels (picked by Carol, December 22, 2026):** two more labels beside `schedule-published` and `commit`. No download at all, so the charge goes to zero, and deploys run faster.
2. **Download only the schedule's image layer:** about 3 MB per deploy, roughly 30 times less but not zero. It also needs code that talks to the registry directly.
3. **Keep the schedule file in GitHub's storage between deploys:** free, but GitHub deletes stored files after 90 days, and a deploy from the Mac leaves GitHub's copy out of date.

## Design

### Labels

- `schedule_labels` in `scripts/deploy_steps.py` adds `schedule-stations=N` and `schedule-departures=N`, counted from the schedule file being deployed. Both deploy scripts already set labels through it, so both get the counts.
- `gcloud run deploy --update-labels` replaces these values on every deploy through either script, so they describe the live image's schedule. A deploy by other means leaves the old values in place.

### Reading them back

- A new `deploy_steps.py previous-counts --service-json PATH` subcommand prints `STATIONS DEPARTURES` when both labels are present and are whole numbers greater than 0. Otherwise it prints nothing and still exits 0.
- `scripts/ci-deploy.sh` step 3 calls it. When it prints counts, the script passes them to the build as `--previous-stations N --previous-departures N` and never runs `docker pull`, `docker create` or `docker cp`.
- When it prints nothing, the script prints one line, `The service has no schedule-count labels; reading the previous schedule from the live image.`, and downloads the image exactly as it does today, with the same failure message. This happens once, on the first deploy after this change, because the live service does not have the labels yet.

### The build (`src/commuter_mcp/schedule/build.py`)

- `main` gains `--previous-stations N` and `--previous-departures N`. They must be given together and must be whole numbers greater than 0. Otherwise argparse exits with code 2.
- When they are given, the sharp-drop check compares against these counts instead of the file at `--out`, and the `--accept-smaller` note shows them as the "was" values.
- Without them, nothing changes. `scripts/deploy.sh` on the Mac keeps comparing against the local file.

### Docs

- `docs/deploy.md` and `docs/design.md` §9 say where the previous counts come from, that the image download is only the fallback, and why: internet transfer from the registry is billed.

## Left to the builder

- How the build passes the counts to `check_schedule`, for example a small counts type or the existing summary type.
- Test names and layout.
