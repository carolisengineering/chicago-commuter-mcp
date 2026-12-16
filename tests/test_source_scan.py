from pathlib import Path


def test_agency_name_is_not_in_source():
    name = "met" + "ra"
    hits = [p for p in Path("src").rglob("*.py") if name in p.read_text().lower()]
    assert hits == []
