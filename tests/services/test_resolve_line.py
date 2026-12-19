import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import Line, SourceStamp
from commuter_mcp.services.departures import resolve_line
from tests.doubles import NOW

# Made-up lines, chosen so that names share words and one name starts another.
LINES = (
    Line("LK-N", "Lakeshore North"),
    Line("LK-W", "Lakeshore West"),
    Line("PR-N", "Prairie North"),
    Line("PR-NW", "Prairie Northwest"),
    Line("HX", "Harbor Express"),
    Line("CE", "Coastal Electric"),  # its name starts with the agency's name
)
AGENCY = "Coastal Rail"


class Lines:
    """Just the part of the schedule that resolve_line reads."""

    def lines(self):
        return LINES

    def stamp(self):
        return SourceStamp("schedule", NOW)

    def agency_names(self):
        return (AGENCY,)


@pytest.mark.parametrize(
    "text, line_id",
    [
        # exact: the ID or name, ignoring case, punctuation and spacing
        ("LK-N", "LK-N"),
        ("lk n", "LK-N"),
        ("lkn", "LK-N"),
        ("Lakeshore North", "LK-N"),
        (" prairie north ", "PR-N"),  # exact wins over the start of "Prairie Northwest"
        # the name or ID inside a longer phrase
        ("Lakeshore District North", "LK-N"),
        ("HX line", "HX"),
        ("Harbor Express Line", "HX"),
        # the start of each word of the name
        ("lakeshore n", "LK-N"),
        ("harb", "HX"),
        ("prairie northw", "PR-NW"),
    ],
)
def test_matches(text, line_id):
    assert resolve_line(Lines(), text).id == line_id


@pytest.mark.parametrize("text, ids", [("lakeshore", ("LK-N", "LK-W")), ("north", ("LK-N", "PR-N", "PR-NW"))])
def test_a_phrase_that_fits_several_lines_is_ambiguous(text, ids):
    with pytest.raises(Ambiguous) as e:
        resolve_line(Lines(), text)
    assert e.value.candidates == ids
    assert [s.name for s in e.value.sources] == ["schedule"]


@pytest.mark.parametrize("text", ["green", "", "  ", "--", "lakeshore express", "line", "the line"])
def test_no_match_lists_every_line(text):
    with pytest.raises(NotFound) as e:
        resolve_line(Lines(), text)
    assert set(e.value.candidates) == {line.id for line in LINES}
    assert [s.name for s in e.value.sources] == ["schedule"]


@pytest.mark.parametrize(
    "text, line_id",
    [
        # an ID word with a name word, the way riders often say lines
        ("PR North", "PR-N"),
        ("LK West", "LK-W"),
        # filler words around an otherwise matching phrase
        ("harb line", "HX"),
        ("lkn line", "LK-N"),
        ("the Harbor line", "HX"),
        ("prairie northwest line", "PR-NW"),
        # a compound word split in two
        ("Prairie North West line", "PR-NW"),
        ("Prairie North West train to Central", "PR-NW"),
    ],
)
def test_matches_spoken_forms(text, line_id):
    assert resolve_line(Lines(), text).id == line_id


@pytest.mark.parametrize("text, ids", [("PR", ("PR-N", "PR-NW")), ("LK", ("LK-N", "LK-W"))])
def test_a_shared_id_word_alone_is_ambiguous(text, ids):
    with pytest.raises(Ambiguous) as e:
        resolve_line(Lines(), text)
    assert e.value.candidates == ids


def test_a_single_letter_does_not_pick_a_line_by_the_start_of_its_name():
    with pytest.raises(NotFound):
        resolve_line(Lines(), "h")


@pytest.mark.parametrize(
    "text, line_id",
    [
        ("Coastal Electric", "CE"),
        ("Coastal Electric District", "CE"),
        ("electric", "CE"),
        ("Coastal Harbor Express", "HX"),
        ("coastal rail harb", "HX"),
    ],
)
def test_the_agency_name_is_ignored_around_a_line(text, line_id):
    assert resolve_line(Lines(), text).id == line_id


@pytest.mark.parametrize("text", ["Coastal", "coastal rail", "Coastal line", "the Coastal trains"])
def test_the_agency_name_alone_picks_no_line(text):
    with pytest.raises(NotFound) as e:
        resolve_line(Lines(), text)
    assert set(e.value.candidates) == {line.id for line in LINES}
