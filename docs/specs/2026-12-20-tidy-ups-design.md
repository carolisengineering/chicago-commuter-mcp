# Tidy-ups: Design

**Status:** approved by Carol, December 20, 2026. Plan: `docs/plans/2026-12-20-commuter-mcp-10-tidy-ups.md`.

**Builds on:** `docs/specs/2026-12-20-service-checks-design.md` (plan 9), whose reviews left these items.

## Why

The plan 9 reviews left small items that were safe to defer. Two of them break promises the scripts make: `check_live` prints a second error line when curl cannot connect, and the dry run prints a "commit label" that is not the real label. The rest make the logs safer and the code and tests easier to read. Riders will not notice any of it.

## Goals

- The unusual-trips log line can never affect reading a feed, and can never carry raw control characters or long text from the feed.
- `check_live` prints exactly one stderr line on every failure, including a curl connection failure and a bad `LIVE_FEED_RETRY_SECONDS`.
- The dry run prints the label the deploy would set.
- The stray local branch `backup-before-rewrite` is gone.

## Non-goals and anti-goals

- **Not here:** new features, changes to Google Cloud or GitHub settings, changes to any message wording other than those listed below.
- **Anti-goal:** printing a reply body, a feed URL or the feed key anywhere (the existing rule).

## Approaches

1. **One small plan (picked by Carol, December 20, 2026):** two tasks, one PR, built natively with one whole-branch review.
2. **Fold into the next feature plan:** fewer PRs, but noisier diffs for the next real change.
3. **Leave them:** nothing is broken today, but the two broken promises stay.

## Design

### Server code (`src/commuter_mcp/adapters/protobuf_feed.py`)

- `_decode` calls its `inspect` hook inside a guard. Any exception from the hook logs one WARNING (`The unusual-trips check failed: <exception type>`) and decoding continues as if there were no hook.
- Train numbers in the unusual-trips line are made safe for a log: every character that is not printable is replaced with `?`, and each number is cut to 20 characters.
- When no train number was found, the line ends after the counts, with no `; trains` clause.

### Deploy scripts

- `post_mcp` in `scripts/deploy-lib.sh` sends curl's own error output to `/dev/null` and adds curl's exit code to its one message: `error: the request to https://HOST/mcp failed (curl exit N: no answer within 30 seconds, or a connection error).`
- `check_live` checks `LIVE_FEED_RETRY_SECONDS` before any request. A value that is not a whole number fails with `error: LIVE_FEED_RETRY_SECONDS must be a whole number of seconds.`
- `check_live` removes its temporary file in one place, not in each failure branch.
- `scripts/deploy_steps.py` gains a `commit-label` subcommand that prints `commit_label(commit)`. `scripts/deploy.sh` uses it for the `commit label:` line.
- The cleanup-policy comment in `scripts/setup-gcp.sh` is re-wrapped to the file's usual width.

### Tests

- The stale-last-good log test also checks the age (300 seconds).
- Two plan 9 status tests build `StopUpdate` and `TripUpdate` with named arguments, and pick train 101 by service date as well as number.

### The branch

`backup-before-rewrite` has the same files as main's commit for pull request #5. Its only difference is the `Claude-Session` lines that the history rewrite removed from commit messages. It exists only on Carol's Mac. The plan deletes it with `git branch -D` in the main session as its last step.

## Left to the builder

- How `check_live` keeps one cleanup path (a small failure helper, or a wrapper function).
- Test names and layout.
