"""Which services run on a given service date, from the weekly calendar and its exceptions."""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class WeeklyService:
    service_id: str
    weekdays: frozenset[int]  # Monday is 0
    start: date
    end: date


@dataclass(frozen=True, slots=True)
class CalendarException:
    service_id: str
    date: date
    added: bool  # True adds the service on that date, False removes it


@dataclass(frozen=True, slots=True)
class ServiceCalendar:
    weekly: tuple[WeeklyService, ...]
    exceptions: tuple[CalendarException, ...]

    def services_on(self, day: date) -> frozenset[str]:
        running = {
            service.service_id
            for service in self.weekly
            if service.start <= day <= service.end and day.weekday() in service.weekdays
        }
        for exception in self.exceptions:
            if exception.date != day:
                continue
            if exception.added:
                running.add(exception.service_id)
            else:
                running.discard(exception.service_id)
        return frozenset(running)

    def covers(self, day: date) -> bool:
        """True when `day` falls inside the span of dates the calendar describes."""
        starts = [service.start for service in self.weekly]
        ends = [service.end for service in self.weekly]
        added = [exception.date for exception in self.exceptions if exception.added]
        if not starts and not added:
            return False
        return min(starts + added) <= day <= max(ends + added)
