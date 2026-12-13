from datetime import datetime
from zoneinfo import ZoneInfo


class SystemClock:
    """The real clock, reporting in the agency's time zone."""

    def __init__(self, tz: ZoneInfo) -> None:
        self._tz = tz

    def now(self) -> datetime:
        return datetime.now(self._tz)
