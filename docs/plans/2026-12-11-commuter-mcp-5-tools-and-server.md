# Commuter MCP, Plan 5: Tools and Server

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the tool registry, the five tools and the HTTP app, ending with a server that runs locally against the real feeds.

**Architecture:** One registry builds every response envelope and sets every annotation, so tool handlers stay one line each. One composition root constructs the adapters and wires everything into the ASGI app.

**Spec:** `docs/design.md`

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` holds the tech stack, the global constraints, the file structure and the shared test fixture. Read it first; every task here assumes it.

**Needs:** Plans 1, 2, 3 and 4.

**Done when:** `uv run pytest` passes for the whole suite, and the hand run in Task 16 step 5 returns live departures from the real feeds.

**Tasks:** 20, 13, 14, 16, in that order. Task numbers run across all five plans, so a reference such as "Task 5" means the same task everywhere. Task 20 was added later, so its number is out of order.

## Review Focus

- `limit` of zero, negative or very large. Expected: rejected below 1 or above 20. Task 14.
- An error that read a data source lists it in `sources`; an error that read nothing (a blank train number, a realtime feed with nothing usable) lists none. Tasks 20 and 13.

---

### Task 20: Sources on domain errors

The spec says error results "include … the sources they read" (`docs/design.md`, sections 2 and 8). A `DomainError` carries no stamps, so the registry could not list any. This task gives errors their sources, so Task 13 can put them in the envelope.

**Files:**
- Modify: `src/commuter_mcp/domain/errors.py`, `services/station_lookup.py`, `services/departures.py`, `services/line_status.py`, `services/train_location.py`, `docs/design.md`
- Test: `tests/domain/test_errors.py` (create), and the service test files in `tests/services/`

**Interfaces:**
- Produces: `DomainError(message: str, candidates: Sequence[str] = (), sources: Sequence[SourceStamp] = ())`, storing `self.sources` as a tuple. The subclasses take the same arguments.
- Rule: an error lists the stamps of the sources the service had read when it decided to raise, in the order read, without duplicates. An error that read nothing lists none. Two exceptions: a blank train number lists nothing, even in `train_status` after the station was resolved; and a realtime feed's `Unavailable` passes through with nothing listed, even when the schedule was read first. Successful `line_status` and `train_location` results list only their realtime source (unchanged Plan 4 behavior).

| Error | `sources` |
| --- | --- |
| `StationLookup.resolve`: no match, or more than one | schedule |
| `resolve_line`: no match | schedule |
| `normalize_train_number`: blank | none |
| The schedule has expired | schedule |
| `require_runs_today`: no train runs today, or not on the line given | everything read so far: the schedule, plus trip updates when `train_status`'s feed answered; the schedule and vehicle positions in `train_location` |
| `train_status`: does not stop at the station, or on more than one line there | the sources `_merged` returned (schedule, plus trip updates when the feed answered) |
| `train_location`: runs on more than one line today (decided from the schedule) | schedule |
| `train_location`: not reporting a position, or reporting on more than one line | schedule and vehicle positions |
| `Unavailable` raised by a realtime feed | none; it passes through unchanged |

- An error raised inside a service and passed through another (a station error in `next_trains`, a line error in `line_status`) keeps the sources it was raised with.

- [ ] **Step 1: Write the failing tests.** In `tests/domain/test_errors.py`: sources default to `()`, a list becomes a tuple, and candidates still work alongside them. In the service test files, one test per row of the table above that reads `e.value.sources` and checks the source names, for example:

```python
async def test_unknown_station_lists_the_schedule():
    with pytest.raises(NotFound) as e: await svc().next_trains("zzzzqq")
    assert [s.name for s in e.value.sources] == ["schedule"]

async def test_not_reporting_lists_schedule_and_positions():
    with pytest.raises(NotFound) as e: await loc().train_location("103")
    assert [s.name for s in e.value.sources] == ["schedule", "vehicle_positions"]

async def test_blank_train_number_lists_nothing():
    with pytest.raises(NotFound) as e: await loc().train_location("  ")
    assert e.value.sources == ()

async def test_feed_down_line_status_lists_nothing():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable) as e: await LineStatusService(sample_schedule(), feed, FixedClock()).line_status("RED")
    assert e.value.sources == ()
```

- [ ] **Step 2: Run** `uv run pytest tests/domain/test_errors.py tests/services -v`. Expected: FAIL; `sources` is not accepted or is empty.
- [ ] **Step 3: Implement.** Pass the stamps where each error is raised. `require_runs_today` and `resolve_line` already have the schedule or can be given its stamp; keep `normalize_train_number` free of sources. In `docs/design.md`, under "Domain errors", add that every domain error carries the stamps of the sources it read, empty when it read none.
- [ ] **Step 4: Run** `uv run pytest`. Expected: PASS, with no warnings.
- [ ] **Step 5: Commit:** `feat: carry the sources read on domain errors`.

---

### Task 13: Tool registry and envelope

**Files:**
- Create: `src/commuter_mcp/tools/__init__.py`, `tools/registry.py`
- Test: `tests/tools/test_registry.py`

**Interfaces:**
- Consumes: `ToolResult`, `DomainError` (with `sources`, from Task 20), `TimeReading`, `SourceStamp`.
- Produces:

```python
def to_jsonable(value: Any) -> Any
ToolSpec(name: str, description: str, handler: Callable[..., Awaitable[ToolResult]], example: dict[str, Any])
ToolRegistry(disclaimer: str)
    .register(name: str, description: str, example: dict[str, Any]) -> Callable   # decorator; returns the handler unchanged
    .specs -> tuple[ToolSpec, ...]
    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]  # always an envelope
    def install(self, server: MCPServer) -> None
```

- `to_jsonable`: dataclasses become dicts by field; `TimeReading` becomes `{"time": ISO, "source": ...}`; `SourceStamp` becomes `{"name": ..., "last_updated": ISO}`; `date` becomes ISO; tuples become lists. A `datetime` anywhere else raises `TypeError`, which is how an unlabeled time is caught.
- Envelope keys, in this order: `sources`, `disclaimer`, `notices`, then `data` or `error`. `error` is `{"kind", "message", "candidates"}`; an error envelope's `sources` are the error's `sources` (Task 20), converted like any other stamps, and `[]` when it has none.
- `call` catches `DomainError` only.
- `install` adds each spec with `server.add_tool(fn, name=..., description=..., annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True), structured_output=True)`. The function added must keep the handler's signature (so the SDK builds the input schema from it) and return the envelope `dict[str, Any]`; use `functools.wraps`, then set `wrapper.__signature__` to the handler's signature with return type `dict[str, Any]` (`functools.wraps` shares the handler's annotations dict, and `inspect.signature` follows `__wrapped__`).
- `register` rejects a duplicate name and a description containing a banned word (list in Global Constraints) with `ValueError`.

- [ ] **Step 1: Write the failing tests**

```python
STAMP = SourceStamp("schedule", NOW)

def registry_with(handler, example=None):
    reg = ToolRegistry("Not affiliated.")
    reg.register("demo", "Demo tool.", example or {"x": 1})(handler)
    return reg

async def test_success_envelope():
    async def demo(x: int) -> ToolResult:
        return ToolResult({"when": TimeReading(NOW, "live"), "day": NOW.date()}, (STAMP,), ("note",))
    env = await registry_with(demo).call("demo", {"x": 1})
    assert list(env) == ["sources", "disclaimer", "notices", "data"]
    assert env["sources"] == [{"name": "schedule", "last_updated": NOW.isoformat()}]
    assert env["disclaimer"] == "Not affiliated." and env["notices"] == ["note"]
    assert env["data"] == {"when": {"time": NOW.isoformat(), "source": "live"}, "day": "2027-03-10"}

async def test_domain_error_envelope():
    async def demo(x: int) -> ToolResult: raise Ambiguous("Which line?", ["BLUE", "RED"], sources=(STAMP,))
    env = await registry_with(demo).call("demo", {"x": 1})
    assert list(env) == ["sources", "disclaimer", "notices", "error"]
    assert env["sources"] == [{"name": "schedule", "last_updated": NOW.isoformat()}]
    assert env["error"] == {"kind": "ambiguous", "message": "Which line?", "candidates": ["BLUE", "RED"]}

async def test_error_that_read_nothing_has_no_sources():
    async def demo(x: int) -> ToolResult: raise NotFound("No train number given.")
    assert (await registry_with(demo).call("demo", {"x": 1}))["sources"] == []

async def test_other_exceptions_are_not_swallowed():
    async def demo(x: int) -> ToolResult: raise RuntimeError("bug")
    with pytest.raises(RuntimeError): await registry_with(demo).call("demo", {"x": 1})

async def test_unlabeled_datetime_is_rejected():
    async def demo(x: int) -> ToolResult: return ToolResult({"when": NOW}, (STAMP,))
    with pytest.raises(TypeError): await registry_with(demo).call("demo", {"x": 1})

def test_register_rejects_duplicates_and_banned_words():
    async def demo(x: int) -> ToolResult: ...
    reg = registry_with(demo)
    with pytest.raises(ValueError): reg.register("demo", "Again.", {})(demo)
    with pytest.raises(ValueError): reg.register("other", "Accurate train times.", {})(demo)

async def test_install_sets_annotations_schema_and_structured_output():
    async def demo(x: int) -> ToolResult: return ToolResult({"x": x}, (STAMP,))
    server = MCPServer("t"); registry_with(demo).install(server)
    tool = (await server.list_tools())[0]
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is True
    assert tool.input_schema["required"] == ["x"]
    result = await server.call_tool("demo", {"x": 7})
    assert result.structured_content["data"] == {"x": 7}
```

- [ ] **Step 2: Run** `uv run pytest tests/tools/test_registry.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** the registry. Import `MCPServer` from `mcp.server.mcpserver` and `ToolAnnotations` from `mcp.types`.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add tool registry and response envelope`.



---

### Task 14: Tool handlers and the requirements test

**Files:**
- Create: `src/commuter_mcp/tools/handlers.py`
- Test: `tests/tools/test_handlers.py`, `tests/test_requirements.py`

**Interfaces:**
- Consumes: the four services, `ToolRegistry`.
- Produces:

```python
Services(stations: StationLookup, departures: DeparturesService,
         line_status: LineStatusService, train_location: TrainLocationService)   # frozen dataclass
def register_tools(registry: ToolRegistry, services: Services) -> None
```

- The composition root (Task 16) builds the lookup as `StationLookup(schedule, settings.station_aliases)`.

- Each handler is one call to one service. Parameters, with pydantic `Field` constraints so the SDK validates input:

| Tool | Parameters | Example input |
| --- | --- | --- |
| `next_trains` | `station: str`; `to_station: str \| None = None`; `direction: Literal["inbound","outbound"] \| None = None`; `after: str \| None = None`, pattern `^([01]\d\|2[0-3]):[0-5]\d$`; `limit: int = 5`, `ge=1`, `le=20` | `{"station": "CENTRAL"}` |
| `train_status` | `train_number: str`; `station: str`; `line: str \| None = None` | `{"train_number": "101", "station": "CENTRAL"}` |
| `line_status` | `line: str` | `{"line": "RED"}` |
| `train_location` | `train_number: str`; `line: str \| None = None` | `{"train_number": "101"}` |
| `find_station` | `query: str` | `{"query": "central"}` |

- Descriptions, used verbatim:
  - `next_trains`: `Upcoming trains from a station, with scheduled times and live times where the live feed has them. Optionally filter by destination station, direction, or a start time (24-hour HH:MM). Station names or codes are both accepted.`
  - `train_status`: `Scheduled and live time for one train at one station, by train number. Pass the line when the same train number runs on more than one line.`
  - `line_status`: `Service alerts currently posted for one line.`
  - `train_location`: `Last reported position of a train, by train number. Pass the line when the same train number runs on more than one line.`
  - `find_station`: `Look up stations by name or code. Returns the closest matches with their codes.`

- [ ] **Step 1: Write the failing tests.** In `tests/doubles.py` add `sample_services(feed=None, clock=None) -> Services` over `sample_schedule()`, and a `sample_feed()` holding a trip update for RED 101 at CENTRAL (2 minutes late), a position for RED 101 and one RED alert, so every example input succeeds. In `tests/test_requirements.py`, `build_registry(feed=None, expired=False)` returns a registry with the five tools over `sample_services`, using `sample_feed()` by default and a clock set to 2028-02-01 when `expired` is true; `REGISTRY = build_registry()`, and `SERVER` is an `MCPServer` with `REGISTRY` installed. `server.call_tool` raises `ToolError` on invalid arguments (over HTTP the client sees `isError: true`), so the test asserts the raise; the requirement is that bad input never reaches the service.

```python
# tests/tools/test_handlers.py
@pytest.fixture
def registry():
    reg = ToolRegistry("Not affiliated."); register_tools(reg, sample_services(sample_feed())); return reg

def test_registers_exactly_the_five_tools(registry):
    assert {s.name for s in registry.specs} == {"next_trains", "train_status", "line_status", "train_location", "find_station"}

async def test_limit_and_after_are_validated_by_the_server(registry):
    server = MCPServer("t"); registry.install(server)
    for bad in ({"station": "CENTRAL", "limit": 0}, {"station": "CENTRAL", "limit": 21},
                {"station": "CENTRAL", "after": "5:40"}, {"station": "CENTRAL", "direction": "north"}):
        with pytest.raises(ToolError):
            await server.call_tool("next_trains", bad)
```

```python
# tests/test_requirements.py — design.md section 2, checked for every registered tool
BANNED = ("accurate", "accuracy", "complete", "timely", "reliable", "guaranteed", "official")
SPECS = build_registry().specs          # same construction as the fixture above

def times_are_labeled(node) -> bool:
    """True when every ISO date-time string in node sits in a {"time", "source"} or {"name", "last_updated"} object."""

@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
async def test_envelope_rules(spec):
    env = await REGISTRY.call(spec.name, spec.example)
    assert "error" not in env, env
    assert env["disclaimer"] == "Not affiliated."
    assert env["sources"] and all(s["last_updated"] for s in env["sources"])
    assert isinstance(env["notices"], list)
    assert times_are_labeled(env["data"])

@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
async def test_annotations(spec):
    tool = next(t for t in await SERVER.list_tools() if t.name == spec.name)
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is True

@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
def test_description_makes_no_accuracy_claims(spec):
    assert not any(word in spec.description.lower() for word in BANNED)

@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.name)
async def test_error_results_keep_the_envelope(spec):
    feed = InMemoryFeed(); feed.fail = True
    env = await build_registry(feed, expired=True).call(spec.name, spec.example)
    assert env["disclaimer"] == "Not affiliated." and ("data" in env) != ("error" in env)

async def test_unknown_station_error_lists_the_schedule():
    env = await REGISTRY.call("next_trains", {"station": "zzzzqq"})
    assert env["error"]["kind"] == "not_found" and [s["name"] for s in env["sources"]] == ["schedule"]

async def test_result_stays_small():
    env = await REGISTRY.call("next_trains", {"station": "CENTRAL", "limit": 20})
    assert len(json.dumps(env)) < 20_000
```

Write `times_are_labeled` as a recursive walk: a string that parses with `datetime.fromisoformat` and has a time part is allowed only as the `time` value of a dict that also has `source` in `("live", "scheduled")`, or as `last_updated`.

- [ ] **Step 2: Run** `uv run pytest tests/tools/test_handlers.py tests/test_requirements.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** `handlers.py`.
- [ ] **Step 4: Run** `uv run pytest -v`. Expected: all PASS.
- [ ] **Step 5: Commit:** `feat: add the five tool handlers and requirements test`.



---

### Task 16: Composition root, HTTP app, and a local run

**Files:**
- Create: `src/commuter_mcp/app.py`, `src/commuter_mcp/adapters/protobuf_feed.py`, `src/commuter_mcp/adapters/caching_feed.py`
- Test: `tests/test_app.py`, `tests/test_source_scan.py`, `tests/adapters/test_protobuf_feed.py`, `tests/adapters/test_caching_feed.py`

**Interfaces:**
- Consumes: everything above.
- Produces:

```python
def build_server(settings: Settings, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock) -> MCPServer
def create_app(settings: Settings | None = None, *, schedule: ScheduleRepository | None = None,
               feed: RealtimeFeed | None = None, clock: Clock | None = None) -> Starlette
```

- `create_app` is the only place adapters are constructed. With no overrides it builds: `SqliteScheduleRepository(settings.schedule_path, settings.tz)`; `ProtobufRealtimeFeed` over an `httpx.AsyncClient(timeout=settings.upstream_timeout_seconds)`, wrapped in `CachingRealtimeFeed(inner, clock, ttl, max_stale, fetch_timeout)`, with `fetch_timeout` from `settings.upstream_timeout_seconds` (the `httpx` client keeps the same value as its per-phase timeout); `SystemClock(settings.tz)`. A bad schedule file lets `ScheduleUnreadable` escape, so the process fails to start. The schedule repository is built before the HTTP client, so a refused schedule file leaves nothing open.
- Shutdown: the app's lifespan closes what `create_app` built, after the SDK app's own lifespan has finished: `SqliteScheduleRepository.close()` and the `httpx.AsyncClient`'s `aclose()`. A schedule or feed passed in as an override belongs to the caller and is not closed.
- `build_server` creates `MCPServer("chicago-commuter-mcp")`, the four services (`LineStatusService` and `TrainLocationService` take the clock), a `ToolRegistry(settings.disclaimer)`, then `register_tools` and `install`.
- The app is `server.streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=settings.allowed_hosts, allowed_origins=[]))`, with `TransportSecuritySettings` from `mcp.server.transport_security`.
- Add a route so every `/.well-known/{path:path}` request returns 404 with an empty body, whatever the SDK does in a later version.
- Logging: `create_app` configures logging once at `INFO`, and sets the `httpx` logger to `WARNING` so request URLs are not logged. `protobuf_feed.py` logs a warning for a non-200 response, naming the feed and the status code, never the URL or the token (`test_bad_status_is_logged_without_the_url_or_token`, using `caplog`), and a warning with the count when it skips unreadable entities (`test_skipped_entities_are_logged_with_a_count`). `caching_feed.py` logs a warning when a refresh fails, with the stored error's message (`test_failed_refresh_is_logged`).
- Run command: `uv run uvicorn commuter_mcp.app:create_app --factory --host 0.0.0.0 --port 8080`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_app.py
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}

@pytest.fixture
def client():
    settings = Settings(_env_file=None, **BASE, allowed_hosts=["testserver"])
    app = create_app(settings, schedule=sample_schedule(), feed=sample_feed(), clock=FixedClock())
    with TestClient(app) as c: yield c

def rpc(client, method, params=None):
    return client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

@pytest.mark.parametrize("path", ["/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource",
                                  "/.well-known/oauth-authorization-server", "/.well-known/openid-configuration", "/.well-known/anything/at/all"])
def test_well_known_paths_return_404(client, path):
    assert client.get(path).status_code == 404

def test_lists_five_annotated_tools(client):
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    assert len(tools) == 5
    assert all(t["annotations"] == {"readOnlyHint": True, "openWorldHint": True} for t in tools)

def test_calls_a_tool_end_to_end(client):
    result = rpc(client, "tools/call", {"name": "next_trains", "arguments": {"station": "Central Terminal"}}).json()["result"]
    env = result["structuredContent"]
    assert env["disclaimer"] == BASE["disclaimer"] and env["data"]["departures"][0]["train_number"] == "101"

def test_two_requests_need_no_session(client):
    assert rpc(client, "tools/list").status_code == 200 and rpc(client, "tools/list").status_code == 200

def test_unknown_host_is_rejected(client):
    assert client.post("/mcp", headers=HEADERS | {"Host": "evil.example"},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 421

def test_missing_schedule_file_stops_startup(tmp_path):
    settings = Settings(_env_file=None, **BASE, schedule_path=tmp_path / "none.db")
    with pytest.raises(ScheduleUnreadable): create_app(settings)
```

```python
# tests/test_source_scan.py
def test_agency_name_is_not_in_source():
    name = "met" + "ra"
    hits = [p for p in Path("src").rglob("*.py") if name in p.read_text().lower()]
    assert hits == []
```

- [ ] **Step 2: Run** `uv run pytest tests/test_app.py tests/test_source_scan.py -v`. Expected: `test_app.py` FAILS on import.
- [ ] **Step 3: Implement** `app.py`. Move `BASE` from `tests/test_settings.py` into `tests/doubles.py` and import it in both test files.
- [ ] **Step 4: Run** `uv run pytest -v`. Expected: the whole suite PASSES.
- [ ] **Step 5: Run against the real feeds, by hand.** Copy the five URL lines and `DISCLAIMER` from `.env.example` into `.env` (the key is already there). Then:

```bash
uv run python -m commuter_mcp.schedule.build --out data/schedule.db
uv run uvicorn commuter_mcp.app:create_app --factory --host 127.0.0.1 --port 8080
```

Expected from the build: a printed summary with about 240 stations, 11 lines and about 70,000 departures. In a second terminal, list tools and call `next_trains` for a real station code with `curl` against `http://127.0.0.1:8080/mcp`, using the headers from `HEADERS`. Expected: an envelope with two sources and departures carrying live times. Then connect the MCP Inspector to the same address and call each of the five tools once. The Inspector must connect through its proxy: a browser-direct connection sends an `Origin` header and gets 403. While doing so, look for two things, each built only if seen, as Step 6 describes: stop updates that carry a `delay` and no `time` (if seen, `StopUpdate` gains `delay: timedelta | None` and the departures service applies it to the scheduled time), and trips with an empty `start_date` (if seen, `TripUpdate.service_date` becomes `date | None` and the departures service matches such an update against the service days in progress).

- [ ] **Step 6: Note anything the real data showed** that a test did not cover, as a new failing test in the owning task's test file, and fix it.

  *Run of December 16, 2026:* the schedule build produced 241 stations, 11 lines and 69,913 departures. `curl` stood in for the Inspector and called all five tools, with live times on running trains. The feed showed no delay-only stop updates and no empty start dates, so this step added nothing.
- [ ] **Step 7: Commit:** `feat: add composition root and HTTP app`.
