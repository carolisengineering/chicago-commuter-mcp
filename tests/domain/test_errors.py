from datetime import datetime

from commuter_mcp.domain.errors import Ambiguous, DomainError, NotFound, Unavailable
from commuter_mcp.domain.model import SourceStamp
from tests.doubles import NOW

STAMP = SourceStamp("schedule", NOW)
OTHER = SourceStamp("vehicle_positions", datetime(2027, 3, 10, 8, 0, tzinfo=NOW.tzinfo))


def test_sources_default_to_empty():
    assert DomainError("x").sources == ()


def test_sources_list_becomes_a_tuple():
    assert NotFound("x", sources=[STAMP, OTHER]).sources == (STAMP, OTHER)


def test_candidates_work_alongside_sources():
    e = Ambiguous("x", ["a", "b"], [STAMP])
    assert (e.candidates, e.sources) == (("a", "b"), (STAMP,))


def test_every_subclass_takes_sources():
    assert Unavailable("x", sources=[STAMP]).sources == (STAMP,)
