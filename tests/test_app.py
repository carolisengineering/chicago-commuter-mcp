import logging

import pytest
from httpx import AsyncClient
from mcp import types
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY, PROTOCOL_VERSION_META_KEY
from starlette.testclient import TestClient

from commuter_mcp import app as app_module
from commuter_mcp.adapters.sqlite_schedule import ScheduleUnreadable, SqliteScheduleRepository
from commuter_mcp.app import create_app
from commuter_mcp.settings import Settings
from tests.doubles import BASE, FixedClock, InMemorySchedule, sample_feed, sample_schedule

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def client():
    settings = Settings(_env_file=None, **BASE)
    app = create_app(settings, schedule=sample_schedule(), feed=sample_feed(), clock=FixedClock())
    with TestClient(app) as c:
        yield c


def rpc(client, method, params=None):
    return client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


WELL_KNOWN = [
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server",
    "/.well-known/openid-configuration",
    "/.well-known/anything/at/all",
]


@pytest.mark.parametrize("path", WELL_KNOWN)
def test_well_known_paths_return_404(client, path):
    response = client.get(path)
    assert response.status_code == 404
    assert response.content == b""


@pytest.mark.parametrize("method", ["POST", "OPTIONS", "DELETE"])
def test_well_known_paths_return_404_for_any_method(client, method):
    response = client.request(method, "/.well-known/oauth-authorization-server")
    assert response.status_code == 404
    assert response.content == b""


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
    with pytest.raises(ScheduleUnreadable):
        create_app(settings)


def test_request_urls_are_kept_out_of_the_log(caplog):
    caplog.set_level(logging.INFO)  # the root level create_app sets outside pytest
    httpx_logger = logging.getLogger("httpx")
    loggers = [logging.getLogger(n) for n in ("httpx", "mcp.server.streamable_http")]
    before = [lg.level for lg in loggers]
    for lg in loggers:
        lg.setLevel(logging.NOTSET)  # so the check cannot pass on an earlier test's setting
    try:
        assert all(lg.isEnabledFor(logging.INFO) for lg in loggers)
        create_app(Settings(_env_file=None, **BASE), schedule=sample_schedule(), feed=sample_feed(), clock=FixedClock())
        assert [lg.getEffectiveLevel() for lg in loggers] == [logging.WARNING, logging.WARNING]
    finally:
        for lg, level in zip(loggers, before):
            lg.setLevel(level)


class _RecordingSchedule(SqliteScheduleRepository):
    closed = 0

    def close(self) -> None:
        type(self).closed += 1
        super().close()


class _RecordingClient(AsyncClient):
    made: list[AsyncClient] = []

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        type(self).made.append(self)


@pytest.fixture
def recording(monkeypatch):
    """Swap the schedule repository and HTTP client classes create_app builds for ones that record."""
    monkeypatch.setattr(_RecordingSchedule, "closed", 0)
    monkeypatch.setattr(_RecordingClient, "made", [])
    monkeypatch.setattr(app_module, "SqliteScheduleRepository", _RecordingSchedule)
    monkeypatch.setattr(app_module, "AsyncClient", _RecordingClient)


def test_built_adapters_are_closed_at_shutdown(recording, schedule_db):
    settings = Settings(_env_file=None, **BASE, schedule_path=schedule_db)
    with TestClient(create_app(settings, clock=FixedClock())) as c:
        assert rpc(c, "tools/list").status_code == 200
        [http_client] = _RecordingClient.made
        assert _RecordingSchedule.closed == 0 and not http_client.is_closed
    assert _RecordingSchedule.closed == 1 and http_client.is_closed
    assert http_client.timeout.read == settings.upstream_timeout_seconds


class _ClosableSchedule(InMemorySchedule):
    """A caller's schedule with a close method, so a close by create_app would show."""

    def __init__(self) -> None:
        source = sample_schedule()
        super().__init__(source.stations(), source.lines(), source.calendar(), source._trips)
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_overrides_are_left_open_at_shutdown(recording):
    schedule = _ClosableSchedule()
    settings = Settings(_env_file=None, **BASE)
    with TestClient(create_app(settings, schedule=schedule, feed=sample_feed(), clock=FixedClock())) as c:
        assert rpc(c, "tools/list").status_code == 200
    assert not schedule.closed
    assert _RecordingClient.made == []  # with the feed passed in, no HTTP client is built


@pytest.mark.parametrize("allowed, status", [([], 403), (["https://claude.ai"], 200)])
def test_origin_is_checked_against_allowed_origins(allowed, status):
    settings = Settings(_env_file=None, **(BASE | {"allowed_origins": allowed}))
    app = create_app(settings, schedule=sample_schedule(), feed=sample_feed(), clock=FixedClock())
    with TestClient(app) as c:
        r = c.post("/mcp", headers=HEADERS | {"Origin": "https://claude.ai"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == status


MODERN = "2026-07-28"


def modern_post(client, request):
    """POST an SDK-built request at protocol 2026-07-28, with the envelope the SDK's client stamps."""
    data = request.model_dump(by_alias=True, mode="json", exclude_none=True)
    data.update(jsonrpc="2.0", id=1)
    data["params"] = {
        **(data.get("params") or {}),
        "_meta": {
            PROTOCOL_VERSION_META_KEY: MODERN,
            CLIENT_INFO_META_KEY: {"name": "test", "version": "0"},
            CLIENT_CAPABILITIES_META_KEY: {},
        },
    }
    headers = {**HEADERS, "MCP-Protocol-Version": MODERN, "Mcp-Method": data["method"]}
    return client.stream("POST", "/mcp", headers=headers, json=data)


def test_discover_advertises_no_list_changes(client):
    with modern_post(client, types.DiscoverRequest(params=types.RequestParams())) as response:
        assert response.status_code == 200
        response.read()
    capabilities = response.json()["result"]["capabilities"]
    assert capabilities["tools"].get("listChanged") is False
    assert capabilities.get("prompts", {}).get("listChanged", False) is False
    assert capabilities.get("resources", {}).get("listChanged", False) is False
    assert capabilities.get("resources", {}).get("subscribe", False) is False


def test_subscriptions_listen_is_refused_at_once(client):
    request = types.SubscriptionsListenRequest(
        params=types.SubscriptionsListenRequestParams(notifications=types.SubscriptionFilter(tools_list_changed=True))
    )
    with modern_post(client, request) as response:
        # Check the headers before reading the body, so an open event stream fails here instead of hanging.
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/json")
        response.read()
    assert response.json()["error"]["code"] == types.METHOD_NOT_FOUND


@pytest.mark.parametrize("version", [None, "2025-06-18", "2025-11-25", "2026-07-28"])
def test_get_mcp_is_refused_at_once(client, version):
    headers = {"Accept": "text/event-stream"}
    if version:
        headers["MCP-Protocol-Version"] = version
    with client.stream("GET", "/mcp", headers=headers) as response:
        # Check the status before reading the body, so an open event stream fails here instead of hanging.
        assert response.status_code == 405
        assert response.headers["allow"] == "POST"
