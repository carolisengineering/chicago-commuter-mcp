"""scripts/deploy-lib.sh with fake curl, gcloud, docker and uv on PATH (no network)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "scripts" / "deploy-lib.sh"


@pytest.fixture
def fake_bin(tmp_path):
    """Fake tools that log their arguments; curl and uv behavior come from environment variables."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scripts = {
        "curl": (
            'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; [ "$1" = -d ] && echo "$2" >> "$FAKE_LOG"; shift; done\n'
            'printf "%s" "$FAKE_BODY" > "$out"\n'
            '[ -n "$FAKE_CURL_FAIL" ] && { echo "curl: (7) Failed to connect" >&2; exit 28; }\n'
            'printf "%s" "$FAKE_STATUS"\n'
        ),
        "uv": (
            'case "$*" in\n'
            '  *count-tools*) echo "$FAKE_COUNT" ;;\n'
            '  *first-line*) [ -n "$FAKE_FIRST_LINE_FAIL" ] && exit 1; echo "${FAKE_FIRST_LINE-LINE-A}" ;;\n'
            "  *feed-state*)\n"
            '    n=$(cat "$HOME/feed-count" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$HOME/feed-count"\n'
            '    echo "feed-state" >> "$FAKE_LOG"\n'
            '    set -- ${FAKE_FEED_STATES-ok}; [ "$n" -gt $# ] && n=$#; eval "echo \\${$n}" ;;\n'
            "esac\n"
        ),
        "gcloud": 'echo "gcloud $*" >> "$FAKE_LOG"\n',
        "docker": 'echo "docker $*" >> "$FAKE_LOG"\necho "build noise"\n',
    }
    for name, body in scripts.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    return bin_dir


def run(fake_bin, tmp_path, command, **env):
    full_env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "FAKE_LOG": str(tmp_path / "log"),
        "FAKE_BODY": "SECRET-BODY",
        "FAKE_STATUS": "200",
        "FAKE_COUNT": "5",
        "HOME": str(tmp_path),
        "LIVE_FEED_RETRY_SECONDS": "0",
        **env,
    }
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source {LIB}; {command}"],
        capture_output=True,
        text=True,
        env=full_env,
        cwd=ROOT,
        check=False,
    )


def test_check_live_passes_quietly(fake_bin, tmp_path):
    result = run(fake_bin, tmp_path, "check_live example.run.app")
    assert result.returncode == 0
    assert "SECRET-BODY" not in result.stdout + result.stderr
    assert result.stderr == ""
    assert "Live check: https://example.run.app/mcp lists 5 tools, and the alerts feed answered." in result.stdout
    log = (tmp_path / "log").read_text()
    assert log.index('"line":""') < log.index('"line":"LINE-A"')


def test_check_live_retries_a_feed_blip(fake_bin, tmp_path):
    result = run(fake_bin, tmp_path, "check_live example.run.app", FAKE_FEED_STATES="unavailable ok")
    assert result.returncode == 0
    assert result.stderr == ""
    assert "trying again in 0 seconds" in result.stdout
    assert (tmp_path / "log").read_text().count("feed-state") == 2


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FAKE_CURL_FAIL": "1"}, "failed"),
        ({"FAKE_STATUS": "403"}, "HTTP 403"),
        ({"FAKE_COUNT": "4"}, "lists 4 tools"),
        ({"FAKE_FEED_STATES": "unavailable unavailable"}, "its alerts feed is unavailable (checked twice,"),
        ({"FAKE_FEED_STATES": "error"}, "answered line_status with an error"),
        ({"FAKE_FIRST_LINE_FAIL": "1"}, "could not read the line_status reply"),
        ({"FAKE_FIRST_LINE": 'BAD"ID'}, "could not read the line_status reply"),
    ],
)
def test_check_live_failures_each_say_why(fake_bin, tmp_path, env, message):
    result = run(fake_bin, tmp_path, "check_live example.run.app", **env)
    assert result.returncode == 1
    assert message in result.stderr
    assert result.stderr.count("\n") == 1
    assert "SECRET-BODY" not in result.stdout + result.stderr


def test_check_live_curl_failure_is_one_line_with_the_exit_code(fake_bin, tmp_path):
    result = run(fake_bin, tmp_path, "check_live example.run.app", FAKE_CURL_FAIL="1")
    assert result.returncode == 1
    assert result.stderr.count("\n") == 1
    assert "curl exit 28" in result.stderr
    assert "Failed to connect" not in result.stderr


@pytest.mark.parametrize("wait", ["abc", "-1", "1.5", ""])
def test_check_live_rejects_a_bad_retry_wait(fake_bin, tmp_path, wait):
    result = run(fake_bin, tmp_path, "check_live example.run.app", LIVE_FEED_RETRY_SECONDS=wait)
    assert result.returncode == 1
    assert result.stderr == "error: LIVE_FEED_RETRY_SECONDS must be a whole number of seconds.\n"
    log = tmp_path / "log"
    assert not log.exists() or "jsonrpc" not in log.read_text()


def test_check_live_leaves_no_temp_file(fake_bin, tmp_path):
    temp = tmp_path / "tmp"
    temp.mkdir()
    assert run(fake_bin, tmp_path, "check_live example.run.app", TMPDIR=str(temp)).returncode == 0
    assert run(fake_bin, tmp_path, "check_live example.run.app", TMPDIR=str(temp), FAKE_STATUS="403").returncode == 1
    assert list(temp.iterdir()) == []


def test_push_image_prints_only_the_reference(fake_bin, tmp_path):
    result = run(fake_bin, tmp_path, "push_image my-project abc-20261218-0900")
    assert result.returncode == 0
    assert result.stdout == "us-central1-docker.pkg.dev/my-project/commuter-mcp/server:abc-20261218-0900\n"
    log = (tmp_path / "log").read_text()
    assert "buildx build --platform linux/amd64 --provenance=false --push" in log


def test_service_host():
    result = subprocess.run(
        ["bash", "-c", f"source {LIB}; service_host 123"], capture_output=True, text=True, check=True
    )
    assert result.stdout == "commuter-mcp-123.us-central1.run.app\n"
