from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def test_agency_name_is_not_in_source():
    name = "met" + "ra"
    files = list(SRC.rglob("*.py"))
    assert files, f"no source files found under {SRC}"
    hits = [p for p in files if name in p.read_text().lower()]
    assert hits == []
