# Line filter for `next_trains`, and looser line matching

**Status:** approved December 18, 2026. Plan: `docs/plans/2026-12-18-commuter-mcp-6-line-filter.md`.

## Why

A rider asked for the next Milwaukee District North train from Union Station. `next_trains` has no line option, so Claude pulled 20 departures across all six lines that serve Union Station and picked out the MD-N ones. A line option makes that one call that returns only what was asked for, and the wanted train can no longer fall outside the 20.

The rider also said "Milwaukee District North", but the schedule names that line "Milwaukee North". Line matching is exact today (ID or full name, ignoring case), so that request would fail and cost a second call. Riders say line names many ways, so matching gets looser for every tool that takes a line.

## Goals

- `next_trains` takes an optional `line` and returns only that line's departures.
- Every tool that takes a line (`next_trains`, `train_status`, `line_status`, `train_location`) accepts the common ways of saying it: the ID ("MD-N", "md n"), the full name, the name with extra words ("Milwaukee District North", "Red Line"), or the start of the name's words ("milwaukee north", "rock").

## Non-goals and anti-goals

- No fuzzy or misspelling matching for lines. There are only about 11, and a wrong guess about a line is worse than asking.
- Never pick one line silently when a phrase fits several ("milwaukee", "north"). That is an `ambiguous` error listing the lines.

## Approaches

1. **Keep exact matching**, and have the tool descriptions say to pass the line ID. This is the smallest change, but it relies on the caller knowing the IDs, and a rider's phrase like "Milwaukee District North" still costs a failed call.
2. **Looser matching in the shared `resolve_line`** (picked). Every tool that takes a line gets it at once, through the one function they already share.

## Design

**Matching** (`resolve_line(schedule, text)`, in `services/departures.py`):

- Normalize the input, each line ID and each line name the same way: lowercase, with every run of characters other than letters and digits turned into a space. So "MD-N" and "md n" become the same words.
- Try three tiers in order and use the first tier that finds anything:
  1. **Exact:** the input equals a line's ID or name, compared word for word or with the spaces removed (so "mdn" matches "MD-N").
  2. **Name or ID inside the input:** every word of a line's name, or of its ID, appears in the input, in order, and the input may have extra words. "Milwaukee District North", "Red Line" and "BNSF line" match this way.
  3. **Word starts:** each input word is the start of one of the name's words, in order, as station lookup does. "milwaukee north", "rock" and "metra elec" match this way.
- If the winning tier finds exactly one line, that's the answer. If it finds several, raise `Ambiguous` listing their IDs, sorted. If nothing matches, or the input is blank, raise `NotFound` listing every line ID, as today. Both errors list the schedule in `sources`.
- Because exact matches win, "Union Pacific North" never comes back ambiguous with Union Pacific Northwest.

**`next_trains(station, to_station=None, direction=None, after=None, limit=5, line=None)`:**

- When `line` is given, resolve it after the station and `to_station`.
- If the line doesn't serve the station (its ID isn't in the station's `line_ids`), raise `NotFound("<station name> is not on the <line name>.")`, listing the station's lines and the schedule in `sources`.
- Keep only departures on that line. Filter it alongside `direction`, before the start time, sort and `limit`, so `limit` counts only that line's trains.
- If nothing is left, return an empty list with the "No departures found." notice, as today.

**Tool:** the `next_trains` handler gains `line: str | None = None`. Its description adds "or line" to the filters it lists. The description still contains none of the banned words.

**Spec:** the tools table in `docs/design.md` adds the optional `line` to `next_trains`, and a short note says line inputs accept an ID, a name or the start of the name's words, with an `ambiguous` error when a phrase fits more than one line.

## Amended after the final review (December 18, 2026)

Trying rider phrases against the real line names showed common forms still failing. Matching now also:

- ignores the filler words "the", "line", "lines", "train" and "trains", unless they are all the input has;
- joins two neighboring words when together they make a word of some line's name ("North West");
- has a tier between 2 and 3 where each input word is one of the line's ID words or a whole word of its name, in order ("UP North"). It picks a line only when exactly one fits; otherwise tier 3 decides, so an ambiguity still lists every line a phrase could mean;
- in tier 3, also accepts the line's ID words, and a single letter only matches a whole word;
- ignores the words of the agency's name, in the input and in line names, so the agency's name alone gives `not_found` instead of picking the one line whose name starts with it. The schedule build saves the names from `agency.txt` in the schedule file's `meta` table; a file built before this has none and matches as before until it is rebuilt. Carol chose this over a setting in `.env` on December 18, 2026.

## Left to the builder

- Tests against the sample lines (Red Line and Blue Line), covering: a line given to `next_trains`, a line that doesn't serve the station, each matching tier, a tie that is ambiguous, and blank input. Plus one test that shows "red" now finds the Red Line in `train_status`.
- Where the normalizing helper lives. It is shared with nothing else today.
