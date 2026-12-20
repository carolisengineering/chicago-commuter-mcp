"""The container build files keep local-only files out of the image and run as non-root."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_dockerignore_keeps_local_files_out():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    for pattern in [".env", ".git", "tests", ".superpowers", "metra-mcp-notes.md", ".venv", "**/__pycache__"]:
        assert pattern in lines


def test_image_runs_as_a_non_root_user():
    users = [line.split()[1] for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("USER ")]
    assert users
    assert users[-1] not in ("root", "0")


def test_image_installs_the_project_non_editable():
    syncs = [line for line in (ROOT / "Dockerfile").read_text().splitlines() if "uv sync" in line]
    assert syncs
    assert "--no-editable" in syncs[-1]


def test_ci_credentials_file_is_ignored_by_git_and_docker():
    for name in (".gitignore", ".dockerignore"):
        assert "gha-creds-*.json" in (ROOT / name).read_text().splitlines()


def test_cleanup_policy_keeps_four_images():
    script = (ROOT / "scripts" / "setup-gcp.sh").read_text()
    assert '"keepCount": 4' in script
    assert "keep-newest-4" in script
    scanned = (
        script,
        (ROOT / "docs" / "deploy.md").read_text(),
        (ROOT / "docs" / "design.md").read_text(),
        (ROOT / "scripts" / "deploy.sh").read_text(),
    )
    for text in scanned:
        for stale in ('keepCount": 2', "2 newest", "keeps 2", "2-image"):
            assert stale not in text


def test_dry_run_prints_the_real_commit_label():
    script = (ROOT / "scripts" / "deploy.sh").read_text()
    lines = script.splitlines()
    # On its own line, so a failing uv or Python stops the script instead of printing an empty label.
    assert 'COMMIT_LABEL="$(uv run python scripts/deploy_steps.py commit-label --commit "$COMMIT")"' in lines
    assert 'echo "commit label: ${COMMIT_LABEL}"' in lines


def test_check_live_comment_matches_its_default():
    lib = (ROOT / "scripts" / "deploy-lib.sh").read_text()
    assert "LIVE_FEED_RETRY_SECONDS:-60" not in lib
    assert "(60 when unset; must be a whole number)" in lib
