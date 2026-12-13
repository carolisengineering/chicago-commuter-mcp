"""Fixtures shared across test directories: the hand-built GTFS zip and a schedule file built from it."""

import zipfile
from pathlib import Path

import pytest

from tests.doubles import PUBLISHED

GTFS_DIR = Path(__file__).parent / "fixtures" / "gtfs"


@pytest.fixture
def gtfs_zip(tmp_path: Path) -> Path:
    path = tmp_path / "schedule.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for source in sorted(GTFS_DIR.glob("*.txt")):
            archive.write(source, source.name)
    return path


@pytest.fixture
def schedule_db(gtfs_zip: Path, tmp_path: Path) -> Path:
    from commuter_mcp.schedule.build import build_schedule

    path = tmp_path / "schedule.db"
    build_schedule(gtfs_zip, PUBLISHED, path)
    return path
