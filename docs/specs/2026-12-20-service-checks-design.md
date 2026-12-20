# Service Checks: Design

**Status:** approved by Carol, December 20, 2026. Plan: `docs/plans/2026-12-20-commuter-mcp-9-service-checks.md`.

**Builds on:** `docs/specs/2026-12-18-deploy-automation-design.md` (plan 8), whose timer, `check_live` and cleanup policy this changes, and `docs/design.md` sections 4, 7, 8 and 11.

## Why

Plan 8 left four gaps, found while using the live service on December 20, 2026:

1. A timer run with nothing to deploy never contacts the live service, so a service or feed key that breaks between deploys goes unnoticed.
2. A departure with no live time says `status: "running"`, which a model can repeat to a rider as "your train is running" when the server only knows it is scheduled.
3. The registry keeps only the 2 newest images, which limits rollback to one revision back.
4. Two things are invisible in the logs: how the feed marks a canceled train (still an open decision in `docs/design.md` section 12), and why a feed was turned down as too old.

## Goals

- Every timer run checks the live service and one live feed; a failure fails the run, so GitHub emails Carol.
- A departure's status says what the server knows: scheduled only, live, canceled or skipped.
- The registry keeps the 4 newest images.
- The logs show unusual trips in the trip updates feed, and every stale-feed rejection with its reason.

## Non-goals and anti-goals

- **Not here:** Google Cloud uptime checks or alerting, Slack or other notifications, checking every feed or every tool, CTA or Pace support.
- **Anti-goal:** a line name or the agency's name under `scripts/` (the existing rule).
- **Anti-goal:** printing a reply body, a feed URL or the feed key in any check or log line.
- **Anti-goal:** a log line on every fetch of a normal feed. The new lines appear only when there is something unusual.

## Approaches

The main choice was where the health check runs.

1. **On the GitHub timer (picked by Carol, December 20, 2026):** the timer already runs about every 4 hours and already emails Carol when a run fails. It is free and needs no new Google Cloud setup. It notices a break within hours, not minutes.
2. **A Google Cloud uptime check with an alert policy:** notices a break within minutes, but needs new Google Cloud setup and an email channel, and wakes the service many times a day.
3. **Both:** the most coverage, and the most to maintain, for a free hobby service.

For the status, the choice was between a new `scheduled` value (picked) and a notice on the response. A notice applies to the whole response, while a status belongs to each departure, so a list with some live and some scheduled trains stays clear.

## Design

### 1. Health check on every timer run

- `check_live` in `scripts/deploy-lib.sh` gains a feed check after the tool count check:
  1. Call `line_status` with a blank `line`. The `not_found` reply lists every line ID in `candidates`. Take the first.
  2. Call `line_status` with that ID. A reply with `data` passes. A reply whose `error.kind` is `unavailable` waits 60 seconds and tries once more, then fails. Any other reply fails.
- Messages name what broke, without printing a reply body:
  - success: `Live check: https://HOST/mcp lists 5 tools, and the alerts feed answered.`
  - feed failure: `error: the live service answered, but its alerts feed is unavailable (checked twice, 60 seconds apart).`
  - other failures keep plan 8's wording, plus one line for a reply the check cannot read.
- Reading the replies is done by new subcommands in `scripts/deploy_steps.py`, tested like the existing ones.
- `scripts/ci-deploy.sh`: the "nothing to deploy" path runs `check_live` on `service_host` before it exits. It fails the run when the check fails.
- Every deploy, from the Mac or from GitHub, already runs `check_live`, so it gets the feed check too.

### 2. Departure status

- `DepartureStatus` becomes `scheduled`, `running`, `canceled` or `skipped`. The default is `scheduled`.
- The departures service sets `running` only when it lays a live time over the departure. `canceled` and `skipped` are unchanged.
- The change applies wherever a `Departure` appears: `next_trains` and `train_status`.
- `docs/design.md`: update the `Departure` row in section 4 and the failure table in section 8 so the status values match.

### 3. Keep 4 images

- `scripts/setup-gcp.sh`: the cleanup policy's keep rule becomes `keep-newest-4` with `keepCount: 4`. The step title and comments say 4.
- At about 93 MB an image, 4 images stay under the registry's 0.5 GB of free storage.
- `docs/deploy.md`: every mention of 2 images becomes 4.
- Applying it to the live registry means rerunning `scripts/setup-gcp.sh`, a Google Cloud change made in the main session after Carol approves it.

### 4. Logging

- **Unusual trips:** when the trip updates decoder in `adapters/protobuf_feed.py` reads a message with any of the following, it logs one INFO line:
  - a trip whose schedule relationship is anything other than scheduled (canceled, added, deleted and the rest), counted by value;
  - a stop marked skipped;
  - an entity marked deleted.
  The line gives the count of each kind and up to 5 train numbers. A normal feed logs nothing.
- **Stale feed:** when `CachingRealtimeFeed` turns down a snapshot because its own timestamp is more than `max_stale` old, it logs a WARNING with the feed's name and the snapshot's age in seconds.
- Neither line contains a feed URL, the key or a reply body. `docs/design.md` section 11 lists both lines.

## Left to the builder

- The exact subcommand names in `deploy_steps.py`, and the test layout.
- How the 60-second wait is injected in tests, so the suite never sleeps.
- The exact wording of the unusual-trips log line, within the rules above.
