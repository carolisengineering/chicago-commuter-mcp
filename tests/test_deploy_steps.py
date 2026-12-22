"""The helpers that decide whether to deploy, label a deploy, and check one."""

import importlib.util
import io
import json
import re
import sqlite3
from contextlib import closing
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
commit_label = module.commit_label
keepalive_notice, tool_count, main = module.keepalive_notice, module.tool_count, module.main
tool_envelope, first_line, feed_state = module.tool_envelope, module.first_line, module.feed_state
previous_counts = module.previous_counts

LABEL = published_label(PUBLISHED)
PUBLISHED_TEXT = "03/09/27 02:20:03 AM America/Chicago\n"


def run(*argv):
    return main(list(argv))


def test_published_label_is_utc_and_label_safe():
    assert published_label(datetime(2026, 12, 18, 3, 0, tzinfo=ZoneInfo("America/Chicago"))) == "20261218t090000z"


def _counts(schedule_db):
    with closing(sqlite3.connect(schedule_db)) as con:
        return tuple(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("stations", "departures"))


def _expected_labels(schedule_db, commit):
    stations, departures = _counts(schedule_db)
    return f"schedule-published={LABEL},schedule-stations={stations},schedule-departures={departures},commit={commit}"


def test_schedule_labels_read_the_file(schedule_db):
    assert schedule_labels(schedule_db, "abc123") == _expected_labels(schedule_db, "abc123")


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
    assert capsys.readouterr().out == _expected_labels(schedule_db, "abc") + "\n"


@pytest.mark.parametrize("days, expected", [(49, None), (50, "turns off in 10 days"), (61, "turns off in 0 days")])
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


def test_tool_count_reads_crlf_and_multi_event_streams():
    reply = json.dumps(REPLY)
    assert tool_count(f"event: message\r\ndata: {reply}\r\n\r\n") == 5
    ping = 'data: {"jsonrpc": "2.0", "method": "ping"}'
    assert tool_count(f"{ping}\n\nevent: message\ndata: {reply}\n\n") == 5


def test_tool_count_subcommand_reads_standard_input(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(REPLY)))
    assert run("count-tools") == 0
    assert capsys.readouterr().out == "5\n"


ENVELOPE = {"error": {"kind": "not_found", "candidates": ["LINE-A", "LINE-B"]}}
CALL_REPLY = {
    "jsonrpc": "2.0",
    "id": 2,
    "result": {"content": [{"type": "text", "text": json.dumps(ENVELOPE)}], "isError": False},
}


def test_tool_envelope_reads_json_and_events():
    reply = json.dumps(CALL_REPLY)
    other = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": '{"data": {}}'}]}})
    assert tool_envelope(reply) == ENVELOPE
    assert tool_envelope(f"event: message\ndata: {other}\n\nevent: message\ndata: {reply}\n\n") == ENVELOPE


@pytest.mark.parametrize("decoded", ["no metadata here", ["data"]])
def test_tool_envelope_rejects_a_non_object(decoded):
    reply = {"result": {"content": [{"type": "text", "text": json.dumps(decoded)}]}}
    with pytest.raises(ValueError):
        tool_envelope(json.dumps(reply))


def test_first_line_takes_the_first_candidate():
    assert first_line(ENVELOPE) == "LINE-A"


@pytest.mark.parametrize(
    "envelope",
    [
        {"data": {}},
        {"error": {"kind": "unavailable", "candidates": []}},
        {"error": {"kind": "not_found", "candidates": []}},
    ],
)
def test_first_line_rejects_other_replies(envelope):
    with pytest.raises(ValueError):
        first_line(envelope)


def test_feed_state_values():
    assert feed_state({"data": {}}) == "ok"
    assert feed_state({"error": {"kind": "unavailable"}}) == "unavailable"
    assert feed_state(ENVELOPE) == "error"
    assert feed_state({"error": {"kind": "not_found"}, "data": None}) == "error"
    assert feed_state({"data": None}) == "error"


@pytest.mark.parametrize("command", ["first-line", "feed-state"])
def test_cli_unreadable_reply_exits_1_without_echoing(monkeypatch, capsys, command):
    monkeypatch.setattr("sys.stdin", io.StringIO("SECRET-BODY"))
    assert run(command) == 1
    captured = capsys.readouterr()
    assert "SECRET-BODY" not in captured.out + captured.err
    assert captured.err.count("\n") == 1


@pytest.mark.parametrize(("command", "expected"), [("first-line", "LINE-A"), ("feed-state", "error")])
def test_cli_prints_the_answer(monkeypatch, capsys, command, expected):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(CALL_REPLY)))
    assert run(command) == 0
    assert capsys.readouterr().out == f"{expected}\n"


SHA256_ID = "0123456789abcdef" * 4


def test_cli_commit_label(capsys):
    assert run("commit-label", "--commit", SHA256_ID) == 0
    assert capsys.readouterr().out == f"{SHA256_ID[:40]}\n"


def test_labels_keep_the_commit_label_within_the_cloud_run_limit(schedule_db, capsys):
    assert run("labels", "--schedule", str(schedule_db), "--commit", SHA256_ID) == 0
    out = capsys.readouterr().out.strip()
    values = dict(pair.split("=") for pair in out.split(","))
    assert len(values["commit"]) == 40 and values["commit"] == SHA256_ID[:40]
    assert all(len(v) <= 63 and re.fullmatch(r"[a-z0-9_-]+", v) for v in values.values())


def test_decide_skips_when_the_live_label_is_the_short_form_of_the_full_id(tmp_path, capsys):
    service = json.dumps({"metadata": {"labels": {"schedule-published": LABEL, "commit": SHA256_ID[:40]}}})
    assert decide(tmp_path, PUBLISHED_TEXT, service, commit=SHA256_ID) == 0
    assert capsys.readouterr().out == "skip\n"


@pytest.mark.parametrize("commit", ["unreleased", "a" * 40])
def test_commit_label_passes_short_values_through(commit):
    assert commit_label(commit) == commit


BOTH = {"schedule-stations": "120", "schedule-departures": "3400"}


@pytest.mark.parametrize(
    "labels, expected",
    [
        (BOTH, (120, 3400)),
        ({"schedule-stations": "120"}, None),
        ({"schedule-departures": "3400"}, None),
        ({**BOTH, "schedule-stations": "abc"}, None),
        ({**BOTH, "schedule-departures": "0"}, None),
        ({**BOTH, "schedule-stations": "-5"}, None),
        ({**BOTH, "schedule-departures": ""}, None),
        ({**BOTH, "schedule-stations": "\uff11\uff12"}, None),  # full-width digits
        ({**BOTH, "schedule-stations": " 120"}, None),
        ({}, None),
    ],
)
def test_previous_counts(labels, expected):
    assert previous_counts(labels) == expected


def previous(tmp_path, service):
    (tmp_path / "svc.json").write_text(service)
    return run("previous-counts", "--service-json", str(tmp_path / "svc.json"))


def test_previous_counts_subcommand_prints_both(tmp_path, capsys):
    assert previous(tmp_path, json.dumps({"metadata": {"labels": {**BOTH, "commit": "abc"}}})) == 0
    assert capsys.readouterr().out == "120 3400\n"


@pytest.mark.parametrize("service", ['{"metadata": {"labels": null}}', '{"spec": {}}', '{"metadata": null}'])
def test_previous_counts_subcommand_prints_nothing_without_labels(tmp_path, capsys, service):
    assert previous(tmp_path, service) == 0
    assert capsys.readouterr().out == ""
