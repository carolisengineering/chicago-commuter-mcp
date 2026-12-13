# Commuter MCP, Plan 3: Realtime Feeds

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, in this session. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fetch and decode the three GTFS-realtime feeds, and cache them without breaking the 30-second polling limit.

**Architecture:** `ProtobufRealtimeFeed` is the upstream client; `CachingRealtimeFeed` wraps any `RealtimeFeed` and owns all cache behavior. Both implement the same port, so services cannot tell them apart.

**Spec:** `docs/design.md`

**Shared reference:** `2026-12-11-commuter-mcp-0-overview.md` holds the tech stack, the global constraints, the file structure and the shared test fixture. Read it first; every task here assumes it.

**Needs:** Plan 1 (Foundation). Independent of Plan 2; the two can be done in either order.

**Done when:** `uv run pytest` passes.

**Tasks:** 9, 15. Task numbers run across all five plans, so a reference such as "Task 5" means the same task everywhere.

## Review Focus

- The feed host answers 200 with a body that is not protobuf (it serves an HTML page for unknown paths). Expected: `Unavailable`, not a decode crash. Task 15.

---

### Task 9: CachingRealtimeFeed

**Files:**
- Create: `src/commuter_mcp/adapters/caching_feed.py`
- Test: `tests/adapters/test_caching_feed.py`

**Interfaces:**
- Consumes: `RealtimeFeed`, `Clock`, `InMemoryFeed`, `FixedClock`.
- Produces: `CachingRealtimeFeed(inner: RealtimeFeed, clock: Clock, ttl: timedelta, max_stale: timedelta)`, implementing `RealtimeFeed`.
- Per feed, it keeps: the last good snapshot and when it was fetched, the time of the last attempt, and an `asyncio.Lock`. Rules:
  - Fresh (fetched less than `ttl` ago): return the snapshot.
  - Otherwise take the lock, check again, then fetch, unless the last attempt failed less than `ttl` ago.
  - On failure, or when skipping the fetch: return the last good snapshot if it was fetched less than `max_stale` ago; otherwise raise `Unavailable`.
  - Ages use `clock.now()`, never the system time.

- [ ] **Step 1: Write the failing tests**

```python
def make(feed, clock): return CachingRealtimeFeed(feed, clock, timedelta(seconds=30), timedelta(minutes=5))

async def test_second_call_within_ttl_uses_cache():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock)
    await cache.trip_updates(); clock.advance(29); await cache.trip_updates()
    assert feed.calls["trip_updates"] == 1

async def test_refetches_after_ttl():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock)
    await cache.trip_updates(); clock.advance(30); await cache.trip_updates()
    assert feed.calls["trip_updates"] == 2

async def test_concurrent_requests_share_one_fetch():
    feed, clock = InMemoryFeed(), FixedClock(); feed.gate = asyncio.Event(); cache = make(feed, clock)
    tasks = [asyncio.create_task(cache.alerts()) for _ in range(10)]
    await asyncio.sleep(0); feed.gate.set(); await asyncio.gather(*tasks)
    assert feed.calls["alerts"] == 1

async def test_feeds_are_cached_separately():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock)
    await cache.alerts(); await cache.vehicle_positions()
    assert feed.calls == {"alerts": 1, "vehicle_positions": 1}

async def test_failure_serves_last_good_with_its_own_stamp():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock)
    first = await cache.trip_updates(); feed.fail = True; clock.advance(60)
    assert await cache.trip_updates() is first

async def test_failure_past_max_stale_raises():
    feed, clock = InMemoryFeed(), FixedClock(); cache = make(feed, clock)
    await cache.trip_updates(); feed.fail = True; clock.advance(300)
    with pytest.raises(Unavailable): await cache.trip_updates()

async def test_failure_with_empty_cache_raises():
    feed = InMemoryFeed(); feed.fail = True
    with pytest.raises(Unavailable): await make(feed, FixedClock()).alerts()

async def test_no_retry_within_ttl_after_failure():
    feed, clock = InMemoryFeed(), FixedClock(); feed.fail = True; cache = make(feed, clock)
    for _ in range(3):
        with pytest.raises(Unavailable): await cache.alerts()
        clock.advance(5)
    assert feed.calls["alerts"] == 1
    clock.advance(30); feed.fail = False
    await cache.alerts(); assert feed.calls["alerts"] == 2
```

- [ ] **Step 2: Run** `uv run pytest tests/adapters/test_caching_feed.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement.** One private method does the work for all three feeds; the three public methods are one line each.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add caching wrapper for realtime feeds`.


---

### Task 15: Protobuf feed adapter

**Files:**
- Create: `src/commuter_mcp/adapters/protobuf_feed.py`
- Test: `tests/adapters/test_protobuf_feed.py`

**Interfaces:**
- Consumes: `train_number_from_trip_id`, `RealtimeFeed`, `Unavailable`.
- Produces:

```python
def decode_trip_updates(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[TripUpdate]
def decode_vehicle_positions(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[VehiclePosition]
def decode_alerts(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[Alert]
FeedUrls(trip_updates: str, vehicle_positions: str, alerts: str)
ProtobufRealtimeFeed(client: httpx.AsyncClient, urls: FeedUrls, token: str, tz: ZoneInfo)  # implements RealtimeFeed
```

- Decoding rules (see the observations table in `docs/design.md` section 5):
  - Stamp: `SourceStamp("trip_updates" | "vehicle_positions" | "alerts", header.timestamp as a datetime in tz)`.
  - `train_number`: the vehicle `label` when present, otherwise `train_number_from_trip_id(trip.trip_id)`.
  - `line_id`: `trip.route_id`. `service_date`: `trip.start_date` (`YYYYMMDD`), or the header timestamp's date in `tz` when it is empty.
  - `canceled`: trip `schedule_relationship` is `CANCELED`.
  - Stop update: `skipped` for `SKIPPED`, `no_data` for `NO_DATA`; `arrival` and `departure` from the event's `time` when the event is present and the time is above zero.
  - Position: `bearing` is `None` when the field is absent; `reported_at` from the vehicle `timestamp`, or the header timestamp when zero.
  - Alert: `line_ids` and `station_ids` from `informed_entity` route and stop IDs, without duplicates; text is the first translation; `url` is `None` when absent.
  - Any parse failure, and a message with no header timestamp, raises `Unavailable("The live feed returned unreadable data.")`.
- HTTP: `GET` with the header `Authorization: Bearer <token>`. A timeout, a connection error, or any status other than 200 raises `Unavailable`. The error message never includes the token or the URL. The timeout is set on the `httpx.AsyncClient` by the composition root.

- [ ] **Step 1: Write the failing tests.** Build messages by hand with `gtfs_realtime_pb2` and serialize them; nothing is recorded from the real feed. Use `httpx.MockTransport` for HTTP.

```python
def message(ts=1_804_000_000) -> pb.FeedMessage:
    m = pb.FeedMessage(); m.header.gtfs_realtime_version = "2.0"; m.header.timestamp = ts; return m

def test_trip_update_fields():
    m = message(); e = m.entity.add(id="1"); t = e.trip_update
    t.trip.trip_id, t.trip.route_id, t.trip.start_date = "RED_RD101_V1_A", "RED", "20270310"
    t.vehicle.label = "101"
    s = t.stop_time_update.add(stop_id="CENTRAL"); s.arrival.time = 1_804_000_300
    t.stop_time_update.add(stop_id="NORTHGATE", schedule_relationship=NO_DATA)
    t.stop_time_update.add(stop_id="NORTHFIELD", schedule_relationship=SKIPPED)
    snap = decode_trip_updates(m.SerializeToString(), TZ)
    u = snap.items[0]
    assert (u.line_id, u.train_number, u.service_date, u.canceled) == ("RED", "101", date(2027, 3, 10), False)
    assert u.stops[0].arrival == datetime.fromtimestamp(1_804_000_300, TZ) and u.stops[0].departure is None
    assert u.stops[1].no_data and u.stops[2].skipped
    assert snap.stamp == SourceStamp("trip_updates", datetime.fromtimestamp(1_804_000_000, TZ))

def test_train_number_falls_back_to_trip_id_and_canceled_flag():
    m = message(); t = m.entity.add(id="1").trip_update
    t.trip.trip_id, t.trip.route_id, t.trip.schedule_relationship = "BLUE_BL100_V1_A", "BLUE", CANCELED
    u = decode_trip_updates(m.SerializeToString(), TZ).items[0]
    assert (u.train_number, u.canceled) == ("100", True)

def test_position_and_alert_fields(): ...
    # position: label "101", route RED, lat/lon, no bearing -> bearing is None, reported_at from vehicle timestamp
    # alert: two informed entities (route RED; route RED + stop CENTRAL) -> line_ids ("RED",), station_ids ("CENTRAL",); no url -> None

@pytest.mark.parametrize("raw", [b"<!doctype html><html>not found</html>", b"\x00\x01garbage", b""])
def test_unreadable_body_is_unavailable(raw):
    with pytest.raises(Unavailable): decode_trip_updates(raw, TZ)

async def test_sends_bearer_token_to_the_right_url():
    seen = []
    def handler(request): seen.append(request); return httpx.Response(200, content=message().SerializeToString())
    await feed_with(handler).alerts()
    assert seen[0].headers["authorization"] == "Bearer secret-token" and str(seen[0].url) == "https://feed.example/alerts"

@pytest.mark.parametrize("status", [401, 403, 404, 500, 503])
async def test_bad_status_is_unavailable_without_leaking_the_token(status):
    with pytest.raises(Unavailable) as e: await feed_with(lambda r: httpx.Response(status)).trip_updates()
    assert "secret-token" not in str(e.value) and "feed.example" not in str(e.value)

async def test_timeout_is_unavailable():
    def handler(request): raise httpx.ReadTimeout("slow", request=request)
    with pytest.raises(Unavailable): await feed_with(handler).vehicle_positions()

async def test_html_page_with_status_200_is_unavailable():
    with pytest.raises(Unavailable): await feed_with(lambda r: httpx.Response(200, content=b"<!doctype html>")).alerts()
```

- [ ] **Step 2: Run** `uv run pytest tests/adapters/test_protobuf_feed.py -v`. Expected: FAIL on import.
- [ ] **Step 3: Implement** the adapter. Fill in `test_position_and_alert_fields` from its comments first.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: add protobuf realtime feed adapter`.

