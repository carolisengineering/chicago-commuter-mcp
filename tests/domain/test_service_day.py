from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from commuter_mcp.domain.service_day import ServiceDay

TZ = ZoneInfo("America/Chicago")


def local(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


def test_ordinary_time():
    assert ServiceDay(date(2027, 3, 10), TZ).at("17:40:00") == local(2027, 3, 10, 17, 40)


def test_result_is_in_the_agency_zone():
    assert ServiceDay(date(2027, 3, 10), TZ).at("17:40:00").tzinfo == TZ


def test_time_past_midnight_belongs_to_next_calendar_day():
    assert ServiceDay(date(2027, 3, 10), TZ).at("25:10:00") == local(2027, 3, 11, 1, 10)


def test_spring_forward_day():  # clocks change on 2027-03-14
    assert ServiceDay(date(2027, 3, 14), TZ).at("08:00:00") == local(2027, 3, 14, 8)


def test_fall_back_day():  # clocks change on 2027-11-07
    assert ServiceDay(date(2027, 11, 7), TZ).at("08:00:00") == local(2027, 11, 7, 8)


def test_around_returns_yesterday_today_tomorrow():
    days = ServiceDay.around(local(2027, 3, 10, 0, 30))
    assert [d.date for d in days] == [date(2027, 3, 9), date(2027, 3, 10), date(2027, 3, 11)]
    assert all(d.tz == TZ for d in days)


def test_around_uses_the_agency_zone_not_the_callers():
    utc_evening = datetime(2027, 3, 11, 2, 0, tzinfo=ZoneInfo("UTC"))  # still March 10 in Chicago
    assert ServiceDay.around(utc_evening, TZ)[1].date == date(2027, 3, 10)


@pytest.mark.parametrize("bad", ["", "5:40", "17:60:00", "ab:cd:ef", "17:40:61", "-1:00:00"])
def test_rejects_malformed_time(bad):
    with pytest.raises(ValueError):
        ServiceDay(date(2027, 3, 10), TZ).at(bad)


def test_around_rejects_a_naive_now():
    with pytest.raises(ValueError):
        ServiceDay.around(datetime(2027, 3, 11, 2, 0))


def test_around_rejects_a_naive_now_even_with_a_zone():
    with pytest.raises(ValueError):
        ServiceDay.around(datetime(2027, 3, 11, 2, 0), TZ)
