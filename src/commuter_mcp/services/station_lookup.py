"""Turn what a rider typed into a station."""

import re
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import Station, ToolResult
from commuter_mcp.ports import ScheduleRepository

# Fuzzy scores under 0.75 pair short, unrelated names often enough to mislead (seen with real station names).
MATCH_THRESHOLD = 0.75
SUGGESTION_THRESHOLD = 0.5  # below a match, but close enough to offer after a miss
CLEAR_LEAD = 0.15
MAX_QUERY_LENGTH = 100  # longer than any station name; keeps fuzzy matching cheap
EXACT, WORD_PREFIX = 1.0, 0.9
_NOT_A_WORD_CHARACTER = re.compile(r"[^a-z0-9]+")
_APOSTROPHES = str.maketrans("", "", "'\u2019")
_IGNORED_WORDS = frozenset({"station"})


def _words(text: str) -> tuple[str, ...]:
    # Apostrophes are dropped, not turned into spaces, so "O'Brien" reads as "obrien".
    words = _NOT_A_WORD_CHARACTER.sub(" ", text.lower().translate(_APOSTROPHES)).split()
    return tuple(word for word in words if word not in _IGNORED_WORDS)


def _starts_words_in_order(query: tuple[str, ...], name: tuple[str, ...]) -> bool:
    remaining = iter(name)
    return all(any(word.startswith(wanted) for word in remaining) for wanted in query)


def _score(query: tuple[str, ...], code: tuple[str, ...], names: Sequence[tuple[str, ...]]) -> float:
    """How well the query fits a station, given its code and every name it goes by."""
    if query == code or query in names:
        return EXACT
    if any(_starts_words_in_order(query, name) for name in names):
        return WORD_PREFIX
    # The same letters with different spacing, such as "la salle" for "LaSalle".
    if any("".join(name).startswith("".join(query)) for name in names):
        return WORD_PREFIX
    return max(SequenceMatcher(None, " ".join(query), " ".join(name)).ratio() for name in names)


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
    def __init__(self, schedule: ScheduleRepository, aliases: Mapping[str, str] | None = None) -> None:
        """`aliases` maps another name riders use to a station ID. One for an unknown station is ignored."""
        self._schedule = schedule
        self._aliases: dict[str, list[tuple[str, ...]]] = {}
        for alias, station_id in (aliases or {}).items():
            if words := _words(alias):
                self._aliases.setdefault(station_id, []).append(words)

    def _ranked(self, query: str) -> list[tuple[float, Station]]:
        """Every station with its score, best first. Empty when the query has no words or is too long."""
        words = _words(query) if len(query) <= MAX_QUERY_LENGTH else ()
        if not words:
            return []
        scored = [
            (_score(words, _words(station.id), [_words(station.name), *self._aliases.get(station.id, ())]), station)
            for station in self._schedule.stations()
        ]
        return sorted(scored, key=lambda pair: (-pair[0], pair[1].name, pair[1].id))

    def resolve(self, query: str) -> Station:
        """The one station the query means. Raises NotFound or Ambiguous, with station names as candidates."""
        asked = _shown(query)
        ranked = self._ranked(query)
        if not ranked or ranked[0][0] < MATCH_THRESHOLD:
            near = [(score, station) for score, station in ranked[:3] if score >= SUGGESTION_THRESHOLD]
            raise NotFound(f'No station matched "{asked}".', candidates=_labels(near), sources=(self._schedule.stamp(),))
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
        raise Ambiguous(f'More than one station matched "{asked}".', candidates=_labels(close[:5]), sources=(self._schedule.stamp(),))

    def search(self, query: str, limit: int = 5) -> ToolResult:
        stations = [station for score, station in self._ranked(query) if score >= MATCH_THRESHOLD][: max(limit, 0)]
        notices = () if stations else (f'No station matched "{_shown(query)}".',)
        return ToolResult(
            data={"query": query, "stations": stations},
            sources=(self._schedule.stamp(),),
            notices=notices,
        )
