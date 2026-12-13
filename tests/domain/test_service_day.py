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


@pytest.mark.parametrize("bad", ["", "5:40", "17:60:00", "ab:cd:ef", "17:40:61", "-1:00:00", "100:00:00", None, 174000])
def test_rejects_malformed_time(bad):
    with pytest.raises(ValueError):
        ServiceDay(date(2027, 3, 10), TZ).at(bad)


def test_around_rejects_a_naive_now():
    with pytest.raises(ValueError):
        ServiceDay.around(datetime(2027, 3, 11, 2, 0))


def test_around_rejects_a_naive_now_even_with_a_zone():
    with pytest.raises(ValueError):
        ServiceDay.around(datetime(2027, 3, 11, 2, 0), TZ)


UTC = ZoneInfo("UTC")


@pytest.mark.parametrize(
    "gtfs_time, utc",
    [  # 2027-03-14: 02:00 jumps to 03:00, so the service day starts at 23:00 the evening before
        ("00:00:00", datetime(2027, 3, 14, 5, 0, tzinfo=UTC)),
        ("01:30:00", datetime(2027, 3, 14, 6, 30, tzinfo=UTC)),
        ("03:00:00", datetime(2027, 3, 14, 8, 0, tzinfo=UTC)),
        ("12:00:00", datetime(2027, 3, 14, 17, 0, tzinfo=UTC)),
        ("25:10:00", datetime(2027, 3, 15, 6, 10, tzinfo=UTC)),
    ],
)
def test_spring_forward_day_through_the_change(gtfs_time, utc):
    assert ServiceDay(date(2027, 3, 14), TZ).at(gtfs_time).astimezone(UTC) == utc


@pytest.mark.parametrize(
    "gtfs_time, utc",
    [  # 2027-11-07: 02:00 falls back to 01:00, so the service day starts at 01:00 daylight time
        ("00:00:00", datetime(2027, 11, 7, 6, 0, tzinfo=UTC)),
        ("01:30:00", datetime(2027, 11, 7, 7, 30, tzinfo=UTC)),
        ("03:00:00", datetime(2027, 11, 7, 9, 0, tzinfo=UTC)),
        ("12:00:00", datetime(2027, 11, 7, 18, 0, tzinfo=UTC)),
        ("25:10:00", datetime(2027, 11, 8, 7, 10, tzinfo=UTC)),
    ],
)
def test_fall_back_day_through_the_change(gtfs_time, utc):
    # Converted before comparing: Python never calls a time in the repeated hour equal to one in another zone.
    assert ServiceDay(date(2027, 11, 7), TZ).at(gtfs_time).astimezone(UTC) == utc
