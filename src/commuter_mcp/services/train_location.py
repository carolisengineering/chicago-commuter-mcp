"""Train location: where a train is now, from the vehicle positions feed."""

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import Line, TimeReading, ToolResult
from commuter_mcp.domain.service_day import ServiceDay
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from commuter_mcp.services.departures import instant, normalize_train_number, require_runs_today, resolve_line


class TrainLocationService:
    def __init__(self, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock) -> None:
        self._schedule = schedule
        self._feed = feed
        self._clock = clock

    async def train_location(self, train_number: str, line: str | None = None) -> ToolResult:
        """The latest reported position of a train.

        Without `line`, a number the schedule runs on more than one line today, or one reporting
        positions on more than one line, raises Ambiguous. A reported position is returned even
        for a train the schedule does not know; the schedule only explains why none was found.
        """
        number = normalize_train_number(train_number)
        wanted = resolve_line(self._schedule, line) if line is not None else None
        running_on = self._schedule.lines_for_train(number, ServiceDay.around(self._clock.now())[1])
        if wanted is None and len(running_on) > 1:
            raise Ambiguous(
                f"Train {number} runs on more than one line today.", sorted(running_on), [self._schedule.stamp()]
            )
        snapshot = await self._feed.vehicle_positions()
        read = tuple(dict.fromkeys((self._schedule.stamp(), snapshot.stamp)))
        matches = [
            p for p in snapshot.items if p.train_number == number and (wanted is None or p.line_id == wanted.id)
        ]
        if not matches:
            require_runs_today(number, wanted, running_on, read)
            raise NotFound(f"Train {number} is not reporting a position.", sources=read)
        line_ids = sorted({p.line_id for p in matches})
        if len(line_ids) > 1:
            raise Ambiguous(f"Train {number} is reporting positions on more than one line.", line_ids, read)
        position = max(matches, key=lambda p: instant(p.reported_at))
        known = {known_line.id: known_line for known_line in self._schedule.lines()}
        data = {
            "train_number": number,
            "line": known.get(position.line_id, Line(position.line_id, position.line_id)),
            "latitude": position.latitude,
            "longitude": position.longitude,
            "bearing": position.bearing,
            "reported_at": TimeReading(position.reported_at, "live"),
        }
        return ToolResult(data=data, sources=(snapshot.stamp,))
