"""Train location: where a train is now, from the vehicle positions feed."""

from commuter_mcp.domain.errors import Ambiguous, NotFound
from commuter_mcp.domain.model import TimeReading, ToolResult
from commuter_mcp.domain.service_day import ServiceDay
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from commuter_mcp.services.departures import normalize_train_number, resolve_line


class TrainLocationService:
    def __init__(self, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock) -> None:
        self._schedule = schedule
        self._feed = feed
        self._clock = clock

    async def train_location(self, train_number: str, line: str | None = None) -> ToolResult:
        """The latest reported position of a train. A number on more than one line raises Ambiguous."""
        number = normalize_train_number(train_number)
        line_id = resolve_line(self._schedule, line).id if line is not None else None
        snapshot = await self._feed.vehicle_positions()
        matches = [
            p for p in snapshot.items if p.train_number == number and (line_id is None or p.line_id == line_id)
        ]
        if not matches:
            today = ServiceDay.around(self._clock.now())[1]
            if self._schedule.lines_for_train(number, today):
                raise NotFound(f"Train {number} is not reporting a position.")
            raise NotFound(f"No train {number} in the schedule.")
        line_ids = sorted({p.line_id for p in matches})
        if len(line_ids) > 1:
            raise Ambiguous(f"Train {number} is reporting positions on more than one line.", line_ids)
        position = max(matches, key=lambda p: p.reported_at)
        reporting_line = resolve_line(self._schedule, position.line_id)
        data = {
            "train_number": number,
            "line": reporting_line,
            "latitude": position.latitude,
            "longitude": position.longitude,
            "bearing": position.bearing,
            "reported_at": TimeReading(position.reported_at, "live"),
        }
        return ToolResult(data=data, sources=(snapshot.stamp,))
