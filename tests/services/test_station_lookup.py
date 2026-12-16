import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.services.station_lookup import StationLookup
from commuter_mcp.domain.model import Station
from commuter_mcp.domain.service_calendar import ServiceCalendar
from tests.doubles import InMemorySchedule, sample_schedule


def lookup_over(*stations: tuple[str, str], aliases: dict[str, str] | None = None) -> StationLookup:
    made = [Station(station_id, name, ()) for station_id, name in stations]
    return StationLookup(InMemorySchedule(made, (), ServiceCalendar((), ()), ()), aliases or {})


@pytest.fixture
def lookup():
    return StationLookup(sample_schedule())


@pytest.mark.parametrize(
    "query, station_id",
    [
        ("CENTRAL", "CENTRAL"),
        ("central", "CENTRAL"),
        ("Central Terminal", "CENTRAL"),
        ("central terminal station", "CENTRAL"),
        ("harbor", "HARBOR"),
        ("Lakeside.", "LAKESIDE"),
    ],
)
def test_resolve(lookup, query, station_id):
    assert lookup.resolve(query).id == station_id


def test_ambiguous_lists_candidates(lookup):
    with pytest.raises(Ambiguous) as e:
        lookup.resolve("north")
    assert set(e.value.candidates) == {"North Gate", "Northfield"}


@pytest.mark.parametrize("query", ["", "   ", "zzzzqq"])
def test_blank_or_unknown_is_not_found(lookup, query):
    with pytest.raises(NotFound):
        lookup.resolve(query)


@pytest.mark.parametrize("query", ["station", " . ", "Station!"])
def test_query_with_no_words_left_is_not_found_with_no_candidates(lookup, query):
    with pytest.raises(NotFound) as e:
        lookup.resolve(query)
    assert e.value.candidates == ()


def test_not_found_suggests_only_names_that_are_somewhat_close():
    lookup = lookup_over(("ZION", "Zion"), ("KEDZIE", "Kedzie"), ("HAZEL", "Hazel Crest"), ("LAKE", "Lakeside"))
    with pytest.raises(NotFound) as e:
        lookup.resolve("kenzo")
    assert e.value.candidates == ("Kedzie",)
    with pytest.raises(NotFound) as e:
        lookup.resolve("zzz")
    assert e.value.candidates == ()


def test_a_small_typo_still_resolves(lookup):
    assert lookup.resolve("Lakeside").id == "LAKESIDE"
    assert lookup.resolve("Lakside").id == "LAKESIDE"


def test_search_returns_result_with_schedule_source(lookup):
    r = lookup.search("north")
    assert {s.id for s in r.data["stations"]} == {"NORTHGATE", "NORTHFIELD"}
    assert r.data["query"] == "north"
    assert r.sources == (sample_schedule().stamp(),)


def test_search_respects_limit(lookup):
    assert len(lookup.search("north", limit=1).data["stations"]) == 1


def test_search_no_match_is_empty_with_notice(lookup):
    r = lookup.search("zzzzqq")
    assert r.data["stations"] == [] and r.notices == ('No station matched "zzzzqq".',)


def test_search_blank_is_empty_with_notice(lookup):
    r = lookup.search("   ")
    assert r.data["stations"] == [] and len(r.notices) == 1


def test_two_stations_with_the_same_name_are_ambiguous_and_told_apart():
    lookup = lookup_over(("ROSE_R", "Rosemont"), ("ROSE_B", "Rosemont"), ("OTHER", "Elsewhere"))
    with pytest.raises(Ambiguous) as e:
        lookup.resolve("Rosemont")
    assert e.value.candidates == ("Rosemont (ROSE_B)", "Rosemont (ROSE_R)")
    assert lookup.resolve("ROSE_B").id == "ROSE_B"


def test_a_weak_fuzzy_match_is_only_a_suggestion():
    lookup = lookup_over(("WP", "West Pine"), ("PG", "Pine Grove"), ("OTHER", "Elsewhere"))
    with pytest.raises(NotFound) as e:
        lookup.resolve("grove pine")
    assert e.value.candidates == ("West Pine", "Pine Grove")
    assert lookup.search("grove pine").data["stations"] == []


def test_two_close_fuzzy_matches_are_ambiguous():
    lookup = lookup_over(("A", "Glenwood East"), ("B", "Glenwood West"), ("OTHER", "Elsewhere"))
    with pytest.raises(Ambiguous) as e:
        lookup.resolve("glenwod est")
    assert set(e.value.candidates) == {"Glenwood East", "Glenwood West"}


def test_overlong_query_is_not_found_without_being_echoed(lookup):
    query = "north " * 50
    with pytest.raises(NotFound) as e:
        lookup.resolve(query)
    assert len(e.value.message) < 200 and e.value.candidates == ()
    r = lookup.search(query)
    assert r.data["stations"] == [] and len(r.notices[0]) < 200


def test_apostrophes_are_dropped_not_split():
    lookup = lookup_over(("OB", "O'Brien"), ("BR", "Brien"), ("OTHER", "Elsewhere"))
    assert lookup.resolve("obrien").id == "OB"
    assert lookup.resolve("O\u2019Brien").id == "OB"
    assert lookup.resolve("o'brien station").id == "OB"


def test_alias_resolves_to_its_station():
    lookup = lookup_over(("OTC", "Transport Center"), ("GLEN", "Glenview"), ("JOL", "Joliet"),
                         aliases={"Ogilvie": "OTC", "north western": "OTC"})
    assert lookup.resolve("ogilvie").id == "OTC"
    assert lookup.resolve("Ogilvie Station").id == "OTC"
    assert lookup.resolve("North-Western").id == "OTC"
    assert [s.id for s in lookup.search("ogilvie").data["stations"]] == ["OTC"]


def test_alias_matches_by_word_prefix_like_a_name():
    lookup = lookup_over(("OTC", "Transport Center"), ("JOL", "Joliet"), aliases={"ogilvie": "OTC"})
    assert lookup.resolve("ogil").id == "OTC"


def test_alias_for_a_station_that_is_not_in_the_schedule_is_ignored():
    lookup = lookup_over(("JOL", "Joliet"), aliases={"ogilvie": "GONE"})
    with pytest.raises(NotFound):
        lookup.resolve("ogilvie")


def test_a_station_matched_by_name_and_alias_is_listed_once():
    lookup = lookup_over(("NG", "North Gate"), ("NF", "Northfield"), aliases={"north end": "NF"})
    with pytest.raises(Ambiguous) as e:
        lookup.resolve("north")
    assert e.value.candidates == ("North Gate", "Northfield")


def test_spacing_differences_still_match():
    lookup = lookup_over(("LSS", "LaSalle Street"), ("OH", "O'Hare Transfer"), ("LISLE", "Lisle"), ("HARVEY", "Harvey"))
    assert lookup.resolve("la salle").id == "LSS"
    assert lookup.resolve("o hare").id == "OH"
    assert StationLookup(sample_schedule()).resolve("northgate").id == "NORTHGATE"


@pytest.mark.parametrize("query, error", [("zzzzqq", NotFound), ("central", Ambiguous)])
def test_errors_list_the_schedule(query, error):
    ambiguous = lookup_over(("A", "Central"), ("B", "Central"))
    with pytest.raises(error) as e:
        ambiguous.resolve(query)
    assert [s.name for s in e.value.sources] == ["schedule"]
