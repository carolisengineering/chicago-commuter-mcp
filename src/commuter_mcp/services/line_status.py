"""Line status: the alerts posted for a line."""

from datetime import datetime

from commuter_mcp.domain.model import Alert, ToolResult
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from commuter_mcp.services.departures import instant, resolve_line

NO_ALERTS = "No alerts are posted for this line."


def _in_effect(alert: Alert, now: datetime) -> bool:
    """True when the alert has no periods, or any period has started and not yet ended."""
    at = instant(now)
    return not alert.active_periods or any(
        (start is None or instant(start) <= at) and (end is None or at < instant(end))
        for start, end in alert.active_periods
    )


class LineStatusService:
    def __init__(self, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock) -> None:
        self._schedule = schedule
        self._feed = feed
        self._clock = clock

    async def line_status(self, line: str) -> ToolResult:
        """The alerts in effect now for a line. No alerts is reported as a notice, never as normal running."""
        resolved = resolve_line(self._schedule, line)
        snapshot = await self._feed.alerts()
        now = self._clock.now()
        alerts = [
            {"header": a.header, "description": a.description, "url": a.url}
            for a in snapshot.items
            if resolved.id in a.line_ids and _in_effect(a, now)
        ]
        notices = () if alerts else (NO_ALERTS,)
        return ToolResult(data={"line": resolved, "alerts": alerts}, sources=(snapshot.stamp,), notices=notices)
