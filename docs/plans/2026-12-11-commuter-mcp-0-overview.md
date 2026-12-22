# Commuter MCP Server: Plan Overview

**Goal:** Build the `chicago-commuter-mcp` server so it runs locally end to end: five rider-question tools over Streamable HTTP, backed by a SQLite schedule built from the GTFS zip and by the live GTFS-realtime feeds.

**Architecture:** Layered, with dependencies pointing inward: thin MCP tool handlers call services, services depend on immutable domain objects and three ports (`Clock`, `RealtimeFeed`, `ScheduleRepository`), and adapters implement the ports. One tool registry builds every response envelope, and one composition root wires everything.

**Tech Stack:** Python 3.13, uv, MCP Python SDK 2.x (`MCPServer`), Starlette and uvicorn (bundled with the SDK), httpx, `gtfs-realtime-bindings`, pydantic-settings, SQLite (standard library), pytest with pytest-asyncio.

**Spec:** `docs/design.md`. Read it before starting; the plans argue from it.

**Out of scope (a later plan):** container image, Cloud Run deploy, Secret Manager, the GitHub Actions schedule job, and the claude.ai connection test.

## The plans

The work is split into five plans. Each one ends with a passing test suite and makes one commit per task.

| Plan | File | Covers | Tasks | Commits | Needs |
| --- | --- | --- | --- | --- | --- |
| 1 | `2026-12-11-commuter-mcp-1-foundation.md` | Foundation | 1, 2, 3, 4, 5 | 5 | None. |
| 2 | `2026-12-11-commuter-mcp-2-schedule.md` | Schedule Data | 6, 7, 8 | 3 | Plan 1 (Foundation). |
| 3 | `2026-12-11-commuter-mcp-3-realtime.md` | Realtime Feeds | 9, 15 | 2 | Plan 1 (Foundation). Independent of Plan 2; the two can be done in either order. |
| 3b | `2026-12-13-commuter-mcp-3b-realtime-hardening.md` | Realtime Hardening | 17, 18, 19 | 3 | Plan 3. |
| 4 | `2026-12-11-commuter-mcp-4-services.md` | Services | 10, 11, 12 | 3 | Plan 1 (Foundation) and Task 8 from Plan 2 (station lookup). Plan 3 (for Task 12's decoder change); the tests use `InMemoryFeed`. |
| 5 | `2026-12-11-commuter-mcp-5-tools-and-server.md` | Tools and Server | 20, 13, 14, 16 | 4 | Plans 1, 2, 3 and 4. |
| 6 | `2026-12-18-commuter-mcp-6-line-filter.md` | Line Filter | 21, 22 | 2 | Plans 1 to 5. |
| 7 | `2026-12-18-commuter-mcp-7-deploy-from-mac.md` | Deploy from the Mac | 23, 24, 25, 26, 27 | 5 | Plans 1 to 6. |
| 8 | `2026-12-18-commuter-mcp-8-deploy-automation.md` | Deploy Automation | 28, 29, 30, 31, 32, 33 | 6 | Plan 7, built and deployed. |
| 9 | `2026-12-20-commuter-mcp-9-service-checks.md` | Service Checks | 34, 35, 36, 37 | 4 | Plan 8, built and deployed. |
| 10 | `2026-12-20-commuter-mcp-10-tidy-ups.md` | Tidy-ups | 38, 39 | 2 | Plan 9. |
| 11 | `2026-12-22-commuter-mcp-11-schedule-counts.md` | Schedule Counts on the Service | 40, 41 | 2 | Plan 10. |

Plans 2 and 3 do not depend on each other. Plan 4 needs Plan 1 and the station lookup from Plan 2. Plan 5 needs all four before it.

This file is reference material, not a plan to execute. It holds what all five plans share, so it is written once.

## Global Constraints

- Python `>=3.13`. Dependencies: `mcp>=2.3,<3`, `httpx`, `gtfs-realtime-bindings`, `pydantic-settings`. Dev: `pytest`, `pytest-asyncio` (`asyncio_mode = "auto"`).
- Package name `commuter_mcp`, under `src/`. Run everything through `uv run`.
- Write each test before the code it covers. No test touches the network.
- Test data is synthetic: made-up stations, lines and trains. Never check in data copied from the upstream feeds.
- The upstream agency's name never appears under `src/`. It may appear in `.env`, `.env.example`, docs and tests.
- American spelling in code, comments, copy and commit messages.
- Every time that leaves a service is a `TimeReading`. A bare `datetime` in tool data is a bug.
- Every domain value object is `@dataclass(frozen=True, slots=True)`.
- All datetimes are timezone-aware, in the zone from `Settings.agency_timezone` (default `America/Chicago`).
- Tool names: `next_trains`, `train_status`, `line_status`, `train_location`, `find_station`.
- Tool descriptions never contain: `accurate`, `accuracy`, `complete`, `timely`, `reliable`, `guaranteed`, `official`.
- Realtime time-to-live is 30 seconds and never lower. Upstream timeout 5 seconds. Maximum age of a last good entry 5 minutes.
- Commit after each task. End every commit message with the attribution lines the session provides.

## File Structure

```
pyproject.toml
.env.example
src/commuter_mcp/
  settings.py              Settings: every environment variable, validated once
  domain/errors.py         DomainError, NotFound, Ambiguous, Unavailable
  domain/model.py          value objects and ToolResult
  domain/service_day.py    ServiceDay
  domain/service_calendar.py  ServiceCalendar
  ports.py                 Clock, RealtimeFeed, ScheduleRepository
  services/station_lookup.py
  services/departures.py   next_trains and train_status
  services/line_status.py
  services/train_location.py
  adapters/upstream_ids.py     the only agency-specific ID parsing
  adapters/system_clock.py
  adapters/caching_feed.py     CachingRealtimeFeed
  adapters/protobuf_feed.py    decode functions and the HTTP client
  adapters/sqlite_schedule.py  SqliteScheduleRepository
  schedule/schema.py       SQLite layout, shared by builder and repository
  schedule/build.py        GTFS zip to SQLite, sanity checks, CLI
  tools/registry.py        ToolRegistry, envelope, JSON conversion
  tools/handlers.py        the five tool handlers
  app.py                   composition root and ASGI app
tests/
  doubles.py               FixedClock, InMemoryFeed, InMemorySchedule, builders
  conftest.py              fixture zip and built SQLite file
  fixtures/gtfs/*.txt      hand-built GTFS files
  domain/ services/ adapters/ schedule/ tools/   one test file per source file
  test_requirements.py     section 2 rules for every tool
  test_app.py              HTTP tests
  test_source_scan.py      agency name scan
```

## Shared test fixture

`tests/fixtures/gtfs/` holds hand-written GTFS text files. Write them in the upstream style, with a space after each comma, so the builder's stripping is exercised. There is no `feed_info.txt`.

| File | Rows |
| --- | --- |
| `stops.txt` | `CENTRAL` Central Terminal; `NORTHGATE` North Gate; `NORTHFIELD` Northfield; `LAKESIDE` Lakeside; `HARBOR` Harbor Point |
| `routes.txt` | `RED` Red Line; `BLUE` Blue Line |
| `calendar.txt` | `WK` Monday to Friday; `WE` Saturday and Sunday; both `20270104` to `20271231` |
| `calendar_dates.txt` | `WK, 20270705, 2` (removed); `WE, 20270705, 1` (added) |

Trips (`direction_id` 1 is inbound, toward `CENTRAL`):

| `trip_id` | Service | Direction | Stops and times |
| --- | --- | --- | --- |
| `RED_RD100_V1_A` | `WK` | 1 | NORTHFIELD 17:00:00, NORTHGATE 17:10:00, CENTRAL 17:30:00 |
| `RED_RD101_V1_A` | `WK` | 0 | CENTRAL 17:40:00, NORTHGATE 18:00:00, NORTHFIELD 18:10:00 |
| `RED_RD103_V2_A` | `WK` | 0 | CENTRAL 18:40:00, NORTHGATE 19:00:00, NORTHFIELD 19:10:00 |
| `RED_RD199_V1_A` | `WK` | 0 | CENTRAL 24:40:00, NORTHGATE 25:00:00, NORTHFIELD 25:10:00 |
| `BLUE_BL100_V1_A` | `WK` | 0 | CENTRAL 17:45:00, LAKESIDE 18:05:00, HARBOR 18:20:00 |
| `BLUE_BL102_V1_A` | `WK` | 1 | HARBOR 17:05:00, LAKESIDE 17:20:00, CENTRAL 17:50:00 |
| `RED_RD901_V1_A` | `WE` | 0 | CENTRAL 10:00:00, NORTHGATE 10:20:00, NORTHFIELD 10:30:00 |

Train number 100 is on both lines on purpose. The default test time is Wednesday `2027-03-10T17:15:00` Central (`NOW` in `tests/doubles.py`).
