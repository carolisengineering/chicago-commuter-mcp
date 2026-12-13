"""Turn what a rider typed into a station."""

import re
from difflib import SequenceMatcher

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import Station, ToolResult
from commuter_mcp.ports import ScheduleRepository

MATCH_THRESHOLD = 0.6
CLEAR_LEAD = 0.15
MAX_QUERY_LENGTH = 100  # longer than any station name; keeps fuzzy matching cheap
EXACT, WORD_PREFIX = 1.0, 0.9
_NOT_A_WORD_CHARACTER = re.compile(r"[^a-z0-9]+")
_IGNORED_WORDS = frozenset({"station"})


def _words(text: str) -> tuple[str, ...]:
    words = _NOT_A_WORD_CHARACTER.sub(" ", text.lower()).split()
    return tuple(word for word in words if word not in _IGNORED_WORDS)


def _starts_words_in_order(query: tuple[str, ...], name: tuple[str, ...]) -> bool:
    remaining = iter(name)
    return all(any(word.startswith(wanted) for word in remaining) for wanted in query)


def _score(query: tuple[str, ...], station: Station) -> float:
    name = _words(station.name)
    if query in (name, _words(station.id)):
        return EXACT
    if _starts_words_in_order(query, name):
        return WORD_PREFIX
    return SequenceMatcher(None, " ".join(query), " ".join(name)).ratio()


def _shown(query: str) -> str:
    """The query as it is quoted back in a message: trimmed, and cut short when overlong."""
    query = query.strip()
    return query if len(query) <= MAX_QUERY_LENGTH else query[:MAX_QUERY_LENGTH] + "..."


def _labels(scored: list[tuple[float, Station]]) -> tuple[str, ...]:
    """Station names for a candidate list, with the code added where two share a name."""
    names = [station.name for _, station in scored]
    return tuple(
        f"{station.name} ({station.id})" if names.count(station.name) > 1 else station.name
        for _, station in scored
    )


class StationLookup:
    def __init__(self, schedule: ScheduleRepository) -> None:
        self._schedule = schedule

    def _ranked(self, query: str) -> list[tuple[float, Station]]:
        """Every station with its score, best first. Empty when the query has no words or is too long."""
        words = _words(query) if len(query) <= MAX_QUERY_LENGTH else ()
        if not words:
            return []
        scored = [(_score(words, station), station) for station in self._schedule.stations()]
        return sorted(scored, key=lambda pair: (-pair[0], pair[1].name, pair[1].id))

    def resolve(self, query: str) -> Station:
        """The one station the query means. Raises NotFound or Ambiguous, with station names as candidates."""
        asked = _shown(query)
        ranked = self._ranked(query)
        if not ranked or ranked[0][0] < MATCH_THRESHOLD:
            raise NotFound(f'No station matched "{asked}".', candidates=_labels(ranked[:3]))
        best_score, best = ranked[0]
        runner_up = ranked[1][0] if len(ranked) > 1 else 0.0
        # An exact match wins unless two stations share it; anything weaker needs a clear lead.
        if runner_up < EXACT and (best_score == EXACT or best_score - runner_up >= CLEAR_LEAD):
            return best
        close = [
            (score, station)
            for score, station in ranked
            if score >= MATCH_THRESHOLD or best_score - score < CLEAR_LEAD
        ]
        raise Ambiguous(f'More than one station matched "{asked}".', candidates=_labels(close[:5]))

    def search(self, query: str, limit: int = 5) -> ToolResult:
        stations = [station for score, station in self._ranked(query) if score >= MATCH_THRESHOLD][: max(limit, 0)]
        notices = () if stations else (f'No station matched "{_shown(query)}".',)
        return ToolResult(
            data={"query": query, "stations": stations},
            sources=(self._schedule.stamp(),),
            notices=notices,
        )
