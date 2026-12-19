# Commuter MCP, Plan 6: Line Filter

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let `next_trains` filter by line, and let every tool that takes a line accept the common ways riders say it.

**Architecture:** All line inputs already go through `resolve_line` in `services/departures.py`, so looser matching goes there once (Task 21). `next_trains` then gains a `line` parameter that resolves through it and filters the merged departures (Task 22).

**Tech Stack:** Python 3.13, pytest with pytest-asyncio, the MCP Python SDK 2.3.0 (through the existing registry).

**Spec:** `docs/specs/2026-12-18-line-filter-design.md`, approved December 18, 2026. `docs/design.md` is the project spec.

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` (sample data under "Shared test fixture": lines `RED` "Red Line" and `BLUE` "Blue Line").

**Needs:** Plans 1 to 5.

**Tasks:** 21, 22. Task numbers run across all plans.

## Global Constraints

- American spelling in code, comments, docs and commit messages.
- The upstream agency's name never appears under `src/`. Test data is synthetic: never use real line names or IDs in tests.
- Write each test before the code it covers. No test touches the network.
- pytest runs with `filterwarnings = ["error"]`; output must be clean.
- Tool descriptions never contain: `accurate`, `accuracy`, `complete`, `timely`, `reliable`, `guaranteed`, `official`.
- Every domain error lists the sources it read; line errors list the schedule.

## Review Focus

1. A line input that is blank, whitespace or only punctuation ("--"). Expected: `not_found` listing every line ID. Task 21.
2. A phrase that fits several lines at the same tier ("north"). Expected: `ambiguous` listing their IDs, sorted; never a silent pick. Task 21.
3. An exact name that is also the start of a longer name ("Prairie North" vs "Prairie Northwest"). Expected: the exact one. Task 21.
4. A line that doesn't serve the station. Expected: `not_found` naming both, listing the station's lines. Task 22.
5. `limit` with a line. Expected: counts only that line's trains. Task 22.

---

### Task 21: Looser line matching

**Files:**
- Modify: `src/commuter_mcp/services/departures.py` (`resolve_line`)
- Test: `tests/services/test_resolve_line.py` (create), `tests/services/test_train_status.py`

**Interfaces:**
- Produces: `resolve_line(schedule: ScheduleRepository, text: str) -> Line`, same signature as today. Raises `NotFound` (no match or blank; candidates are every line ID; sources are the schedule) or `Ambiguous` (several matches in the winning tier; candidates are their IDs, sorted; sources are the schedule).

Matching, from the spec: normalize the input, each line's ID and each line's name the same way (lowercase; every run of characters other than letters and digits becomes one space; trim). Try three tiers in order and use the first that matches any line:

1. **Exact:** the normalized input equals the normalized ID or name, either word for word or with all spaces removed.
2. **Inside the input:** the words of the line's name, or of its ID, appear in the input's words in order (not necessarily next to each other).
3. **Word starts:** each input word is the start of one of the name's words, in order.

- [ ] **Step 1: Write the failing tests.** In `tests/services/test_resolve_line.py`, a small stand-in schedule with made-up lines; `resolve_line` only calls `lines()` and `stamp()`.

```python
LINES = (Line("LK-N", "Lakeshore North"), Line("LK-W", "Lakeshore West"), Line("PR-N", "Prairie North"),
         Line("PR-NW", "Prairie Northwest"), Line("HX", "Harbor Express"))

class Lines:
    def lines(self): return LINES
    def stamp(self): return SourceStamp("schedule", NOW)

@pytest.mark.parametrize("text, line_id", [
    ("LK-N", "LK-N"), ("lk n", "LK-N"), ("lkn", "LK-N"), ("Lakeshore North", "LK-N"), (" prairie north ", "PR-N"),
    ("Lakeshore District North", "LK-N"), ("HX line", "HX"), ("Harbor Express Line", "HX"),
    ("lakeshore n", "LK-N"), ("harb", "HX"), ("prairie northw", "PR-NW")])
def test_matches(text, line_id):
    assert resolve_line(Lines(), text).id == line_id

@pytest.mark.parametrize("text, ids", [("lakeshore", ("LK-N", "LK-W")), ("north", ("LK-N", "PR-N", "PR-NW"))])
def test_a_phrase_that_fits_several_lines_is_ambiguous(text, ids):
    with pytest.raises(Ambiguous) as e: resolve_line(Lines(), text)
    assert e.value.candidates == ids and [s.name for s in e.value.sources] == ["schedule"]

@pytest.mark.parametrize("text", ["green", "", "  ", "--", "lakeshore express"])
def test_no_match_lists_every_line(text):
    with pytest.raises(NotFound) as e: resolve_line(Lines(), text)
    assert set(e.value.candidates) == {l.id for l in LINES} and [s.name for s in e.value.sources] == ["schedule"]
```

In `tests/services/test_train_status.py`, add `test_line_given_with_extra_words`: `train_status("100", "CENTRAL", line="the Red Line train")` returns the RED train.

- [ ] **Step 2: Run** `uv run pytest tests/services/test_resolve_line.py tests/services/test_train_status.py -v`. Expected: FAIL on the looser cases, the ambiguous cases and "the Red Line train".
- [ ] **Step 3: Implement** the tiers in `resolve_line`. Keep the normalizer a small module-level function next to it.
- [ ] **Step 4: Run** `uv run pytest`. Expected: PASS, including every earlier `resolve_line`, `line_status`, `train_status` and `train_location` test.
- [ ] **Step 5: Commit:** `feat: match lines by ID, name or the start of the name's words`.

---

### Task 22: `next_trains` takes a line

**Files:**
- Modify: `src/commuter_mcp/services/departures.py` (`next_trains`), `src/commuter_mcp/tools/handlers.py`, `docs/design.md`
- Test: `tests/services/test_next_trains.py`, `tests/tools/test_handlers.py`

**Interfaces:**
- Consumes: `resolve_line(schedule, text) -> Line` from Task 21.
- Produces: `DeparturesService.next_trains(station, to_station=None, direction=None, after=None, limit=5, line=None) -> ToolResult` (`line` is last, so existing positional calls keep working). The `next_trains` tool gains `line: str | None = None`.

Rules, from the spec:
- Resolve `line` after the station and `to_station`. If the line's ID is not in the station's `line_ids`, raise `NotFound(f"{station.name} is not on the {line.name}.", <station's line IDs>, <schedule stamp>)`.
- Keep only departures with that `line_id`, filtered alongside `direction` and before the start time, sort and `limit`.
- Nothing left: an empty list with the existing "No departures found." notice.

- [ ] **Step 1: Write the failing tests.** In `tests/services/test_next_trains.py` (`numbers` and `svc` exist there and in `tests/doubles.py`):

```python
async def test_line_keeps_only_that_lines_trains():
    assert numbers(await svc().next_trains("CENTRAL", line="blue")) == [("BLUE", "100"), ("BLUE", "100")]

async def test_limit_counts_only_the_lines_trains():
    assert numbers(await svc().next_trains("CENTRAL", line="Red Line", limit=2)) == [("RED", "101"), ("RED", "103")]

async def test_line_that_does_not_serve_the_station():
    with pytest.raises(NotFound, match="North Gate is not on the Blue Line.") as e:
        await svc().next_trains("NORTHGATE", line="BLUE")
    assert e.value.candidates == ("RED",) and [s.name for s in e.value.sources] == ["schedule"]

async def test_line_with_no_departures_left_gives_the_notice():
    r = await svc().next_trains("HARBOR", line="blue", direction="outbound")
    assert r.data["departures"] == [] and r.notices == ("No departures found.",)

async def test_ambiguous_line_passes_through():
    with pytest.raises(Ambiguous): await svc().next_trains("CENTRAL", line="line")
```

In `tests/tools/test_handlers.py`, add `test_next_trains_accepts_a_line`: through the `registry` fixture, `call("next_trains", {"station": "CENTRAL", "line": "blue"})` returns departures that are all `BLUE`.

- [ ] **Step 2: Run** `uv run pytest tests/services/test_next_trains.py tests/tools/test_handlers.py -v`. Expected: FAIL; `line` is not accepted.
- [ ] **Step 3: Implement** the service change and the handler parameter. Use this description for `next_trains`, verbatim: `Upcoming trains from a station, with scheduled times and live times where the live feed has them. Optionally filter by line, destination station, direction, or a start time (24-hour HH:MM). Station and line names or codes are both accepted.`
- [ ] **Step 4: Update `docs/design.md`.** In the tools table (section 7), add "optional `line`" to the `next_trains` inputs. Add one bullet in section 7: a line input accepts the line's ID, its name (extra words allowed), or the start of each word of its name; a phrase that fits more than one line gives an `ambiguous` error listing them. Bump "Last updated" to December 18, 2026.
- [ ] **Step 5: Run** `uv run pytest`. Expected: PASS, no warnings.
- [ ] **Step 6: Commit:** `feat: filter next_trains by line`.
