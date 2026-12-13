"""Turn what a rider typed into a station."""

import re
from difflib import SequenceMatcher

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import Station, ToolResult
from commuter_mcp.ports import ScheduleRepository

MATCH_THRESHOLD = 0.6
CLEAR_LEAD = 0.15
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


class StationLookup:
    def __init__(self, schedule: ScheduleRepository) -> None:
        self._schedule = schedule

    def _ranked(self, query: str) -> list[tuple[float, Station]]:
        """Every station with its score, best first. Empty when the query has no words."""
        words = _words(query)
        if not words:
            return []
        scored = [(_score(words, station), station) for station in self._schedule.stations()]
        return sorted(scored, key=lambda pair: (-pair[0], pair[1].name))

    def resolve(self, query: str) -> Station:
        """The one station the query means. Raises NotFound or Ambiguous, with station names as candidates."""
        ranked = self._ranked(query)
        matches = [(score, station) for score, station in ranked if score >= MATCH_THRESHOLD]
        if not matches:
            raise NotFound(
                f'No station matched "{query.strip()}".',
                candidates=tuple(station.name for _, station in ranked[:3]),
            )
        best_score, best = matches[0]
        if best_score == EXACT or len(matches) == 1 or best_score - matches[1][0] >= CLEAR_LEAD:
            return best
        raise Ambiguous(
            f'More than one station matched "{query.strip()}".',
            candidates=tuple(station.name for _, station in matches[:5]),
        )

    def search(self, query: str, limit: int = 5) -> ToolResult:
        stations = [station for score, station in self._ranked(query) if score >= MATCH_THRESHOLD][:limit]
        notices = () if stations else (f'No station matched "{query}".',)
        return ToolResult(
            data={"query": query, "stations": stations},
            sources=(self._schedule.stamp(),),
            notices=notices,
        )
