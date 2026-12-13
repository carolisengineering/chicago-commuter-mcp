import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.services.station_lookup import StationLookup
from commuter_mcp.domain.model import Station
from commuter_mcp.domain.service_calendar import ServiceCalendar
from tests.doubles import InMemorySchedule, sample_schedule


def lookup_over(*stations: tuple[str, str]) -> StationLookup:
    made = [Station(station_id, name, ()) for station_id, name in stations]
    return StationLookup(InMemorySchedule(made, (), ServiceCalendar((), ()), ()))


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


def test_not_found_suggests_the_three_closest_names(lookup):
    with pytest.raises(NotFound) as e:
        lookup.resolve("zzzzqq")
    assert len(e.value.candidates) == 3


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


def test_a_weak_match_without_a_clear_lead_is_ambiguous():
    lookup = lookup_over(("WP", "West Pine"), ("PG", "Pine Grove"), ("OTHER", "Elsewhere"))
    with pytest.raises(Ambiguous) as e:
        lookup.resolve("grove pine")
    assert set(e.value.candidates) == {"West Pine", "Pine Grove"}


def test_overlong_query_is_not_found_without_being_echoed(lookup):
    query = "north " * 50
    with pytest.raises(NotFound) as e:
        lookup.resolve(query)
    assert len(e.value.message) < 200 and e.value.candidates == ()
    r = lookup.search(query)
    assert r.data["stations"] == [] and len(r.notices[0]) < 200
