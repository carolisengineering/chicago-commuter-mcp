# Timer Times: Design

**Status:** Carol asked for this fix on December 24, 2026, chose not to discuss the approach first ("Dive in"), and left the choices to the builder. Plan: `docs/plans/2026-12-24-commuter-mcp-12-timer-times.md`.

**Builds on:** `docs/specs/2026-12-18-deploy-automation-design.md` (plan 8), which set the timer.

## Why

The Deploy timer, `30 1,5,9,13,17,21 * * *` UTC, asks for 6 runs a day. From December 19 to 24, 2026, GitHub ran 15 timer runs, about 3 a day. Only the 01:30 runs started on time (within 8 minutes). The rest started 1 to 3 hours late, and the 05:30 and 09:30 runs usually came as one run at about 12:30 to 12:50 UTC.

All 15 runs found nothing to deploy, because the schedule did not change in that time, so no rider has been affected yet. But on a day when the schedule does change, it would go live at about 6:30 to 7:00 AM Central, after the morning rush has started. A broken service or feed would also be reported later than `docs/deploy.md` says ("within about 4 hours").

## Goals

- On most days, a timer run starts after the 3:00 AM Central publish and before 5:00 AM Central (11:00 UTC in standard time, 10:00 UTC in daylight time).
- The docs describe what GitHub actually does, not what the timer asks for.

## Non-goals and anti-goals

- **Not here:** changes to the deploy scripts, the server, Google Cloud, or any GitHub setting.
- **Anti-goal:** a timer so frequent that a broken feed sends a flood of failure emails. Each failed run sends one email.
- **Anti-goal:** the old plans and specs rewritten. They record what was decided then.

## Approaches

1. **Move the minute and add morning runs on GitHub's timer (the builder's call):** run at :17 instead of :30, and add runs at 10:17 and 11:17 UTC. GitHub's documentation says runs are delayed most at busy times, such as the start of every hour. This costs nothing (Actions minutes are free in a public repo) and changes one line. GitHub still promises nothing, so it may help only partly.
2. **Trigger the workflow from Google Cloud Scheduler:** on time, but it needs a GitHub token stored in Secret Manager, which expires and has to be renewed, plus a new scheduler job. That is more to set up than the problem is worth while no rider has been affected.
3. **Only fix the docs:** honest, but the morning refresh stays after the rush starts.

Picked: 1, with the doc changes from 3. If a week of runs shows no improvement, choosing 2 or accepting the delay is Carol's decision.

## Design

- **Cron:** `17 1,5,9,10,11,13,17,21 * * *` UTC. That is 8 runs a day: 09:17, 10:17 and 11:17 UTC follow the publish (08:00 UTC in daylight time, 09:00 UTC in standard time), and the others are about 4 hours apart.
- **Failure emails:** if the service is broken all day, 8 a day instead of 6.
- **`docs/deploy.md` and `docs/design.md`:** give the new cron and the reason for :17, and say that GitHub starts timer runs late or skips them, with the measured December numbers. Replace "GitHub emails within about 4 hours" with a statement that does not promise a time.
- **Check after merge:** for about a week, list the timer runs with `gh run list --workflow deploy.yml --event schedule`. Success: on most days, a run starts before 11:00 UTC. Report the result to Carol either way.
