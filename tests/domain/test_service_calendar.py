from datetime import date

from commuter_mcp.domain.service_calendar import CalendarException, ServiceCalendar, WeeklyService

START, END = date(2027, 1, 4), date(2027, 12, 31)
CAL = ServiceCalendar(
    weekly=(
        WeeklyService("WK", frozenset({0, 1, 2, 3, 4}), START, END),
        WeeklyService("WE", frozenset({5, 6}), START, END),
    ),
    exceptions=(
        CalendarException("WK", date(2027, 7, 5), added=False),
        CalendarException("WE", date(2027, 7, 5), added=True),
    ),
)


def test_weekday_and_weekend():
    assert CAL.services_on(date(2027, 3, 10)) == {"WK"}  # Wednesday
    assert CAL.services_on(date(2027, 3, 13)) == {"WE"}  # Saturday


def test_exception_removes_and_adds():
    assert CAL.services_on(date(2027, 7, 5)) == {"WE"}  # a Monday


def test_first_and_last_day_are_included():
    assert CAL.services_on(START) == {"WK"} and CAL.services_on(END) == {"WK"}


def test_outside_range_has_no_service_and_is_not_covered():
    assert CAL.services_on(date(2028, 1, 3)) == frozenset()
    assert not CAL.covers(date(2028, 1, 3)) and not CAL.covers(date(2027, 1, 3))
    assert CAL.covers(date(2027, 1, 4)) and CAL.covers(date(2027, 12, 31))


def test_added_exception_applies_outside_the_weekly_range():
    cal = ServiceCalendar((), (CalendarException("SPECIAL", date(2027, 5, 1), added=True),))
    assert cal.services_on(date(2027, 5, 1)) == {"SPECIAL"}


def test_empty_calendar_covers_nothing():
    assert not ServiceCalendar((), ()).covers(date(2027, 3, 10))


def test_added_exception_widens_what_the_calendar_covers():
    before, after = date(2026, 12, 31), date(2028, 1, 1)
    cal = ServiceCalendar(
        CAL.weekly,
        (CalendarException("WE", before, added=True), CalendarException("WE", after, added=True)),
    )
    assert cal.covers(before) and cal.covers(after)
    assert not cal.covers(date(2026, 12, 30)) and not cal.covers(date(2028, 1, 2))


def test_removed_exception_does_not_widen_what_the_calendar_covers():
    cal = ServiceCalendar(CAL.weekly, (CalendarException("WK", date(2028, 1, 3), added=False),))
    assert not cal.covers(date(2028, 1, 3))


def test_calendar_of_only_added_dates_covers_their_span():
    cal = ServiceCalendar((), (CalendarException("SPECIAL", date(2027, 5, 1), added=True),))
    assert cal.covers(date(2027, 5, 1)) and not cal.covers(date(2027, 5, 2))
