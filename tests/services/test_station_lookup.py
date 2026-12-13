import pytest

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.services.station_lookup import StationLookup
from tests.doubles import sample_schedule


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
