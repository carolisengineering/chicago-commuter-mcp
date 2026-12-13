from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from commuter_mcp.settings import Settings

BASE = dict(
    feed_api_key="k",
    feed_trip_updates_url="https://x/t",
    feed_vehicle_positions_url="https://x/p",
    feed_alerts_url="https://x/a",
    disclaimer="Not affiliated with the agency.",
)


def make(**over):
    return Settings(_env_file=None, **(BASE | over))


def test_defaults():
    s = make()
    assert s.realtime_ttl_seconds == 30 and s.upstream_timeout_seconds == 5
    assert s.realtime_max_stale_seconds == 300
    assert s.tz == ZoneInfo("America/Chicago")


@pytest.mark.parametrize(
    "over",
    [
        {"disclaimer": "  "},
        {"realtime_ttl_seconds": 29},
        {"feed_alerts_url": ""},
        {"agency_timezone": "Mars/Base"},
    ],
)
def test_rejects_bad_config(over):
    with pytest.raises(ValidationError):
        make(**over)


def test_allowed_hosts_splits_commas(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", "a.example, b.example")
    assert make().allowed_hosts == ["a.example", "b.example"]


def test_repr_does_not_show_the_api_key():
    s = make(feed_api_key="super-secret-token")
    assert "super-secret-token" not in repr(s) and "super-secret-token" not in str(s)
