"""The helpers that decide whether to deploy, label a deploy, and check one."""

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests.doubles import PUBLISHED

SPEC = importlib.util.spec_from_file_location(
    "deploy_steps", Path(__file__).resolve().parent.parent / "scripts" / "deploy_steps.py"
)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)
published_label, schedule_labels, needs_deploy = module.published_label, module.schedule_labels, module.needs_deploy
keepalive_notice, tool_count, main = module.keepalive_notice, module.tool_count, module.main

LABEL = published_label(PUBLISHED)
PUBLISHED_TEXT = "03/09/27 02:20:03 AM America/Chicago\n"


def run(*argv):
    return main(list(argv))


def test_published_label_is_utc_and_label_safe():
    assert published_label(datetime(2026, 12, 18, 3, 0, tzinfo=ZoneInfo("America/Chicago"))) == "20261218t090000z"


def test_schedule_labels_read_the_file(schedule_db):
    assert schedule_labels(schedule_db, "abc123") == f"schedule-published={LABEL},commit=abc123"


@pytest.mark.parametrize(
    "live, expected",
    [
        ({"schedule-published": LABEL, "commit": "abc"}, False),
        ({"schedule-published": LABEL, "commit": "old"}, True),
        ({"schedule-published": "20200101t000000z", "commit": "abc"}, True),
        ({}, True),
    ],
)
def test_needs_deploy_unless_both_labels_match(live, expected):
    assert needs_deploy(live, PUBLISHED, "abc") is expected


def decide(tmp_path, published, service, commit="abc"):
    (tmp_path / "pub").write_text(published)
    (tmp_path / "svc.json").write_text(service)
    return run("decide", "--published-file", str(tmp_path / "pub"), "--service-json", str(tmp_path / "svc.json"),
               "--commit", commit)


def test_decide_deploys_when_the_service_has_no_labels(tmp_path, capsys):
    assert decide(tmp_path, PUBLISHED_TEXT, '{"metadata": {"name": "commuter-mcp"}}') == 0
    assert capsys.readouterr().out == "deploy\n"


def test_decide_deploys_when_labels_are_null(tmp_path, capsys):
    assert decide(tmp_path, PUBLISHED_TEXT, '{"metadata": {"labels": null}}') == 0
    assert capsys.readouterr().out == "deploy\n"


def test_decide_skips_when_both_labels_match(tmp_path, capsys):
    service = json.dumps({"metadata": {"labels": {"schedule-published": LABEL, "commit": "abc"}}})
    assert decide(tmp_path, PUBLISHED_TEXT, service) == 0
    assert capsys.readouterr().out == "skip\n"


def test_decide_deploys_when_the_commit_changed(tmp_path, capsys):
    service = json.dumps({"metadata": {"labels": {"schedule-published": LABEL, "commit": "abc"}}})
    assert decide(tmp_path, PUBLISHED_TEXT, service, commit="new") == 0
    assert capsys.readouterr().out == "deploy\n"


@pytest.mark.parametrize(
    "text", ["<html>Service Unavailable</html>", "", "03/09/27 02:20:03 AM Not/AZone", "13/45/27 02:20:03 AM America/Chicago"]
)
def test_decide_fails_on_an_unreadable_published_file(tmp_path, capsys, text):
    assert decide(tmp_path, text, '{"metadata": {"labels": {}}}') == 1
    out, err = capsys.readouterr()
    assert out == "" and "published" in err


def test_labels_subcommand_prints_the_labels(schedule_db, capsys):
    assert run("labels", "--schedule", str(schedule_db), "--commit", "abc") == 0
    assert capsys.readouterr().out == f"schedule-published={LABEL},commit=abc\n"


@pytest.mark.parametrize("days, expected", [(49, None), (50, "10 days"), (61, "0 days")])
def test_keepalive_notice_starts_at_day_50(days, expected):
    now = datetime(2027, 3, 1, tzinfo=UTC)
    notice = keepalive_notice(now - timedelta(days=days), now)
    assert notice is None if expected is None else expected in notice


def test_keepalive_notice_says_what_to_do():
    now = datetime(2027, 3, 1, tzinfo=UTC)
    notice = keepalive_notice(now - timedelta(days=55), now)
    assert "merge" in notice.lower() and '"Enable workflow"' in notice


def test_keepalive_subcommand_prints_the_notice_or_nothing(capsys):
    now = datetime.now(UTC)
    assert run("keepalive", "--last-change", (now - timedelta(days=10)).isoformat()) == 0
    assert capsys.readouterr().out == ""
    assert run("keepalive", "--last-change", (now - timedelta(days=55)).isoformat()) == 0
    assert "Enable workflow" in capsys.readouterr().out


REPLY = {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": n} for n in "abcde"]}}


def test_tool_count_reads_json_and_event_streams():
    assert tool_count(json.dumps(REPLY)) == 5
    assert tool_count(f"event: message\ndata: {json.dumps(REPLY)}\n\n") == 5


def test_tool_count_subcommand_reads_standard_input(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(REPLY)))
    assert run("count-tools") == 0
    assert capsys.readouterr().out == "5\n"
