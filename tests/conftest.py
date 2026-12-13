"""Fixtures shared across test directories: the hand-built GTFS zip and a schedule file built from it."""

import zipfile
from pathlib import Path

import pytest

from tests.doubles import PUBLISHED

GTFS_DIR = Path(__file__).parent / "fixtures" / "gtfs"


def write_gtfs_zip(path: Path, replace: dict[str, tuple[str, str]] | None = None) -> Path:
    """Zip the fixture files. `replace` maps a file name to (old text, new text) to alter one file."""
    with zipfile.ZipFile(path, "w") as archive:
        for source in sorted(GTFS_DIR.glob("*.txt")):
            text = source.read_text()
            if replace and source.name in replace:
                old, new = replace[source.name]
                assert old in text
                text = text.replace(old, new)
            archive.writestr(source.name, text)
    return path


@pytest.fixture
def gtfs_zip(tmp_path: Path) -> Path:
    return write_gtfs_zip(tmp_path / "schedule.zip")


@pytest.fixture
def schedule_db(gtfs_zip: Path, tmp_path: Path) -> Path:
    from commuter_mcp.schedule.build import build_schedule

    path = tmp_path / "schedule.db"
    build_schedule(gtfs_zip, PUBLISHED, path)
    return path
