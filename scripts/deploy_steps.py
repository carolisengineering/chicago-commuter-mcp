"""Small helpers the deploy scripts and the CI timer call from bash.

Usage:
  python scripts/deploy_steps.py labels --schedule PATH --commit SHA
  python scripts/deploy_steps.py decide --published-file PATH --service-json PATH --commit SHA
  python scripts/deploy_steps.py keepalive --last-change ISO8601
  python scripts/deploy_steps.py count-tools   (reads a tools/list reply on standard input)
  python scripts/deploy_steps.py first-line    (reads a line_status reply on standard input)
  python scripts/deploy_steps.py feed-state    (reads a line_status reply on standard input)

Each subcommand prints only its answer.
"""

import argparse
import json
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from commuter_mcp.schedule.build import parse_published

KEEPALIVE_TITLE = "Deploy timer turns off soon"
WARN_AFTER_DAYS = 50
DISABLE_AFTER_DAYS = 60


def published_label(published_at: datetime) -> str:
    """The time in UTC in a form Cloud Run accepts as a label value, such as `20261218t090000z`."""
    return published_at.astimezone(UTC).strftime("%Y%m%dt%H%M%Sz")


def commit_label(commit: str) -> str:
    """The commit as a label value. A SHA-256 commit ID is 64 characters and Cloud Run allows 63, so keep 40."""
    return commit[:40]


def schedule_labels(schedule_db: Path, commit: str) -> str:
    con = sqlite3.connect(f"file:{schedule_db}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM meta WHERE key = 'published_at'").fetchone()
    finally:
        con.close()
    if row is None:
        raise ValueError(f"{schedule_db} has no published_at")
    return f"schedule-published={published_label(datetime.fromisoformat(row[0]))},commit={commit_label(commit)}"


def needs_deploy(live_labels: Mapping[str, str], published_at: datetime, commit: str) -> bool:
    return not (
        live_labels.get("schedule-published") == published_label(published_at) and live_labels.get("commit") == commit_label(commit)
    )


def keepalive_notice(last_change: datetime, now: datetime) -> str | None:
    days = (now - last_change).days
    if days < WARN_AFTER_DAYS:
        return None
    left = max(DISABLE_AFTER_DAYS - days, 0)
    return (
        f"GitHub turns off scheduled workflows after {DISABLE_AFTER_DAYS} days without repository activity. "
        f"The last change was {days} days ago, so the deploy timer turns off in {left} days.\n\n"
        'Merge anything to keep it running, or press "Enable workflow" on the Actions tab after it stops.'
    )


def _reply(body: str) -> dict:
    """The JSON-RPC reply in a response body, as plain JSON or server-sent events (the last `data:` line wins)."""
    text = body.strip()
    if not text.startswith("{"):
        data = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        if not data:
            raise ValueError("no data line in the reply")
        text = data[-1]
    return json.loads(text)


def tool_count(body: str) -> int:
    """Tools in a `tools/list` reply."""
    return len(_reply(body)["result"]["tools"])


def tool_envelope(body: str) -> dict:
    """The envelope a tool returned, from a `tools/call` reply."""
    envelope = json.loads(_reply(body)["result"]["content"][0]["text"])
    if not isinstance(envelope, dict):
        raise ValueError("the tool reply is not an envelope")
    return envelope


def first_line(envelope: Mapping) -> str:
    """The first line ID that a not_found reply lists as a candidate."""
    error = envelope.get("error") or {}
    candidates = error.get("candidates") or []
    if error.get("kind") != "not_found" or not candidates:
        raise ValueError("the reply lists no candidates")
    return str(candidates[0])


def feed_state(envelope: Mapping) -> str:
    """`ok` when the reply has data, `unavailable` when the feed is down, `error` for any other error."""
    if envelope.get("data") is not None and "error" not in envelope:
        return "ok"
    if (envelope.get("error") or {}).get("kind") == "unavailable":
        return "unavailable"
    return "error"


def _decide(args: argparse.Namespace) -> int:
    try:
        published_at = parse_published(Path(args.published_file).read_text())
    except (ValueError, KeyError, OSError) as error:  # ZoneInfoNotFoundError is a KeyError
        print(f"Cannot read the published time: {error!r}", file=sys.stderr)
        return 1
    service = json.loads(Path(args.service_json).read_text())
    labels = (service.get("metadata") or {}).get("labels") or {}
    print("deploy" if needs_deploy(labels, published_at, args.commit) else "skip")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    labels = commands.add_parser("labels")
    labels.add_argument("--schedule", type=Path, required=True)
    labels.add_argument("--commit", required=True)

    decide = commands.add_parser("decide")
    decide.add_argument("--published-file", required=True)
    decide.add_argument("--service-json", required=True)
    decide.add_argument("--commit", required=True)

    keepalive = commands.add_parser("keepalive")
    keepalive.add_argument("--last-change", required=True)

    commit = commands.add_parser("commit-label")
    commit.add_argument("--commit", required=True)

    commands.add_parser("count-tools")
    commands.add_parser("first-line")
    commands.add_parser("feed-state")

    args = parser.parse_args(argv)
    if args.command == "labels":
        print(schedule_labels(args.schedule, args.commit))
    elif args.command == "decide":
        return _decide(args)
    elif args.command == "keepalive":
        last_change = datetime.fromisoformat(args.last_change.replace("Z", "+00:00"))
        if last_change.tzinfo is None:
            last_change = last_change.replace(tzinfo=UTC)
        notice = keepalive_notice(last_change, datetime.now(UTC))
        if notice:
            print(notice)
    elif args.command == "commit-label":
        print(commit_label(args.commit))
    elif args.command == "count-tools":
        print(tool_count(sys.stdin.read()))
    else:
        try:
            envelope = tool_envelope(sys.stdin.read())
            print(first_line(envelope) if args.command == "first-line" else feed_state(envelope))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):  # never echo the reply
            print(f"Cannot read the {args.command} answer from the reply.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
