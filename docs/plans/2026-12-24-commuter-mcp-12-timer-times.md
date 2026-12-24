# Commuter MCP, Plan 12: Timer Times

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the Deploy timer off :30 and add morning runs, so a run usually starts before the morning rush. Make the docs say what GitHub actually does.

**Architecture:** One line in `.github/workflows/deploy.yml`, plus doc changes. No code.

**Spec:** `docs/specs/2026-12-24-timer-times-design.md`.

**Needs:** Plans 1 to 11.

**Tasks:** 42. Task numbers run across all plans.

## Global Constraints

- American spelling in docs and commit messages.
- Old plans and specs stay as they are.
- Pushing a change under `.github/workflows/` needs the `workflow` scope on the token.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

---

### Task 42: New timer times, and docs that match GitHub

**Files:** `.github/workflows/deploy.yml`, `docs/deploy.md`, `docs/design.md`.

- [ ] **Step 1:** In `deploy.yml`, change the cron to `"17 1,5,9,10,11,13,17,21 * * *"`.
- [ ] **Step 2:** In `docs/deploy.md`, "What runs automatically": give the new cron, which runs follow the publish, and why the minute is 17. Replace "GitHub emails within about 4 hours" and "GitHub may start timer runs late, or skip one, under load" with the measured behavior from the spec, without promising a time.
- [ ] **Step 3:** In `docs/design.md`, "Static schedule pipeline": the same cron and timing, briefly.
- [ ] **Step 4:** Check that no current doc still gives the old cron: `grep -rn '30 1,5,9' .github docs/deploy.md docs/design.md` prints nothing. Check that the workflow still parses: `uv run python -c "import yaml,sys; yaml.safe_load(open('.github/workflows/deploy.yml'))"`, or, if PyYAML is not installed, `ruby -ryaml -e 'YAML.load_file(".github/workflows/deploy.yml")'`.
- [ ] **Step 5:** Run the tests: `uv run pytest -q`. Expected: all pass (nothing tested changed).
- [ ] **Step 6:** Commit.

### After merge

- [ ] For about a week, run `gh run list --workflow deploy.yml --event schedule` daily. Success: on most days a run starts before 11:00 UTC. Report the result to Carol either way. If there is no improvement, she decides between Cloud Scheduler and accepting the delay.
