# Realtime feed hardening: design

**Status:** approved December 13, 2026; built in plan 3b (PR #7), December 14, 2026.

**Parent spec:** `docs/design.md`. This document covers one follow-up to plan 3 (Realtime Feeds, PR #6).

## Intent

The plan 3 final review left 14 open items in the two realtime adapters. This design gives every one of them an outcome, so none survives only as a review note: seven are fixed in the adapters, five are written into plans 4 and 5, and two need no code.

## Goals

- A caller that disconnects mid-fetch never costs other riders their live data.
- A slow or oversized upstream response cannot hold a feed's refresh open.
- One bad entity does not discard a whole feed.
- Every item that is not built here has a named home in a later plan.

## Non-goals

- No change to the domain model (`StopUpdate`, `Alert`, `TripUpdate`). Those changes go to plan 4.
- No logging. Plan 5 adds it.
- No change to the 30-second polling limit or the 5-minute maximum age.

## Anti-goals

- Fetching a feed more often than the time-to-live, for any reason, including a canceled caller.
- Serving a snapshot that is mostly malformed as if it were a healthy, empty feed.

## Constraints

- The polling limit in `docs/design.md` section 5 stays binding: at most one upstream request per feed per time-to-live.
- The overview's global constraints still apply (tests first, no network in tests, synthetic data, American spelling, no agency name under `src/`).
- `Unavailable` messages stay plain and never include the token, the URL or upstream error text.

## Approaches considered for the refresh

| Approach | Trade-off |
| --- | --- |
| **1. One refresh task per feed, in the cache** (chosen) | Callers wait on a shared background task through a shield, so a caller's cancellation never stops the fetch. The task is the "one at a time" rule, so the per-feed lock goes away. Costs a rewrite of `_get` and a new constructor argument. |
| 2. Keep the lock, shield only the fetch call | Smaller diff, but a canceled caller releases the lock while the fetch still runs, so its result needs a callback to be stored and a second fetch can start beside it. |
| 3. Deadline only, no shield | Smallest change. The 30-second gap after a canceled request on an empty cache stays. |

Carol chose approach 1 on December 13, 2026.

## Design

### Cache (`adapters/caching_feed.py`)

- **Refresh task.** Each feed entry holds the last good fetch, the time of the last attempt, and the refresh task in flight, if any. A read that finds no fresh snapshot joins the running task or, if the last attempt is at least one time-to-live old, starts one. Callers wait with `asyncio.shield`. The per-feed lock is removed.
- **Deadline.** The task runs the inner fetch under `asyncio.timeout(fetch_timeout)`. A timeout counts as a failed refresh, the same as `Unavailable`. Constructor: `CachingRealtimeFeed(inner, clock, ttl, max_stale, fetch_timeout)`, all three durations as `timedelta`.
- **Cancellation.** A canceled caller stops waiting; the fetch finishes and its result is stored. The next caller within the time-to-live gets that snapshot with no extra upstream request. The attempt time is still stamped before the fetch starts.
- **Unexpected errors.** An exception from the inner feed that is not `Unavailable` or a timeout reaches every caller waiting on that refresh. Later callers within the time-to-live get `Unavailable`, as today.
- **Inner error as the cause.** When a refresh fails and the cache raises its own `Unavailable`, the inner error is chained as `__cause__`. The rider-facing message does not change.
- **Unchanged:** the freshness rule, the last good entry, and the check that refuses a snapshot whose own stamp is 5 minutes old or more.

### Decoder and client (`adapters/protobuf_feed.py`)

- **Malformed entity.** An entity that fails to read (bad `start_date`, out-of-range time) is skipped and the rest are returned. The whole feed is `Unavailable` when the bytes do not decode, the header timestamp is missing or out of range, or at least one entity of the feed's kind was malformed and none could be read. This replaces plan 3's rule that any parse failure fails the feed.
- **Deleted entities.** An entity with `is_deleted` set is skipped.
- **Alert language.** For header, description and URL: the first `en` translation (including `en-US` and similar), then the first with no language, then the first of any.
- **Size cap.** The body is read as a stream and abandoned with `Unavailable` once it passes 10 MB (a module constant). The client asks for an uncompressed body and reads it as sent, so the cap counts the bytes that arrive (Carol's choice, December 14, 2026, after the final review found a compressed body could expand past the cap).

### No code

- **Clock skew.** If the instance clock ran more than 5 minutes ahead of the feed's clock, live data would be refused. Any allowance weakens the age check, so this is recorded in `docs/design.md` as a known limit.
- **Agency-name scan test.** Already specified in plan 5, Task 16.

### Written into later plans

| Item | Home | What is added |
| --- | --- | --- |
| Alert `active_period` ignored | Plan 4, Task 12 | `Alert` gains its active periods, the decoder fills them, and `line_status` leaves out alerts not in effect now. |
| 401 or 403 looks like an outage | Plan 5, Task 16 | Logging setup; the client logs a non-200 status as a warning, without the token or URL. |
| No logging in the adapters | Plan 5, Task 16 | Also logs the count of skipped entities and the chained cause of a failed refresh. |
| Total deadline wiring | Plan 5, Task 16 | `create_app` passes `settings.upstream_timeout_seconds` as `fetch_timeout`. The `httpx` client keeps its per-phase timeout. |
| `delay`-only stop updates | Plan 5, Task 16, step 5 | Added to the real-feed check. Built only if the live feed sends them. |
| After-midnight service date | Plan 5, Task 16, step 5 | Added to the real-feed check. Built only if the live feed omits `start_date`. |

### Spec updates

`docs/design.md` section 6 gains the refresh task, the total deadline, the stamp-age check and the clock-skew limit. Section 8 gains a row for a feed with malformed entities.

## Calls made by Claude, not Carol

- The "every entity malformed" rule that turns an all-bad feed into `Unavailable`.
- The 10 MB cap.
- The order of the alert language fallback.
- Putting the `delay`-only and after-midnight items into plan 5's real-feed check instead of plan 4. The December 11 sample showed neither, and each needs a model change, so they are built only on evidence.
- Unexpected errors reach every waiter of a refresh, not only the caller that started it.

## Left to the builder

- How the refresh task's exception is retrieved when every waiter was canceled, so no "exception was never retrieved" warning appears.
- How the deadline is tested. It runs on the event loop's clock, not the `Clock` port, so the test needs a very short real timeout.
- Whether the entity readers return a skipped count or raise a private error for `_decode` to count.

## Delivery

One small plan in `docs/plans/`, on a new branch cut after PR #6 merges, with the edits to plans 4 and 5 and to `docs/design.md` in the same PR.
