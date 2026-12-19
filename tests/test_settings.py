from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from commuter_mcp.settings import BuildSettings, Settings
from tests.doubles import BASE


@pytest.fixture(autouse=True)
def no_settings_in_the_environment(monkeypatch):
    """Exported shell variables must not leak into these tests."""
    for field in (*Settings.model_fields, *BuildSettings.model_fields):
        monkeypatch.delenv(field.upper(), raising=False)


def make(**over):
    return Settings(_env_file=None, **(BASE | over))


def make_without_hosts():
    """Settings built with no allowed_hosts argument, so the ALLOWED_HOSTS variable is what gets parsed."""
    return Settings(_env_file=None, **{k: v for k, v in BASE.items() if k != "allowed_hosts"})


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
    assert make_without_hosts().allowed_hosts == ["a.example", "b.example"]


def test_repr_does_not_show_the_api_key():
    s = make(feed_api_key="super-secret-token")
    assert "super-secret-token" not in repr(s) and "super-secret-token" not in str(s)


def test_station_aliases_parse_from_text(monkeypatch):
    monkeypatch.setenv("STATION_ALIASES", "downtown=CENTRAL, the point = HARBOR,")
    assert make().station_aliases == {"downtown": "CENTRAL", "the point": "HARBOR"}


def test_station_aliases_default_to_none_and_reject_bad_entries(monkeypatch):
    assert make().station_aliases == {}
    monkeypatch.setenv("STATION_ALIASES", "downtown")
    with pytest.raises(ValidationError):
        make()


def test_build_settings_need_only_the_schedule_urls(monkeypatch):
    for name in ("FEED_API_KEY", "FEED_TRIP_UPDATES_URL", "FEED_VEHICLE_POSITIONS_URL", "FEED_ALERTS_URL", "DISCLAIMER"):
        monkeypatch.delenv(name, raising=False)
    s = BuildSettings(_env_file=None, schedule_zip_url="https://x/z", schedule_published_url="https://x/p")
    assert s.tz == ZoneInfo("America/Chicago")
    with pytest.raises(ValidationError):
        BuildSettings(_env_file=None, schedule_zip_url="https://x/z", schedule_published_url="")
    with pytest.raises(ValidationError):
        BuildSettings(_env_file=None, schedule_zip_url="https://x/z", schedule_published_url="https://x/p",
                      agency_timezone="Mars/Base")


def test_exported_variables_do_not_reach_the_defaults(monkeypatch):
    # The autouse fixture runs first; a variable set after it is the only way in.
    monkeypatch.setenv("REALTIME_TTL_SECONDS", "45")
    assert make().realtime_ttl_seconds == 45


@pytest.mark.parametrize(
    "over",
    [
        {"feed_api_key": "   "},
        {"feed_alerts_url": "   "},
        {"feed_trip_updates_url": "not a url"},
        {"feed_vehicle_positions_url": "ftp://x/p"},
        {"feed_alerts_url": "https://"},
    ],
)
def test_rejects_blank_key_and_non_urls(over):
    with pytest.raises(ValidationError):
        make(**over)


def test_key_and_urls_are_trimmed():
    s = make(feed_api_key=" k \n", feed_alerts_url=" https://x/a ")
    assert (s.feed_api_key, s.feed_alerts_url) == ("k", "https://x/a")


@pytest.mark.parametrize("text", ["", "  ", " , ,"])
def test_allowed_hosts_must_name_a_host(monkeypatch, text):
    monkeypatch.setenv("ALLOWED_HOSTS", text)
    with pytest.raises(ValidationError):
        make_without_hosts()


def test_allowed_hosts_accepts_a_json_list(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", '["a.example", "b.example"]')
    assert make_without_hosts().allowed_hosts == ["a.example", "b.example"]


def test_build_settings_reject_non_urls():
    with pytest.raises(ValidationError):
        BuildSettings(_env_file=None, schedule_zip_url="schedule.zip", schedule_published_url="https://x/p")


def test_allowed_hosts_is_required():
    without = {k: v for k, v in BASE.items() if k != "allowed_hosts"}
    with pytest.raises(ValidationError, match="allowed_hosts"):
        Settings(_env_file=None, **without)


def test_allowed_origins_default_to_none_and_split_commas(monkeypatch):
    assert make().allowed_origins == []
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.example, https://b.example")
    assert make().allowed_origins == ["https://a.example", "https://b.example"]
