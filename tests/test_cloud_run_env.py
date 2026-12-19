"""The settings file handed to Cloud Run carries server settings and never the feed key."""

import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "cloud_run_env", Path(__file__).resolve().parent.parent / "scripts" / "cloud_run_env.py"
)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)
cloud_run_env, main = module.cloud_run_env, module.main

DOTENV = {"FEED_API_KEY": "secret", "FEED_TRIP_UPDATES_URL": "https://x/t", "FEED_VEHICLE_POSITIONS_URL": "https://x/p",
          "FEED_ALERTS_URL": "https://x/a", "DISCLAIMER": 'Not "official", costs $0, ${HOME}\nsee site \U0001F686.',
          "SCHEDULE_ZIP_URL": "https://x/z", "SCHEDULE_PUBLISHED_URL": "https://x/pub", "STATION_ALIASES": "",
          "ALLOWED_ORIGINS": "https://claude.ai", "ALLOWED_HOSTS": "localhost:8080", "SCHEDULE_PATH": "data/schedule.db"}


def test_passes_server_settings_and_never_the_key():
    env = cloud_run_env(DOTENV, "commuter-mcp-123.us-central1.run.app")
    assert "FEED_API_KEY" not in env and "SCHEDULE_ZIP_URL" not in env and "SCHEDULE_PUBLISHED_URL" not in env
    assert env["ALLOWED_HOSTS"] == "commuter-mcp-123.us-central1.run.app"
    assert env["SCHEDULE_PATH"] == "/app/data/schedule.db" and env["ALLOWED_ORIGINS"] == "https://claude.ai"
    assert "STATION_ALIASES" not in env


def test_nothing_else_passes():
    assert set(cloud_run_env(DOTENV, "h")) == {
        "FEED_TRIP_UPDATES_URL", "FEED_VEHICLE_POSITIONS_URL", "FEED_ALERTS_URL", "DISCLAIMER",
        "ALLOWED_ORIGINS", "ALLOWED_HOSTS", "SCHEDULE_PATH",
    }


@pytest.mark.parametrize("blank", ["", "   ", None])
@pytest.mark.parametrize("key", ["FEED_TRIP_UPDATES_URL", "FEED_VEHICLE_POSITIONS_URL", "FEED_ALERTS_URL", "DISCLAIMER"])
def test_blank_required_value_counts_as_missing(key, blank):
    with pytest.raises(ValueError) as error:
        cloud_run_env({**DOTENV, key: blank}, "h")
    assert f"missing or blank: {key}" in str(error.value)


def test_timezone_is_optional_but_passed_when_present():
    assert "AGENCY_TIMEZONE" not in cloud_run_env(DOTENV, "h")
    assert cloud_run_env({**DOTENV, "AGENCY_TIMEZONE": "America/Chicago"}, "h")["AGENCY_TIMEZONE"] == "America/Chicago"


@pytest.mark.parametrize("key", ["FEED_TRIP_UPDATES_URL", "FEED_VEHICLE_POSITIONS_URL", "FEED_ALERTS_URL", "DISCLAIMER"])
def test_missing_required_key_is_named_without_values(key):
    dotenv = {k: v for k, v in DOTENV.items() if k != key}
    with pytest.raises(ValueError) as error:
        cloud_run_env(dotenv, "h")
    assert key in str(error.value) and "https://x" not in str(error.value)


def test_missing_key_fails_the_command_line(tmp_path, capsys):
    dotenv = tmp_path / ".env"
    dotenv.write_text("FEED_API_KEY=secret\n")
    out = tmp_path / "env.yaml"
    assert main(["--env-file", str(dotenv), "--allowed-hosts", "h", "--out", str(out)]) != 0
    assert not out.exists()
    assert "FEED_TRIP_UPDATES_URL" in capsys.readouterr().err


def test_disclaimer_survives_the_file(tmp_path, capsys):
    dotenv = tmp_path / ".env"
    dotenv.write_text("".join(f"{k}={json.dumps(v, ensure_ascii=False)}\n" for k, v in DOTENV.items()), encoding="utf-8")
    out = tmp_path / "env.yaml"
    assert main(["--env-file", str(dotenv), "--allowed-hosts", "h.run.app", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["DISCLAIMER"] == DOTENV["DISCLAIMER"]
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert capsys.readouterr() == ("", "")


def test_refuses_to_overwrite_an_existing_file(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("".join(f"{k}={json.dumps(v, ensure_ascii=False)}\n" for k, v in DOTENV.items()), encoding="utf-8")
    out = tmp_path / "env.yaml"
    out.write_text("x")
    with pytest.raises(FileExistsError):
        main(["--env-file", str(dotenv), "--allowed-hosts", "h", "--out", str(out)])
