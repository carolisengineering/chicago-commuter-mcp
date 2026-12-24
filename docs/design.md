# chicago-commuter-mcp — Design

Last updated December 18, 2026.

## 1. Overview

`chicago-commuter-mcp` is a hosted MCP server that answers commuter rail riders' questions, such as "when's the next train from my station?" or "is my 5:40 on time?". It combines the transit agency's GTFS static schedule with its GTFS-realtime feeds (trip updates, vehicle positions, service alerts). Its tools answer questions and it does not mirror raw feeds.

## 2. Requirements

Every tool and every response must adhere to these rules. Each rule is enforced in one place (see Internal Design) and checked by one test that covers every registered tool (see Testing).

- **Freshness:** every response lists each data source it used and when that source was last updated.
- **Live or scheduled:** every time in a response is labeled as live (from realtime data) or scheduled (from the static schedule).
- **Disclaimer:** every response includes the disclaimer string from config (see Secrets and config).
- **No accuracy claims:** tool descriptions and responses never say or imply the data is accurate, complete or timely.
- **No direct upstream access:** users never contact the upstream feeds. The server fetches and caches all data.
- **Read-only:** every tool is annotated `readOnlyHint: true`. The tools only read data, and the hint is required for listing in Claude's connector directory.
- **Open world:** every tool is annotated `openWorldHint: true`, set explicitly rather than left to the default. The tools return data from an outside system (the upstream feeds), so clients should treat results as external data.

Response envelope, shared by all tools:

| Field | Meaning |
| --- | --- |
| `sources` | One entry per data source used: `name` (`schedule`, `trip_updates`, `vehicle_positions` or `alerts`) and `last_updated` (ISO 8601, with time zone) |
| `disclaimer` | The configured disclaimer string |
| `notices` | Short plain-language notes about the response, such as "live data is unavailable; times are scheduled". Empty when there are none |
| `data` | The tool-specific result. Every time in it is an object with `time` and `source` (`live` or `scheduled`). Absent when `error` is present |
| `error` | In place of `data` when the tool could not answer: `kind` (`not_found`, `ambiguous` or `unavailable`), `message`, and optional `candidates` |

- There is no envelope-level live/scheduled field. The label lives on each time, so it cannot disagree with the times it describes.
- There is no single `last_updated`. A response that combines the schedule (published days ago) with a realtime feed (seconds old) reports both.
- Success and error results share this one envelope. An error that suggests station names has read the schedule, so it lists the schedule in `sources` like any other result (see Failure behavior).

## 3. Architecture

| Part | Choice |
| --- | --- |
| Language | Python |
| MCP library | Official MCP Python SDK, version 2 (`MCPServer`, which was named FastMCP in version 1) |
| Transport | Streamable HTTP, stateless mode, endpoint at `/mcp` |
| Auth | None (public server) |
| Host | Google Cloud Run, free tier, region `us-central1` |
| Packaging | Container image, with the processed schedule (a SQLite file) built in |

- **Stateless mode** because Cloud Run can send consecutive requests from one client to different instances.
- **Scaling:** min instances 0 (scale to zero when idle), max instances low (for example 2).
- **Cost guard:** a billing budget alert on the Google Cloud project, so a traffic spike or bug can't run up a bill.
- **Cold starts:** the first request after an idle spell waits for a cold start. Measured on December 19, 2026: about 6 s for the first request after scaling to zero (nearly all of it container start and Python import), and 0.1 s for the next one. The deploy uses Cloud Run's startup CPU boost.
- **No long-lived streams:** Cloud Run bills an instance for as long as any request is open, so anything that holds a request open keeps an instance running and stops scale to zero. The server therefore serves no long-lived streams (see section 10): no `subscriptions/listen` (protocol 2026-07-28), `GET /mcp` answered with 405 and `Allow: POST` (older versions), and a 60 s request timeout on the service (`--timeout 60`).

## 4. Internal design

**Layers**

Dependencies point inward: tools depend on services, services depend on the domain and the ports, and adapters implement the ports. The domain imports nothing from the other layers.

| Layer | Holds | Rules |
| --- | --- | --- |
| `tools/` | One thin MCP handler per tool | Validate input, call one service, return its result. No fetching, parsing or time math |
| `services/` | Four classes: departures, line status, train location, station lookup | Take their ports through the constructor. No HTTP, no file access, no MCP types |
| `domain/` | Value objects: `Station`, `Line`, `ServiceDay`, `ServiceCalendar`, `TimeReading`, `Departure`, `TripUpdate`, `VehiclePosition`, `Alert`, `SourceStamp`, `FeedSnapshot`. Also the domain errors | Immutable. No input or output of any kind |
| `ports/` | Interfaces: `ScheduleRepository`, `RealtimeFeed`, `Clock` | Expressed in domain types only |
| `adapters/` | Feed client, caching feed, schedule loader, system clock | The only code that knows about HTTP, protobuf, file formats or upstream ID formats |

- **One composition root.** Startup code builds the adapters, passes them to the services and registers the tools. Nothing else constructs an adapter.
- **`next_trains` and `train_status` share one departures service.** Both answer "what are the scheduled and live times for trains at this station", so that logic exists once.
- **Composition, not inheritance.** The services share collaborators, not behavior, so they have no common base class. Reuse comes from passing shared objects in. The only class hierarchy in the design is the domain errors (below).

**Ports**

Ports are Python `Protocol` classes. Signatures are proposals.

| Port | Methods | Notes |
| --- | --- | --- |
| `Clock` | `now()` | Returns a timezone-aware datetime in the agency's time zone |
| `RealtimeFeed` | `trip_updates()`, `vehicle_positions()`, `alerts()` | Each returns a `FeedSnapshot`: the parsed items plus the feed's `SourceStamp`. Each raises `Unavailable` when there is nothing usable to return |
| `ScheduleRepository` | `stations()`, `lines()`, `calendar()`, `departures(station, service_day, to_station=None)`, `lines_for_train(train_number, service_day)`, `stamp()` | `calendar()` returns the `ServiceCalendar`. `departures` returns scheduled `Departure` objects with no live time. `lines_for_train` returns the lines a train number runs on that day. `stamp()` returns the schedule's `SourceStamp` |

- `RealtimeFeed` is one interface with three methods, not three interfaces. One upstream client serves all three feeds with the same auth, and a three-method test double is still trivial to write.

**The cache is a wrapper around the feed**

- `CachingRealtimeFeed` implements the `RealtimeFeed` port and holds another `RealtimeFeed` (the upstream client) plus the `Clock`.
- All cache behavior lives in this one class: expiry, the shared per-feed refresh task and its deadline, the last good entry and its maximum age, and not retrying after a failure (see Caching and schedule pipeline).
- The composition root wraps the upstream client in it. Services receive a `RealtimeFeed` and cannot tell whether it is cached, and the upstream client knows nothing about caching.

**Collaborators**

| Service | Receives through its constructor |
| --- | --- |
| Station lookup | `ScheduleRepository` |
| Departures | `ScheduleRepository`, `RealtimeFeed`, `Clock`, station lookup |
| Line status | `ScheduleRepository`, `RealtimeFeed`, `Clock` |
| Train location | `ScheduleRepository`, `RealtimeFeed`, `Clock` |

- **Station lookup is a shared collaborator.** Services that take a station name or code resolve it through the station lookup service, which is passed to them. The `find_station` tool calls the same service directly. Name matching exists once. It tries, in order: an exact station code, name or configured alias; the start of each word; the same letters with different spacing; then fuzzy matching, which must score 0.75 or more to count as a match. Station aliases come from config, because they are specific to the agency.

**Domain errors**

- One base class, `DomainError`, with three subclasses: `NotFound`, `Ambiguous` and `Unavailable`. They map one-to-one to the envelope's error kinds.
- `NotFound` and `Ambiguous` carry optional candidates.
- Every domain error carries the stamps of the sources it read, in the order read and without duplicates; empty when it read none.
- The registration wrapper catches `DomainError` only. Any other exception is a bug and is left to surface as one.

**Key value objects**

| Object | Purpose |
| --- | --- |
| `TimeReading(time, source)` | A time plus its `live` or `scheduled` label. The only way a time leaves a service |
| `SourceStamp(name, last_updated)` | One data source and its freshness. Services return the stamps for the sources they read |
| `ServiceDay` | The schedule day a trip belongs to, which is not always the calendar day. Converts schedule times to real datetimes (see Time) |
| `ServiceCalendar` | Answers "which services run on this service day", from the calendar and its exceptions. Loaded by the `ScheduleRepository` |
| `Departure` | One train at one station: train number, line, direction, scheduled time, optional live time, and a status of `scheduled` (no live time), `running` (a live time from the feed), `canceled` or `skipped` |
| Train number | The number riders know, kept as plain text (not a class of its own, since it has no behavior). Not unique on its own: a train is identified by its line plus its train number. Read from the upstream feeds in one adapter function |
| `ToolResult(data, sources, notices)` | What every service returns. The envelope is built from it |

**Tool registration**

A single registration function is the only way to add a tool. It:

- sets `readOnlyHint: true` and `openWorldHint: true`;
- wraps the handler so its `ToolResult` becomes the response envelope, with the disclaimer from config;
- turns domain errors into error results (see Failure behavior);
- requires an example input for the tool, which the requirements test uses to get a sample response (see Testing).

Tool handlers never build the envelope or set annotations themselves, so a new tool meets the requirements in section 2 without any extra code.

**Time**

- **One clock.** Services get the current time from the `Clock` port, never from the system directly. Tests use a fixed clock.
- **One time zone inside.** Every time in the domain is a timezone-aware datetime in the agency's time zone (from config; `America/Chicago`). The feed adapter converts on the way in: the protobuf feed's POSIX timestamps become this type.
- **Service days.** GTFS stop times can run past `24:00:00`, and a trip after midnight belongs to the previous service day. `ServiceDay` owns this rule, including which service days are in progress at a given moment. Which services run on a service day, including the `calendar_dates` exceptions (added and removed service), is `ServiceCalendar`'s job.
- **Daylight saving changes.** GTFS times count from "noon minus 12 hours" on the service day. `ServiceDay` converts them to real datetimes, so the two days a year with a clock change are handled in one place.
- **Rider-supplied times** are not accepted as free text. The one time input, `after` on `next_trains`, is a strict 24-hour `HH:MM` in the agency's time zone, so "5:40" cannot be read as the wrong half of the day. `after` means today, unless that moment is more than 1 hour ago; then it means tomorrow. An evening rider asking for "06:00" means tomorrow morning, while a time that has only just passed still means today.

## 5. Data sources

| Feed | Contents | Refresh |
| --- | --- | --- |
| GTFS static | Stops, routes, trips, stop times, shapes, calendar (zip file) | Pre-processed by the schedule pipeline; see Caching and schedule pipeline |
| GTFS-realtime: trip updates | Delays and predicted times per trip | Fetched on demand, cached for the realtime time-to-live |
| GTFS-realtime: vehicle positions | Current train locations | Fetched on demand, cached for the realtime time-to-live |
| GTFS-realtime: alerts | Service alerts by line or stop | Fetched on demand, cached for the realtime time-to-live |
| Schedule "published" file | When the static schedule was last published | Checked several times a day by the pipeline |

- **Polling limit:** realtime data upstream updates every 30 seconds, so an instance never fetches a realtime feed more often than that. The time-to-live is one config value (see Secrets and config).
- **API version: the newer one** (decided December 11, 2026). The credential issued is a single token, which matches the newer API: protobuf only, sent as a Bearer token. The older API (JSON or protobuf, key plus secret with basic auth) is not used. Confirmed the same day with a live fetch: all three realtime feeds returned GTFS-realtime 2.0 protobuf with the token, and the static zip and "published" file downloaded with no auth.
- **One adapter.** A single `RealtimeFeed` adapter fetches protobuf with the Bearer token. If the API ever changes, the port keeps the change inside that one module.
- **Decoder:** `gtfs-realtime-bindings` (PyPI). Alert text prefers an English translation. Deleted entities are ignored.
- **Response size:** a realtime response body is capped at 10 MB. The client asks for it uncompressed (`Accept-Encoding: identity`) and reads it exactly as sent, so the cap counts the bytes that arrive and a small compressed body can never expand past it. A body compressed anyway does not decode, and the feed is treated as unreadable.
- **Joining realtime to the schedule:** match on line, train number and service day, not on the raw trip ID. A trip ID such as `BNSF_BN1260_V2_B` has four parts: line, a letter prefix plus the train number, a version, and a letter for the calendar period. The version and period parts change over time, so raw IDs can stop matching between the agency publishing a new schedule and the pipeline deploying it. In the schedule checked on December 11, 2026, line plus train number plus service identified exactly one trip in all 3,852 cases.

What the live feeds showed on December 11, 2026 (one evening's sample):

| Observation | Effect on the design |
| --- | --- |
| Realtime trips carry `start_date` | The service day for the join comes straight from the feed |
| The vehicle `label` is the train number, in trip updates and positions | Read the train number from the label. Parsing the trip ID is the fallback |
| Realtime trips have no `direction_id` | Direction comes from the schedule, where `1` is inbound and `0` is outbound |
| Some stop updates are marked `NO_DATA` | Treat those stops as having no live time (see Failure behavior) |
| Stop updates in the sample carried arrival times only | A live departure time may be missing; fall back to the live arrival time |
| Alerts are per line, with cause and effect both "unknown" | `line_status` reports the alert's header and description text. It cannot classify alerts by effect. It lists only alerts in effect now; an alert with no active periods is always in effect |
| Feed header timestamps were 29 to 44 seconds old | Matches the 30-second upstream update |
| No trip was marked canceled in the sample | How cancellations appear is still unseen (see Open decisions) |
- **Agency-specific parsing lives in the adapter.** Trip ID formats and station code conventions are upstream details. They are handled in one adapter module, and the rest of the code sees only train numbers and `Station`.

## 6. Caching and schedule pipeline

**Realtime cache**

- Implemented by `CachingRealtimeFeed` (see Internal design).
- In memory, per instance, one entry per feed, expiring after the realtime time-to-live.
- **One refresh at a time.** Each feed has one shared refresh task. Concurrent requests that arrive at expiry join it instead of each making an upstream fetch. Callers wait through a shield, so a canceled caller does not stop the fetch, and the other riders still get the live data it fetches.
- Each instance has its own cache. A fresh instance fetches again, which is fine: users still never reach the upstream feeds directly.
- Store the feed's own timestamp with each cached entry. It becomes that feed's `SourceStamp`.
- **Upstream timeout:** the refresh has a total deadline (default 5 seconds), in addition to the client's per-phase timeout, so a hung upstream cannot hold the refresh while requests queue behind it. A refresh that misses the deadline counts as a failed one.
- **Failures are cached too.** After a failed refresh, the instance does not try that feed again until one time-to-live has passed. Without this, every request during an outage would retry upstream and break the polling limit.
- **Last good entry:** keep it after it expires, for use when a refresh fails, but only up to a maximum age (default 5 minutes). Past that it is dropped, so old predictions are never served as `live` (see Failure behavior).
- **Stamp age check:** a snapshot whose own timestamp is at least the maximum age old is never served, even when it was just fetched.
- **Known limit:** an instance clock more than the maximum age ahead of the feed's clock would refuse live data. There is no allowance for this, because one would weaken the age check.

**Static schedule pipeline**

- **Main is what's live.** `.github/workflows/deploy.yml` downloads the GTFS zip, builds the schedule database, bakes it into the container image and deploys a new revision. It runs on a push to main, on a timer (`17 1,5,9,10,11,13,17,21 * * *` UTC), and from the Run workflow button. Every run tests first, through `test.yml`, and deploys only if they pass. `test.yml` also runs on every pull request. The server reads the data from the image at startup and makes no network call for it.
- Building into the image makes each schedule update atomic and versioned. Rolling back a bad schedule is rolling back a revision. A traffic switch is temporary; the durable rollback is reverting on main.
- **Schedule:** planned updates are published at 3:00 AM Central. The timer runs at 09:17, 10:17 and 11:17 UTC (after that publish, so that one run should start before the morning rush even when GitHub is late) and about every 4 hours otherwise, so an emergency change lands within hours. GitHub starts timer runs late or skips them under load, more so at the start of the hour, so the minute is 17. See `docs/deploy.md` for the measured delays.
- **Timer runs deploy only on a change.** The live service carries two labels: `schedule-published` (UTC, as `YYYYMMDDtHHMMSSz`) and `commit` (the first 40 characters of the commit ID, because Cloud Run label values allow at most 63 characters and this repo's IDs have 64). A timer run compares them with the "published" file and main's commit. If both match, it prints "Schedule and commit unchanged; nothing to deploy." and then runs the live check.
- **Previous build:** the sharp-drop check compares with the live schedule's station and departure counts, read from the service's `schedule-stations` and `schedule-departures` labels, so the run downloads nothing from the registry (internet transfer from it is billed). Only when those labels are missing does it pull the live image and read `/app/data/schedule.db`. If that image is gone (the registry keeps 4), the run fails with "could not pull the live image (deleted from the registry?); see the error above. If it is gone, run scripts/deploy.sh".
- **A CI deploy changes only the image and the labels.** All other settings stay as the last `scripts/deploy.sh` set them, so settings changes still go through that script. The run then sends all traffic to the new revision and runs the live check at the service's predictable host: `tools/list` must return five tools, and `line_status` about the first line must answer from the alerts feed. It tries once more after 60 seconds if the feed is unavailable.
- **Runs never overlap** (concurrency group `deploy`; GitHub keeps one waiting run, and a newer one replaces it).
- Output: stations with their codes and names (for fuzzy lookup), routes, service calendars with exceptions, and departures by station and service. The output also records the schedule's published timestamp, which becomes the `schedule` `SourceStamp`, and a schema version.
- **One schema module.** The pipeline and the server's `ScheduleRepository` adapter both import the same module that defines the output layout. The layout is written down once, and the server refuses to start on a schema version it does not know.
- **Output format: one SQLite file** (decided December 11, 2026). SQLite is in the Python standard library, gives indexed lookups by station and service with no custom file layout to design, and the file can be inspected with the `sqlite3` command. JSON files were carried over from an earlier plan to host on Cloudflare Workers, which has no file system; on Cloud Run that reason is gone. The choice sits behind the `ScheduleRepository` port, so it can change without touching the services.
- **Terminating trains:** the output marks each trip's last stop. `next_trains` leaves out trains that end at the station; `train_status` includes them.
- **"Published" file:** it sits beside the static zip, needs no auth, and holds one timestamp in Central time. The job compares it with the timestamp of its last build.
- **Parsing quirks:** the static files pad values with a space after each comma, so the job strips every field. There is no `feed_info.txt`; the "published" file is the only version marker.
- **Sanity checks before deploy.** The job fails, and deploys nothing, if the processed schedule looks wrong: no stations, no stop times, a calendar that does not cover today, a station or departure count that drops sharply from the previous build, or more than 1% of stop times naming a trip or stop the zip does not define. A missing column, a short row or an unreadable date, time or number also fails the build, with the file and line named. The sharp-drop check can be skipped only by a manual run with "Accept a schedule much smaller than the last one" checked (`accept_smaller_schedule`); every other check still runs. The Mac's `scripts/deploy.sh --accept-smaller` skips the same comparison.
- **Failures must be seen.** GitHub emails the person who triggered a failed run. For timer runs that is the person who last edited the schedule line. GitHub also turns off scheduled workflows in a public repo after 60 days without activity, so from day 50 a separate `keepalive` job opens one issue, "Deploy timer turns off soon".
- **Pipeline credentials:** the job signs in to Google Cloud with Workload Identity Federation (pool `github`, provider `github-main`), usable only from `carolisengineering/chicago-commuter-mcp` on `refs/heads/main`. The deploy account `commuter-mcp-deploy` has four resource-level grants and no access to the key. GitHub holds no secrets, only repository variables.
- **Mac deploys:** `scripts/deploy.sh` refuses unless the branch is main, the tree is clean and HEAD equals `origin/main`. `--allow-branch` overrides this and labels the commit `unreleased`, so the next timer run redeploys main.

## 7. Tools

These are the starting tools. Parameters are proposals.

| Tool | Answers | Service | Data used | Proposed parameters |
| --- | --- | --- | --- | --- |
| `next_trains` | "When's the next inbound train from my station?" | Departures | Schedule plus trip updates | `station`, optional `to_station`, optional `direction` (`inbound` or `outbound`), optional `after` (24-hour `HH:MM`, default now), optional `limit`, optional `line` |
| `train_status` | "Is my 5:40 on time?" | Departures | Schedule plus trip updates | `train_number`, `station`, optional `line` |
| `line_status` | "Is the UP-N running normally?" | Line status | Alerts | `line` |
| `train_location` | "Where is my train right now?" | Train location | Vehicle positions | `train_number`, optional `line` |
| `find_station` | Station name lookups with fuzzy matching | Station lookup | Schedule | `query` |

- **`train_status` reports, it does not judge.** It returns a train's scheduled and live time at a station. The server does not know where the rider is, so it does not say whether they will make the train. This also keeps the tool clear of the "no accuracy claims" rule.
- **No either/or parameters.** `train_status` takes a train number. A rider who knows only a departure time gets the train number from `next_trains` with `after`, which returns it with every departure.
- **Train numbers repeat across lines.** In the schedule checked on December 11, 2026, 161 of 770 train numbers appear on more than one line (for example, 100 on two lines). A train is identified by line plus number. `train_status` usually gets the line from `station`. When the number alone is not enough, the tool returns an `ambiguous` error listing the lines, and the caller repeats the call with `line`. `train_location` has no station, so it asks for `line` whenever the number runs on more than one line today. Every departure in `next_trains` results includes its line.
- **Line inputs are forgiving.** Every tool that takes a line accepts its ID ("MD-N", "md n"), its name, the name or ID with extra words ("Milwaukee District North"), an ID word with name words ("UP North"), or the start of each word of its name ("milw north", "rock"). Filler words ("the", "line", "train") are ignored, and a direction split in two ("North West") is joined. A single letter never picks a line by the start of a word. Words of the agency's name, which the schedule build saves from the schedule's agency file, are ignored, so the agency's name alone never picks one of its lines. An exact ID or name always wins. A phrase that fits more than one line returns an `ambiguous` error listing them, and `next_trains` returns `not_found` for a line that doesn't serve the station.
- **Which run:** a train number on a line runs once per service day. `train_status` reports the run in progress, or the next one if none is in progress, and states its service date in the result.
- **Canceled and skipped trains are shown, not hidden.** A departure the realtime feed marks canceled, or a stop it marks skipped, appears in results with that status.
- **Direction:** every departure is labeled inbound or outbound. Without `to_station` or `direction`, `next_trains` returns both directions.
- **The station parameter is always called `station`** (or `to_station` for a destination).

Data-handling rules:

- **Station IDs are short codes,** like `CUS` for Chicago Union Station, `NAPERVILLE` and `CLYBOURN`. `find_station` maps names like "Union Station" to codes, and every tool that takes a station accepts either a name or a code by using the same lookup.
- **Ambiguous station names are not guessed.** If a name matches more than one station closely, the tool returns the candidates and asks for one of them.
- **Trip IDs encode the line and train number,** like `BNSF_BN1260_V2_B`. Riders know train numbers, so parse them out and accept them as input.
- **Respect result size limits:** keep each tool result well under 25,000 tokens (the Claude Code limit). Use `limit` parameters and short fields.

## 8. Failure behavior

| Situation | Behavior |
| --- | --- |
| Realtime refresh fails, last good entry within the maximum age | Serve the last good entry. Its `SourceStamp` shows its true age |
| Realtime refresh fails, no entry within the maximum age (or credentials revoked) | Tools that also use the schedule return scheduled times only, all labeled `scheduled` and departures with status `scheduled`, with a notice that live data is unavailable. Tools that need realtime only (`line_status`, `train_location`) return an `unavailable` error |
| A trip has no realtime entry, or its stop update is marked `NO_DATA` | Return its scheduled time, labeled `scheduled` |
| A train number matches trains on more than one line | `ambiguous` error with the lines in `candidates` (see Tools) |
| Realtime marks a trip canceled or a stop skipped | Return the departure with status `canceled` or `skipped`. Never present it as running |
| Most realtime trips match nothing in the schedule | The built-in schedule is probably out of date. Return what does match, with a notice that the schedule may have changed |
| Today is outside the schedule's calendar range | Schedule tools return an `unavailable` error. The schedule has expired and its times cannot be trusted |
| Unknown station, line or train number | `not_found` error that names the input and, where possible, lists close matches in `candidates` |
| Ambiguous station name | `ambiguous` error with the matching stations in `candidates` (see Tools) |
| A realtime feed has entities that cannot be read | Skip them and use the rest. If none of that feed's entities can be read, treat the feed as unavailable |
| Schedule data missing, unreadable or of an unknown schema version | The server fails to start. Cloud Run keeps serving the previous revision |

- **Errors are domain types.** Services raise `NotFound`, `Ambiguous` or `Unavailable`, all subclasses of `DomainError` (see Internal design). The registration wrapper turns them into the envelope's `error` field in one place.
- **Error results never include times,** so they need no live/scheduled label. They use the same envelope as any other result, so they include the disclaimer and the sources they read.
- The license can be revoked without notice. The fallback to scheduled times means the server degrades instead of failing when that happens.

## 9. Testing

Tests are written before the code they cover. No test touches the network.

| Level | What it covers | How |
| --- | --- | --- |
| Domain | `ServiceDay` rules (past-midnight trips, clock-change days), `ServiceCalendar` rules (calendar exceptions), `TimeReading`, train number parsing | Plain unit tests, no test doubles needed |
| Services | Each rider question, including every row in Failure behavior | In-memory test doubles for `ScheduleRepository` and `RealtimeFeed`, and a fixed `Clock` |
| Adapters | Feed decoding and time conversion; schedule loading | Hand-built feed messages and a small hand-built GTFS zip, checked into the repo |
| Pipeline contract | The pipeline's output loads in the server; the sanity checks reject bad input | Build from the fixture zip, load it with the server's `ScheduleRepository` adapter |
| Cache | Expiry, single refresh under concurrent requests, last-good fallback and its maximum age, no retry within one time-to-live after a failure | Fixed clock and an in-memory feed that counts fetches |
| Requirements | Every rule in section 2, for every tool | One parametrized test that walks the tool registry (below) |
| HTTP | `/mcp` responds; every `/.well-known/*` path returns 404 | In-process test client against the real app |

**Fixtures are synthetic.** Test feeds and the fixture zip are written by hand, with made-up stations and trains, not recorded from the upstream feeds. Copies of real feed data in a public repo could count as redistribution under the license, and small hand-built fixtures make each edge case deliberate.

The requirements test calls each registered tool with its example input (see Tool registration), against the in-memory test doubles, and checks:

- both annotations are set;
- the response has `sources` (each with a `last_updated`), the configured disclaimer, `notices` and `data`;
- every time in `data` carries a `live` or `scheduled` label;
- the tool description contains none of a list of banned words (for example "accurate", "reliable", "guaranteed", "real-time accurate", "official"). This makes the "no accuracy claims" rule checkable.

One more test scans the server and pipeline source packages and fails if the upstream agency's name appears in them (see Secrets and config). It does not scan docs or the README, which may say where the data comes from.

## 10. Claude connector compatibility

Transport and auth are as in Architecture.

| Constraint | Value |
| --- | --- |
| Tool timeout (claude.ai, Desktop) | 300 seconds |
| Max tool result | About 150,000 characters (claude.ai); 25,000 tokens (Claude Code) |
| Where requests come from | Anthropic's cloud, so the server must be public |

- **Return 404 for every `/.well-known/*` path,** including path-specific ones like `/.well-known/oauth-protected-resource/mcp`. A 401 there makes claude.ai try OAuth sign-up and fail with "Couldn't register." The app's own catch-all route answers every method on these paths with 404 and an empty body. It sits before the MCP mount, so it wins whatever the SDK does in a later version. A test covers it.
- **Host header:** the SDK rejects requests whose `Host` header is not on its allow-list, with status 421. The SDK's own list covers only local addresses, so `ALLOWED_HOSTS` is required and must name the Cloud Run host or every request from Claude fails. The deploy sets it to the service's host.
- **Origin policy:** DNS-rebinding protection allows only the configured hosts and the origins in `ALLOWED_ORIGINS` (none by default), so a request carrying an `Origin` header gets 403. The MCP Inspector must connect through its proxy, not browser-direct. Checked on December 19, 2026: claude.ai's requests (user agent `Claude-User`) all returned 200 with `ALLOWED_ORIGINS` empty, with no 403s and no "Invalid Origin header" warnings. A request carrying `Origin` is refused when the list is empty, so claude.ai's backend sends none. `ALLOWED_ORIGINS` stays empty. If a future client sends one, list that origin rather than turning protection off.
- **`subscriptions/listen`:** clients on MCP protocol 2026-07-28 (claude.ai and Claude Code) send this POST, whose response is an event stream that stays open for server notifications. The SDK's `MCPServer` serves it by default and then advertises `listChanged: true`. claude.ai held the streams open until Cloud Run's 300-second request timeout and then reopened them, so the first revision never scaled to zero. The fix is `MCPServer(SERVER_NAME, subscriptions=False)`: the tools never change, so there is nothing to notify. `server/discover` now advertises `listChanged: false`, `subscriptions/listen` gets an immediate "Method not found", and Claude Code no longer sends it. After the fix there were no long requests, and the instance shut down about 15 minutes after the last request. Older protocol versions (2025-06-18 and 2025-11-25, for example the MCP Inspector) opened a `GET /mcp` event stream after `initialized`, which the SDK's stateless path left open for minutes. The server now answers `GET /mcp` with 405 and `Allow: POST`, which the MCP spec permits, and `scripts/deploy.sh` sets `--timeout 60` as a backstop (tool calls are bounded by the 5 second upstream timeout).
- **Two error shapes:** domain errors (`not_found`, `ambiguous`, `unavailable`) return the full envelope as a normal result (`isError: false`). Invalid arguments rejected by the SDK's schema validation, and unexpected server errors, return an MCP error result (`isError: true`) with no envelope; an unexpected error's text is not sent to the client.
- **Transport:** stateless, with JSON responses. The local run command is `uv run uvicorn commuter_mcp.app:create_app --factory --host 0.0.0.0 --port 8080`.
- **TLS:** use Cloud Run's default `run.app` URL, which has a complete, publicly trusted certificate chain.
- **Don't block** Anthropic's IP range `160.79.104.0/21`.
- **Tested on December 19, 2026:** MCP Inspector listed the five tools, each with `readOnlyHint` and `openWorldHint`, and `next_trains` for `CUS` returned departures with two sources. Claude Code and claude.ai, as a custom connector, both answered next-train questions correctly.
- **Test order:** MCP Inspector, then Claude Code, then claude.ai. If the first two connect but claude.ai doesn't, the problem is sign-in discovery, not the server.

## 11. Secrets and config

All settings are environment variables, read once at startup into a single typed settings object. The composition root passes values from it to the parts that need them; no other code reads the environment.

| Setting | Source |
| --- | --- |
| API token | Google Secret Manager, mapped to the `FEED_API_KEY` environment variable on the Cloud Run service. For local work, a `.env` file that git ignores |
| Feed URLs | Environment variables |
| Disclaimer text | Environment variable |
| Agency time zone | Environment variable, default `America/Chicago` |
| Realtime cache time-to-live | Environment variable, default 30 seconds, and never lower |
| Upstream fetch timeout | Environment variable, default 5 seconds |
| Maximum age of a last good realtime entry | Environment variable, default 5 minutes |
| Schedule data location | Environment variable (path in the image) |
| Allowed host names | Environment variable; a comma-separated list that must include the Cloud Run host name |
| Allowed origins | Environment variable; comma-separated, default none |
| Station aliases | Environment variable `STATION_ALIASES`; `name=STATION_ID` pairs separated by commas, for names riders use that are not part of a station's name. Default none |
| Schedule download URLs | Environment variables, read only by the schedule builder |
| Pipeline access to Google Cloud | Workload Identity Federation from GitHub Actions; no stored key |

- **Fail fast:** the server refuses to start if the disclaimer or API token is blank, a feed URL is missing or is not an http or https URL, no allowed host is named, or the time-to-live is below 30 seconds.
- **Two settings objects:** the server's and the schedule builder's. The builder reads only the two schedule URLs and the time zone, so the pipeline needs no feed credentials. Both share the time zone setting.
- Never commit credentials to the repo.
- **Logging:** INFO by default. The `httpx` and `mcp.server.streamable_http` loggers are held at WARNING, and no log line contains a feed URL or the token. Warnings are logged for a non-200 feed response (naming the feed and the status code), for skipped unreadable entities (with a count), and for a failed refresh. An INFO line is logged when the trip updates feed holds unusual trips (canceled or added trips, skipped stops, deleted entities), with counts and the first few train numbers. A WARNING is logged when a feed's data is turned down as too old. Neither line contains a URL or the token.
- The upstream agency's name appears only in config values (feed URLs and disclaimer text), not in code, tool names or tool descriptions.

## 12. Open decisions

- **How cancellations appear:** no trip was canceled in the one feed sample taken. Watch the trip updates feed during a disruption to see whether canceled trains are marked `CANCELED`, dropped from the feed, or reported only as alerts. The `canceled` status in `Departure` depends on it.
- **Cold-start time** is settled (December 19, 2026): about 6 s (6.1 s measured) for the first request after scaling to zero, and 0.1 s for the next. That is acceptable for a connector, so no minimum instance is kept.
- **Schedule size** is settled: a 424 KB zip, with `stop_times.txt` at 5.5 MB and about 70,000 rows. It fits in the image easily.
