"""The schedule day a trip belongs to, which is not always the calendar day."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Hours may pass 23 for trips that run after midnight; two digits cover any real service day.
GTFS_TIME = re.compile(r"(\d{1,2}):([0-5]\d):([0-5]\d)")


@dataclass(frozen=True, slots=True)
class ServiceDay:
    date: date
    tz: ZoneInfo

    def at(self, gtfs_time: str) -> datetime:
        """Convert a schedule time such as "25:10:00" to a real datetime.

        Schedule times count from noon minus 12 hours on the service date, so hours
        can pass 23 and the days with a clock change still come out right.
        """
        match = GTFS_TIME.fullmatch(gtfs_time.strip()) if isinstance(gtfs_time, str) else None
        if match is None:
            raise ValueError(f"not a schedule time: {gtfs_time!r}")
        hours, minutes, seconds = (int(part) for part in match.groups())
        noon = datetime.combine(self.date, time(12), tzinfo=self.tz)
        origin = noon.astimezone(UTC) - timedelta(hours=12)
        moment = origin + timedelta(hours=hours, minutes=minutes, seconds=seconds)
        return moment.astimezone(self.tz)

    @classmethod
    def around(cls, now: datetime, tz: ZoneInfo | None = None) -> tuple["ServiceDay", "ServiceDay", "ServiceDay"]:
        """Yesterday, today and tomorrow: the service days that can hold trains running near `now`.

        `now` must be timezone-aware. Without `tz`, the zone is taken from `now`, which
        trusts the caller's clock to report in the agency's time zone, as the Clock port requires.
        """
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if tz is None:
            if not isinstance(now.tzinfo, ZoneInfo):
                raise ValueError("pass tz when now is not in a named time zone")
            tz = now.tzinfo
        today = now.astimezone(tz).date()
        return (
            cls(today - timedelta(days=1), tz),
            cls(today, tz),
            cls(today + timedelta(days=1), tz),
        )
