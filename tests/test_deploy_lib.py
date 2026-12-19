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
            'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
            'printf "%s" "$FAKE_BODY" > "$out"\n'
            '[ -n "$FAKE_CURL_FAIL" ] && exit 28\n'
            'printf "%s" "$FAKE_STATUS"\n'
        ),
        "uv": 'echo "$FAKE_COUNT"\n',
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


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FAKE_CURL_FAIL": "1"}, "failed"),
        ({"FAKE_STATUS": "403"}, "HTTP 403"),
        ({"FAKE_COUNT": "4"}, "lists 4 tools"),
    ],
)
def test_check_live_failures_each_say_why(fake_bin, tmp_path, env, message):
    result = run(fake_bin, tmp_path, "check_live example.run.app", **env)
    assert result.returncode == 1
    assert message in result.stderr
    assert result.stderr.count("\n") == 1
    assert "SECRET-BODY" not in result.stdout + result.stderr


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
