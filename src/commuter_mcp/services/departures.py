"""Departures at a station: the schedule, with live times laid over it."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from commuter_mcp.domain.errors import Ambiguous, NotFound, Unavailable
from commuter_mcp.domain.model import (
    Departure,
    Direction,
    Line,
    SourceStamp,
    Station,
    TimeReading,
    ToolResult,
    TripUpdate,
)
from commuter_mcp.domain.service_day import ServiceDay
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from commuter_mcp.services.station_lookup import StationLookup

LIVE_UNAVAILABLE = "Live data is unavailable; times are scheduled."
SCHEDULE_MAY_HAVE_CHANGED = "The schedule may have changed; some trains may be missing."
NO_DEPARTURES = "No departures found."
SKEW_MIN_TRIPS = 5  # fewer trips say too little about whether the schedule matches the feed
RECENT_RUN_WINDOW = timedelta(minutes=30)  # a train that left this recently is still the one being asked about
# An `after` time this far behind now means tomorrow: an evening rider asking for "06:00" wants
# tomorrow morning, while a time that has only just passed still means today.
AFTER_ROLLOVER = timedelta(hours=1)
_HH_MM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_NOT_LETTER_OR_DIGIT = re.compile(r"[^a-z0-9]+")
# Words riders add around a line's name ("the Harbor line"); ignored unless they are all the input has.
_FILLER_WORDS = frozenset({"the", "line", "lines", "train", "trains"})


def instant(moment: datetime) -> datetime:
    """The moment in UTC, for comparing and sorting.

    Aware datetimes that share a time zone compare by wall time and ignore `fold`, so in the
    hour repeated when the clocks go back, a later time can compare as earlier.
    """
    return moment.astimezone(UTC)


def require_runs_today(
    number: str, line: Line | None, running_on: Sequence[str], sources: Sequence[SourceStamp]
) -> None:
    """Raise NotFound when the train runs on no line today, or not on `line` when one is given.

    `running_on` is the IDs of the lines the train runs on today; `sources` are the stamps of
    everything read so far, which the error carries.
    """
    if not running_on:
        raise NotFound(f"No train {number} runs today.", sources=sources)
    if line is not None and line.id not in running_on:
        raise NotFound(f"Train {number} does not run on the {line.name} today.", sorted(running_on), sources)


def normalize_train_number(text: str) -> str:
    """Strip whitespace and one leading '#'; a blank result raises NotFound."""
    number = text.strip().removeprefix("#").strip()
    if not number:
        raise NotFound("No train number given.")
    return number


def _line_words(text: str) -> tuple[str, ...]:
    """Lowercase words, split at every run of characters other than letters and digits."""
    return tuple(_NOT_LETTER_OR_DIGIT.sub(" ", text.casefold()).split())


type _Words = tuple[str, ...]


@dataclass(frozen=True)
class _LineWords:
    """A line with the words of its ID and name, as the matching compares them."""

    line: Line
    id_words: _Words
    name_words: _Words

    @classmethod
    def of(cls, line: Line, ignored: frozenset[str]) -> "_LineWords":
        name_words = _line_words(line.name)
        return cls(line, _line_words(line.id), tuple(w for w in name_words if w not in ignored) or name_words)


def _is_exactly(query: _Words, line: _LineWords) -> bool:
    """The line's ID or name, compared word for word or with the spaces taken out ("mdn" for "MD-N")."""
    return any(
        wanted == words or "".join(wanted) == "".join(words)
        for wanted in {query, _meaningful(query)}
        for words in (line.id_words, line.name_words)
    )


def _contains(query: _Words, line: _LineWords) -> bool:
    """The words of the line's ID or name appear in the query in order, with other words allowed."""
    return any(_appear_in_order(words, query) for words in (line.id_words, line.name_words))


def _has_whole_words_of(query: _Words, line: _LineWords) -> bool:
    """Each query word is one of the line's ID words, or one of its name's words in order ("PR North")."""
    return _words_fit(query, line, lambda wanted, word: wanted == word)


def _starts_words_of(query: _Words, line: _LineWords) -> bool:
    """Each query word is one of the line's ID words, or starts one of its name's words in order ("milw north").

    A single letter only starts a word when it is the whole word, so "e" alone picks nothing.
    """
    return _words_fit(query, line, lambda wanted, word: word == wanted or (len(wanted) > 1 and word.startswith(wanted)))


def _words_fit(query: _Words, line: _LineWords, fits: Callable[[str, str], bool]) -> bool:
    remaining = iter(line.name_words)
    return all(
        wanted in line.id_words or any(fits(wanted, word) for word in remaining) for wanted in _meaningful(query)
    )


def _meaningful(query: _Words) -> _Words:
    """The query without filler words, unless filler is all it has."""
    return tuple(word for word in query if word not in _FILLER_WORDS) or query


def _appear_in_order(wanted: _Words, words: _Words) -> bool:
    remaining = iter(words)
    return bool(wanted) and all(word in remaining for word in wanted)


def _join_split_words(query: _Words, lines: Sequence[_LineWords]) -> _Words:
    """Join two neighboring words where together they make a word of some line's name ("north west")."""
    name_words = {word for line in lines for word in line.name_words}
    joined: list[str] = []
    for word in query:
        if joined and joined[-1] + word in name_words:
            joined[-1] += word
        else:
            joined.append(word)
    return tuple(joined)


# Looser tiers are tried only when stricter ones match nothing, so an exact name never ties with a longer one.
# A tier that doesn't settle picks a line only when it finds exactly one; otherwise the next tier decides,
# so "PR North" means Prairie North while "north" alone still lists every line it could mean.
_LINE_MATCH_TIERS: tuple[tuple[Callable[[_Words, _LineWords], bool], bool], ...] = (
    (_is_exactly, True),
    (_contains, True),
    (_has_whole_words_of, False),
    (_starts_words_of, True),
)


def resolve_line(schedule: ScheduleRepository, text: str) -> Line:
    """The one line the text means, by ID, by name, or by the start of each word of the name.

    Words of the agency's name are ignored, in the text and in line names, so the agency's name
    alone never picks one of its lines. Raises Ambiguous listing the line IDs when a phrase fits
    more than one line, and NotFound listing every line ID when nothing fits or the text is blank.
    """
    lines = schedule.lines()
    ignored = frozenset(word for name in schedule.agency_names() for word in _line_words(name))
    named = [_LineWords.of(line, ignored) for line in lines]
    query = _join_split_words(tuple(w for w in _line_words(text) if w not in ignored), named)
    for fits, settles in _LINE_MATCH_TIERS if query else ():
        found = [candidate.line for candidate in named if fits(query, candidate)]
        if len(found) == 1:
            return found[0]
        if found and settles:
            raise Ambiguous(
                f'More than one line matched "{text.strip()}".',
                sorted(line.id for line in found),
                [schedule.stamp()],
            )
    raise NotFound(f'No line matched "{text.strip()}".', [line.id for line in lines], [schedule.stamp()])


class DeparturesService:
    def __init__(
        self, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock, stations: StationLookup
    ) -> None:
        self._schedule = schedule
        self._feed = feed
        self._clock = clock
        self._stations = stations

    async def next_trains(
        self,
        station: str,
        to_station: str | None = None,
        direction: Direction | None = None,
        after: str | None = None,
        limit: int = 5,
        line: str | None = None,
    ) -> ToolResult:
        """The next trains leaving a station. `after` is a 24-hour HH:MM; anything else raises ValueError.

        `after` means today, unless that moment is more than AFTER_ROLLOVER ago; then it means tomorrow.
        With `line`, only that line's trains; a line that doesn't serve the station raises NotFound.
        """
        now = self._clock.now()
        start = now if after is None else self._start_at(after, now)
        origin = self._open_station(station, now)
        destination = self._stations.resolve(to_station) if to_station is not None else None
        line_id = self._line_at(origin, line).id if line is not None else None
        merged, sources, notices = await self._merged(origin, destination)
        upcoming = sorted(
            (
                d
                for d in merged
                if not d.terminates
                and (line_id is None or d.line_id == line_id)
                and (direction is None or d.direction == direction)
                and instant(d.effective_time) >= instant(start)
            ),
            key=lambda d: instant(d.effective_time),
        )[: max(limit, 0)]
        if not upcoming:
            notices = (*notices, NO_DEPARTURES)
        return ToolResult(data={"station": origin, "departures": upcoming}, sources=sources, notices=notices)

    def _line_at(self, station: Station, text: str) -> Line:
        """The line the text names, which must serve the station."""
        line = resolve_line(self._schedule, text)
        if line.id not in station.line_ids:
            raise NotFound(f"{station.name} is not on the {line.name}.", station.line_ids, [self._schedule.stamp()])
        return line

    async def train_status(self, train_number: str, station: str, line: str | None = None) -> ToolResult:
        """One train at a station: its scheduled and live times. Picks the run nearest to now."""
        now = self._clock.now()
        stop = self._open_station(station, now)
        number = normalize_train_number(train_number)
        wanted = resolve_line(self._schedule, line) if line is not None else None
        merged, sources, notices = await self._merged(stop, None)
        matches = [
            d for d in merged if d.train_number == number and (wanted is None or d.line_id == wanted.id)
        ]
        if not matches:
            require_runs_today(
                number, wanted, self._schedule.lines_for_train(number, ServiceDay.around(now)[1]), sources
            )
            raise NotFound(f"Train {number} does not stop at {stop.name}.", sources=sources)
        line_ids = sorted({d.line_id for d in matches})
        if len(line_ids) > 1:
            raise Ambiguous(f"Train {number} runs on more than one line at {stop.name}.", line_ids, sources)
        matches.sort(key=lambda d: instant(d.effective_time))
        cutoff = instant(now) - RECENT_RUN_WINDOW
        train = next((d for d in matches if instant(d.effective_time) >= cutoff), matches[-1])
        return ToolResult(data={"station": stop, "train": train}, sources=sources, notices=notices)

    def _open_station(self, station: str, now: datetime) -> Station:
        """Resolve a station name, after checking the schedule has not expired."""
        if not self._schedule.calendar().covers(ServiceDay.around(now)[1].date):
            raise Unavailable("The schedule has expired.", sources=[self._schedule.stamp()])
        return self._stations.resolve(station)

    @staticmethod
    def _start_at(after: str, now: datetime) -> datetime:
        """`after` today in the agency zone, or tomorrow when today's is more than AFTER_ROLLOVER ago."""
        match = _HH_MM.fullmatch(after)
        if match is None:
            raise ValueError(f"after must be a 24-hour HH:MM time, not {after!r}")
        at = time(int(match[1]), int(match[2]))
        _, today, tomorrow = ServiceDay.around(now)
        start = datetime.combine(today.date, at, tzinfo=today.tz)
        if instant(now) - instant(start) > AFTER_ROLLOVER:
            start = datetime.combine(tomorrow.date, at, tzinfo=tomorrow.tz)
        return start

    async def _merged(
        self, station: Station, to_station: Station | None
    ) -> tuple[list[Departure], tuple[SourceStamp, ...], tuple[str, ...]]:
        """Scheduled departures for yesterday, today and tomorrow, with live times applied.

        Includes terminating trains and every direction; callers filter. Returns the
        departures, the sources used, and any notices about the data.
        """
        days = ServiceDay.around(self._clock.now())
        to_id = to_station.id if to_station is not None else None
        scheduled = [d for day in days for d in self._schedule.departures(station.id, day, to_id)]
        sources = [self._schedule.stamp()]
        notices: list[str] = []
        try:
            snapshot = await self._feed.trip_updates()
        except Unavailable:
            return scheduled, tuple(sources), (LIVE_UNAVAILABLE,)
        sources.append(snapshot.stamp)
        by_trip = {(u.line_id, u.train_number, u.service_date): u for u in snapshot.items}
        merged = [self._with_live(d, by_trip.get((d.line_id, d.train_number, d.service_date))) for d in scheduled]
        if self._looks_skewed(snapshot.items, days[0].tz):
            notices.append(SCHEDULE_MAY_HAVE_CHANGED)
        return merged, tuple(sources), tuple(notices)

    @staticmethod
    def _with_live(departure: Departure, update: TripUpdate | None) -> Departure:
        if update is None:
            return departure
        if update.canceled:
            return replace(departure, status="canceled")
        stop = next((s for s in update.stops if s.stop_id == departure.station_id), None)
        if stop is None or stop.no_data:
            return departure
        if stop.skipped:
            return replace(departure, status="skipped")
        moment = stop.departure or stop.arrival
        if moment is None:
            return departure
        return replace(departure, live=TimeReading(moment, "live"), status="running")

    def _looks_skewed(self, updates: tuple[TripUpdate, ...], tz: ZoneInfo) -> bool:
        """True when the feed has many trips and fewer than half are trains the schedule runs on that line."""
        if len(updates) < SKEW_MIN_TRIPS:
            return False
        lines: dict[tuple[str, date], Sequence[str]] = {}
        found = 0
        for u in updates:
            key = (u.train_number, u.service_date)
            if key not in lines:
                lines[key] = self._schedule.lines_for_train(u.train_number, ServiceDay(u.service_date, tz))
            if u.line_id in lines[key]:
                found += 1
        return found * 2 < len(updates)
