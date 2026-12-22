"""scripts/ci-deploy.sh in a throwaway repo, with fake curl, uv, gcloud and docker (no network)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

FAKES = {
    "curl": (
        'echo "curl $*" >> "$FAKE_LOG"\n'
        '[ -n "$FAKE_CURL_FAIL" ] && exit 22\n'
        'out=""; w=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; [ "$1" = -w ] && w=1; shift; done\n'
        '[ -n "$out" ] && echo x > "$out"\n'
        '[ -n "$w" ] && printf 200 || echo 2026-01-01\n'
    ),
    "uv": (
        'echo "uv $*" >> "$FAKE_LOG"\n'
        'case "$*" in\n'
        '  *previous-counts*) echo "$FAKE_COUNTS" ;;\n'
        '  *"-c "*) echo "registry/server:live" ;;\n'
        '  *decide*) [ -n "$FAKE_DECIDE_FAIL" ] && { echo "bad published file" >&2; exit 1; }; echo "$FAKE_DECIDE" ;;\n'
        '  *labels*) echo "commit=abc" ;;\n'
        '  *count-tools*) echo 5 ;;\n'
        '  *first-line*) echo LINE-A ;;\n'
        '  *feed-state*) echo "${FAKE_FEED_STATE-ok}" ;;\n'
        '  *schedule.build*) mkdir -p data; echo db > data/schedule.db ;;\n'
        "esac\n"
    ),
    "gcloud": (
        'echo "gcloud $*" >> "$FAKE_LOG"\n'
        'case "$*" in\n'
        '  *"services describe"*) [ -z "$FAKE_SERVICE" ] && { echo "ERROR: PERMISSION_DENIED" >&2; exit 1; }; echo "{}" ;;\n'
        "esac\n"
    ),
    "docker": (
        'echo "docker $*" >> "$FAKE_LOG"\n'
        'case "$1" in\n'
        '  pull) [ -n "$FAKE_PULL_FAIL" ] && exit 1 ;;\n'
        "  create) echo cid ;;\n"
        '  cp) for last; do :; done; echo db > "$last" ;;\n'
        "esac\n"
        "exit 0\n"
    ),
}


@pytest.fixture
def repo(tmp_path):
    """A small git checkout holding copies of the two scripts, with fake tools on PATH."""
    work = tmp_path / "repo"
    (work / "scripts").mkdir(parents=True)
    for name in ("ci-deploy.sh", "deploy-lib.sh"):
        shutil.copy(ROOT / "scripts" / name, work / "scripts" / name)
    (work / ".gitignore").write_text("data/\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in FAKES.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], cwd=work, check=True)
    return work, bin_dir, tmp_path / "log"


def run_ci(repo, **env):
    work, bin_dir, log = repo
    full_env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(work.parent),
        "FAKE_LOG": str(log),
        "FAKE_SERVICE": "commuter-mcp",
        "FAKE_DECIDE": "deploy",
        "LIVE_FEED_RETRY_SECONDS": "0",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_SHA": "abc123",
        "GCP_PROJECT_ID": "proj",
        "GCP_PROJECT_NUMBER": "123",
        "SCHEDULE_ZIP_URL": "https://example.com/a.zip",
        "SCHEDULE_PUBLISHED_URL": "https://example.com/p.txt",
        **env,
    }
    result = subprocess.run(
        ["bash", str(work / "scripts" / "ci-deploy.sh")],
        capture_output=True,
        text=True,
        env=full_env,
        cwd=work,
        check=False,
    )
    return result, (log.read_text() if log.exists() else "")


def test_missing_service_says_to_run_deploy_first(repo):
    result, log = run_ci(repo, FAKE_SERVICE="")
    assert result.returncode == 1
    assert "PERMISSION_DENIED" in result.stderr
    assert "Could not read the commuter-mcp service." in result.stderr
    assert "run scripts/deploy.sh first, then rerun scripts/setup-gcp.sh." in result.stderr
    assert "docker" not in log


def test_happy_run_never_lists_services(repo):
    result, log = run_ci(repo)
    assert result.returncode == 0, result.stderr
    assert "services describe" in log
    assert "services list" not in log


def test_unchanged_schedule_event_skips(repo):
    result, log = run_ci(repo, GITHUB_EVENT_NAME="schedule", FAKE_DECIDE="skip")
    assert result.returncode == 0
    assert "Schedule and commit unchanged; nothing to deploy." in result.stdout
    assert "Live check:" in result.stdout
    assert "tools/list" in log
    assert "docker" not in log


def test_unchanged_schedule_event_fails_when_the_live_feed_is_down(repo):
    result, log = run_ci(repo, GITHUB_EVENT_NAME="schedule", FAKE_DECIDE="skip", FAKE_FEED_STATE="unavailable")
    assert result.returncode != 0
    assert "alerts feed is unavailable" in result.stderr
    assert "docker" not in log


def test_unreadable_published_file_fails_without_deploying(repo):
    result, log = run_ci(repo, GITHUB_EVENT_NAME="schedule", FAKE_DECIDE_FAIL="1")
    assert result.returncode != 0
    assert "docker" not in log


@pytest.mark.parametrize(
    ("event", "accept", "expected"),
    [
        ("workflow_dispatch", "true", True),
        ("workflow_dispatch", "false", False),
        ("push", "true", False),
    ],
)
def test_accept_smaller_only_for_a_manual_run_that_asks(repo, event, accept, expected):
    result, log = run_ci(repo, GITHUB_EVENT_NAME=event, ACCEPT_SMALLER=accept)
    assert result.returncode == 0, result.stderr
    assert ("--accept-smaller" in log) is expected


def test_failed_pull_says_the_live_image_is_gone(repo):
    result, log = run_ci(repo, FAKE_PULL_FAIL="1")
    assert result.returncode == 1
    assert "could not pull the live image (deleted from the registry?)" in result.stderr
    assert "buildx" not in log


def test_push_run_updates_only_image_and_labels(repo):
    work = repo[0]
    result, log = run_ci(repo)
    assert result.returncode == 0, result.stderr
    deploy = next(line for line in log.splitlines() if line.startswith("gcloud run deploy"))
    assert "--update-labels commit=abc" in deploy
    for flag in ("--env-vars-file", "--set-secrets", "--service-account"):
        assert flag not in deploy
    status = subprocess.run(["git", "status", "--porcelain"], cwd=work, capture_output=True, text=True)
    assert status.stdout == ""
    assert "-dirty" not in log


def test_failed_published_download_stops_before_deciding(repo):
    result, log = run_ci(repo, GITHUB_EVENT_NAME="schedule", FAKE_CURL_FAIL="1")
    assert result.returncode != 0
    assert "decide" not in log
    assert "docker" not in log


def test_push_run_never_checks_the_published_file(repo):
    result, log = run_ci(repo)
    assert result.returncode == 0, result.stderr
    assert "decide" not in log
    assert "example.com/p.txt" not in log


FALLBACK = "The service has no schedule-count labels; reading the previous schedule from the live image."


def test_counts_from_labels_skip_the_image_download(repo):
    result, log = run_ci(repo, FAKE_COUNTS="120 3400")
    assert result.returncode == 0, result.stderr
    assert "--previous-stations 120 --previous-departures 3400" in log
    for step in ("docker pull", "docker create", "docker cp", "docker rm"):
        assert step not in log
    assert "buildx" in log
    assert FALLBACK not in result.stdout


def test_missing_counts_fall_back_to_the_image(repo):
    result, log = run_ci(repo)
    assert result.returncode == 0, result.stderr
    assert FALLBACK in result.stdout.splitlines()
    assert "docker pull" in log
    assert "--previous-stations" not in log


def test_counts_and_accept_smaller_both_reach_the_build(repo):
    result, log = run_ci(repo, GITHUB_EVENT_NAME="workflow_dispatch", ACCEPT_SMALLER="true", FAKE_COUNTS="120 3400")
    assert result.returncode == 0, result.stderr
    build = next(line for line in log.splitlines() if "schedule.build" in line)
    assert "--accept-smaller" in build and "--previous-stations 120" in build
