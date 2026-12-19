"""Write the settings file that `gcloud run deploy --env-vars-file` reads.

The file holds server settings only. The feed key travels as a Secret Manager
secret, and the schedule download URLs stay on the Mac. The output is JSON,
which is valid YAML, so quotes, dollar signs and newlines in the disclaimer
reach Cloud Run unchanged.

Usage: python scripts/cloud_run_env.py --env-file .env --allowed-hosts HOST --out PATH
Prints nothing on success. Errors name a missing key, never a value.
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence

from dotenv import dotenv_values

REQUIRED = ("FEED_TRIP_UPDATES_URL", "FEED_VEHICLE_POSITIONS_URL", "FEED_ALERTS_URL", "DISCLAIMER")
OPTIONAL_PRESENT = ("AGENCY_TIMEZONE",)  # Settings has a default, so it is passed only when present
OPTIONAL_NOT_BLANK = (
    "REALTIME_TTL_SECONDS",
    "UPSTREAM_TIMEOUT_SECONDS",
    "REALTIME_MAX_STALE_SECONDS",
    "STATION_ALIASES",
    "ALLOWED_ORIGINS",
)
SCHEDULE_PATH = "/app/data/schedule.db"


def cloud_run_env(dotenv: Mapping[str, str | None], allowed_hosts: str) -> dict[str, str]:
    missing = [key for key in REQUIRED if not (dotenv.get(key) or "").strip()]
    if missing:
        raise ValueError(f"missing or blank: {', '.join(missing)}")
    env = {key: dotenv[key] for key in REQUIRED}
    for key in OPTIONAL_PRESENT:
        if dotenv.get(key) is not None:
            env[key] = dotenv[key]
    for key in OPTIONAL_NOT_BLANK:
        value = dotenv.get(key)
        if value is not None and value.strip():
            env[key] = value
    env["ALLOWED_HOSTS"] = allowed_hosts
    env["SCHEDULE_PATH"] = SCHEDULE_PATH
    return env


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--allowed-hosts", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    # interpolate=False so a "$" in the disclaimer is not treated as a variable.
    try:
        env = cloud_run_env(dotenv_values(args.env_file, interpolate=False), args.allowed_hosts)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    # Mode 600 from creation, and never over an existing file.
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(env, out, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
