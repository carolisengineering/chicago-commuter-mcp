import gzip
import logging
from datetime import date, datetime

import httpx
import pytest
from google.transit import gtfs_realtime_pb2 as pb

from commuter_mcp.adapters import protobuf_feed
from commuter_mcp.adapters.protobuf_feed import (
    FeedUrls,
    ProtobufRealtimeFeed,
    decode_alerts,
    decode_trip_updates,
    decode_vehicle_positions,
)
from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import SourceStamp
from tests.doubles import TZ

NO_DATA = pb.TripUpdate.StopTimeUpdate.NO_DATA
SKIPPED = pb.TripUpdate.StopTimeUpdate.SKIPPED
CANCELED = pb.TripDescriptor.CANCELED


def message(ts=1_804_000_000) -> pb.FeedMessage:
    m = pb.FeedMessage()
    m.header.gtfs_realtime_version = "2.0"
    m.header.timestamp = ts
    return m


def trip(m, number, start_date="20270310"):
    t = m.entity.add(id=number).trip_update
    t.trip.route_id, t.trip.start_date = "RED", start_date
    t.vehicle.label = number
    return t


def feed_with(handler) -> ProtobufRealtimeFeed:
    # Handlers pass a body as `stream=httpx.ByteStream(...)`: httpx reads a `content=` body up
    # front, and the client reads the raw stream, which a body already read no longer has.
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    urls = FeedUrls(
        "https://feed.example/trip_updates",
        "https://feed.example/vehicle_positions",
        "https://feed.example/alerts",
    )
    return ProtobufRealtimeFeed(client, urls, "secret-token", TZ)


def test_trip_update_fields():
    m = message()
    e = m.entity.add(id="1")
    t = e.trip_update
    t.trip.trip_id, t.trip.route_id, t.trip.start_date = "RED_RD101_V1_A", "RED", "20270310"
    t.vehicle.label = "101"
    s = t.stop_time_update.add(stop_id="CENTRAL")
    s.arrival.time = 1_804_000_300
    t.stop_time_update.add(stop_id="NORTHGATE", schedule_relationship=NO_DATA)
    t.stop_time_update.add(stop_id="NORTHFIELD", schedule_relationship=SKIPPED)
    snap = decode_trip_updates(m.SerializeToString(), TZ)
    u = snap.items[0]
    assert (u.line_id, u.train_number, u.service_date, u.canceled) == ("RED", "101", date(2027, 3, 10), False)
    assert u.stops[0].arrival == datetime.fromtimestamp(1_804_000_300, TZ) and u.stops[0].departure is None
    assert u.stops[1].no_data and u.stops[2].skipped
    assert snap.stamp == SourceStamp("trip_updates", datetime.fromtimestamp(1_804_000_000, TZ))


def test_train_number_falls_back_to_trip_id_and_canceled_flag():
    m = message()
    t = m.entity.add(id="1").trip_update
    t.trip.trip_id, t.trip.route_id, t.trip.schedule_relationship = "BLUE_BL100_V1_A", "BLUE", CANCELED
    u = decode_trip_updates(m.SerializeToString(), TZ).items[0]
    assert (u.train_number, u.canceled) == ("100", True)


def test_departure_is_read_and_zero_times_are_ignored():
    m = message()
    t = m.entity.add(id="1").trip_update
    t.trip.trip_id, t.trip.route_id = "RED_RD101_V1_A", "RED"
    s = t.stop_time_update.add(stop_id="CENTRAL")
    s.arrival.time = 0
    s.departure.time = 1_804_000_400
    u = decode_trip_updates(m.SerializeToString(), TZ).items[0]
    assert u.stops[0].arrival is None
    assert u.stops[0].departure == datetime.fromtimestamp(1_804_000_400, TZ)


def test_service_date_falls_back_to_the_header_date():
    m = message()
    t = m.entity.add(id="1").trip_update
    t.trip.trip_id, t.trip.route_id = "RED_RD101_V1_A", "RED"
    u = decode_trip_updates(m.SerializeToString(), TZ).items[0]
    assert u.service_date == datetime.fromtimestamp(1_804_000_000, TZ).date()


def test_entities_of_the_wrong_kind_are_skipped():
    m = message()
    m.entity.add(id="1").alert.header_text.translation.add(text="x", language="en")
    t = m.entity.add(id="2").trip_update
    t.trip.trip_id, t.trip.route_id = "RED_RD101_V1_A", "RED"
    snap = decode_trip_updates(m.SerializeToString(), TZ)
    assert len(snap.items) == 1


def test_trip_update_without_a_train_number_is_skipped():
    m = message()
    m.entity.add(id="1").trip_update.trip.route_id = "RED"
    t = m.entity.add(id="2").trip_update
    t.trip.trip_id, t.trip.route_id = "RED_RD101_V1_A", "RED"
    snap = decode_trip_updates(m.SerializeToString(), TZ)
    assert [u.train_number for u in snap.items] == ["101"]


def vehicle_entity(m, timestamp=0, with_bearing=False):
    v = m.entity.add(id="1").vehicle
    v.trip.trip_id, v.trip.route_id, v.trip.start_date = "RED_RD101_V1_A", "RED", "20270310"
    v.vehicle.label = "101"
    v.position.latitude, v.position.longitude = 41.5, -87.5
    if with_bearing:
        v.position.bearing = 90.0
    v.timestamp = timestamp
    return v


def test_position_fields():
    m = message()
    vehicle_entity(m, timestamp=1_803_999_900)
    snap = decode_vehicle_positions(m.SerializeToString(), TZ)
    p = snap.items[0]
    assert (p.line_id, p.train_number, p.service_date) == ("RED", "101", date(2027, 3, 10))
    assert (p.latitude, p.longitude, p.bearing) == (41.5, -87.5, None)
    assert p.reported_at == datetime.fromtimestamp(1_803_999_900, TZ)
    assert snap.stamp == SourceStamp("vehicle_positions", datetime.fromtimestamp(1_804_000_000, TZ))


def test_position_without_a_train_number_is_skipped():
    m = message()
    m.entity.add(id="0").vehicle.trip.route_id = "RED"
    vehicle_entity(m)
    snap = decode_vehicle_positions(m.SerializeToString(), TZ)
    assert [p.train_number for p in snap.items] == ["101"]


def test_position_bearing_is_read_when_present():
    m = message()
    vehicle_entity(m, timestamp=1_803_999_900, with_bearing=True)
    assert decode_vehicle_positions(m.SerializeToString(), TZ).items[0].bearing == 90.0


def test_position_reported_at_falls_back_to_the_header_timestamp():
    m = message()
    vehicle_entity(m, timestamp=0)
    p = decode_vehicle_positions(m.SerializeToString(), TZ).items[0]
    assert p.reported_at == datetime.fromtimestamp(1_804_000_000, TZ)


def test_alert_fields():
    m = message()
    a = m.entity.add(id="A1").alert
    a.informed_entity.add(route_id="RED")
    a.informed_entity.add(route_id="RED", stop_id="CENTRAL")
    a.header_text.translation.add(text="Delays", language="en")
    a.description_text.translation.add(text="Signal problem", language="en")
    snap = decode_alerts(m.SerializeToString(), TZ)
    alert = snap.items[0]
    assert alert.id == "A1"
    assert alert.line_ids == ("RED",) and alert.station_ids == ("CENTRAL",)
    assert (alert.header, alert.description, alert.url) == ("Delays", "Signal problem", None)
    assert snap.stamp == SourceStamp("alerts", datetime.fromtimestamp(1_804_000_000, TZ))


def test_alert_active_periods_are_read():
    m = message()
    a = m.entity.add(id="A1").alert
    a.active_period.add(start=1_804_000_000, end=1_804_003_600)
    a.active_period.add(start=1_804_010_000)
    a.active_period.add(end=1_804_020_000)
    a.active_period.add()
    periods = decode_alerts(m.SerializeToString(), TZ).items[0].active_periods
    at = lambda s: datetime.fromtimestamp(s, TZ)
    assert periods == (
        (at(1_804_000_000), at(1_804_003_600)),
        (at(1_804_010_000), None),
        (None, at(1_804_020_000)),
        (None, None),
    )


def test_alert_without_periods_has_none():
    m = message()
    m.entity.add(id="A1").alert.header_text.translation.add(text="x", language="en")
    assert decode_alerts(m.SerializeToString(), TZ).items[0].active_periods == ()


def test_alert_url_is_read_when_present():
    m = message()
    a = m.entity.add(id="A1").alert
    a.url.translation.add(text="https://example.org/a", language="en")
    assert decode_alerts(m.SerializeToString(), TZ).items[0].url == "https://example.org/a"


@pytest.mark.parametrize("raw", [b"<!doctype html><html>not found</html>", b"\x00\x01garbage", b""])
def test_unreadable_body_is_unavailable(raw):
    with pytest.raises(Unavailable):
        decode_trip_updates(raw, TZ)


def test_message_without_header_timestamp_is_unavailable():
    m = pb.FeedMessage()
    m.header.gtfs_realtime_version = "2.0"
    with pytest.raises(Unavailable):
        decode_alerts(m.SerializeToString(), TZ)


def test_bad_start_date_is_unavailable():
    m = message()
    t = m.entity.add(id="1").trip_update
    t.trip.trip_id, t.trip.route_id, t.trip.start_date = "RED_RD101_V1_A", "RED", "not-a-date"
    with pytest.raises(Unavailable):
        decode_trip_updates(m.SerializeToString(), TZ)


def test_out_of_range_timestamp_is_unavailable():
    with pytest.raises(Unavailable):
        decode_alerts(message(ts=2**62).SerializeToString(), TZ)


def test_one_malformed_trip_update_is_skipped_and_the_rest_kept():
    m = message(); trip(m, "101", start_date="not-a-date"); trip(m, "103")
    assert [u.train_number for u in decode_trip_updates(m.SerializeToString(), TZ).items] == ["103"]


def test_one_malformed_position_is_skipped_and_the_rest_kept():
    m = message(); vehicle_entity(m, timestamp=2**62); vehicle_entity(m, timestamp=1_804_000_100)
    assert len(decode_vehicle_positions(m.SerializeToString(), TZ).items) == 1


def test_feed_with_only_malformed_entities_is_unavailable():
    m = message(); trip(m, "101", start_date="x"); trip(m, "103", start_date="y"); m.entity.add(id="a").alert.SetInParent()
    with pytest.raises(Unavailable):
        decode_trip_updates(m.SerializeToString(), TZ)


def _deleted_trip(m):
    trip(m, "101")


def _deleted_position(m):
    vehicle_entity(m)


def _deleted_alert(m):
    m.entity.add(id="A1").alert.header_text.translation.add(text="x", language="en")


@pytest.mark.parametrize("add, decode", [
    (_deleted_trip, decode_trip_updates),
    (_deleted_position, decode_vehicle_positions),
    (_deleted_alert, decode_alerts),
])
def test_deleted_entities_are_skipped(add, decode):
    m = message(); add(m); m.entity[0].is_deleted = True
    assert decode(m.SerializeToString(), TZ).items == ()


@pytest.mark.parametrize("translations, expected", [
    ([("es", "Obras"), ("en-US", "Track work")], "Track work"),
    ([("es", "Obras"), ("", "Track work")], "Track work"),
    ([("es", "Obras"), ("fr", "Travaux")], "Obras"),
    ([("EN", "Track work"), ("en", "Other")], "Track work"),
])
def test_alert_text_prefers_english(translations, expected):
    m = message()
    a = m.entity.add(id="A1").alert
    for text in (a.header_text, a.description_text, a.url):
        for language, value in translations:
            text.translation.add(text=value, language=language)
    alert = decode_alerts(m.SerializeToString(), TZ).items[0]
    assert (alert.header, alert.description, alert.url) == (expected, expected, expected)


async def test_body_at_the_cap_is_accepted_and_one_byte_more_is_not(monkeypatch):
    m = message()
    m.entity.add(id="A1").alert.header_text.translation.add(text="Delays", language="en")
    body = m.SerializeToString()
    feed = feed_with(lambda request: httpx.Response(200, stream=httpx.ByteStream(body)))
    monkeypatch.setattr(protobuf_feed, "_MAX_BODY_BYTES", len(body))
    assert len((await feed.alerts()).items) == 1
    monkeypatch.setattr(protobuf_feed, "_MAX_BODY_BYTES", len(body) - 1)
    with pytest.raises(Unavailable, match="The live feed returned unreadable data."):
        await feed.alerts()


class _DroppedStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"\x0a\x02"
        raise httpx.ReadError("connection reset")


async def test_connection_dropped_mid_body_is_unavailable():
    feed = feed_with(lambda request: httpx.Response(200, stream=_DroppedStream()))
    with pytest.raises(Unavailable) as info:
        await feed.alerts()
    assert str(info.value) == "The live feed could not be reached."
    assert "secret-token" not in str(info.value) and "feed.example" not in str(info.value)


@pytest.mark.parametrize("method", ["trip_updates", "vehicle_positions", "alerts"])
async def test_sends_bearer_token_to_the_right_url(method):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(message().SerializeToString()))

    await getattr(feed_with(handler), method)()
    assert seen[0].headers["authorization"] == "Bearer secret-token"
    assert str(seen[0].url) == f"https://feed.example/{method}"


async def test_asks_for_an_uncompressed_body():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(message().SerializeToString()))

    await feed_with(handler).alerts()
    assert seen[0].headers["accept-encoding"] == "identity"


async def test_compressed_body_is_counted_and_read_as_sent():
    # The cap counts the bytes on the wire, so a compressed body is never expanded.
    body = gzip.compress(message().SerializeToString())

    def handler(request):
        return httpx.Response(200, stream=httpx.ByteStream(body), headers={"content-encoding": "gzip"})

    with pytest.raises(Unavailable) as e:
        await feed_with(handler).alerts()
    assert str(e.value) == "The live feed returned unreadable data."


@pytest.mark.parametrize("status", [401, 403, 404, 500, 503])
async def test_bad_status_is_unavailable_without_leaking_the_token(status):
    with pytest.raises(Unavailable) as e:
        await feed_with(lambda r: httpx.Response(status)).trip_updates()
    assert "secret-token" not in str(e.value) and "feed.example" not in str(e.value)


async def test_timeout_is_unavailable():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(Unavailable):
        await feed_with(handler).vehicle_positions()


async def test_connection_error_is_unavailable_without_leaking_details():
    def handler(request):
        raise httpx.ConnectError("refused by feed.example", request=request)

    with pytest.raises(Unavailable) as e:
        await feed_with(handler).trip_updates()
    assert "feed.example" not in str(e.value)


async def test_html_page_with_status_200_is_unavailable():
    with pytest.raises(Unavailable):
        await feed_with(lambda r: httpx.Response(200, stream=httpx.ByteStream(b"<!doctype html>"))).alerts()


_BAD = b"BADX"
_INVALID_UTF8 = b"\xff\xfe\xfd\xfc"


def _corrupt(m) -> bytes:
    raw = m.SerializeToString()
    assert raw.count(_BAD) == 1
    return raw.replace(_BAD, _INVALID_UTF8)


def _decoded_or_unavailable(decode, raw):
    """Whatever the protobuf runtime does with invalid UTF-8, it is a skip or Unavailable, never another error."""
    try:
        return decode(raw, TZ).items
    except Unavailable:
        return None


def test_trip_update_with_a_non_utf8_start_date_is_skipped_and_the_rest_kept():
    m = message(); trip(m, "101", start_date="BADX"); trip(m, "103")
    items = _decoded_or_unavailable(decode_trip_updates, _corrupt(m))
    assert items is not None, "expected a skip, not a whole-message failure"
    assert [u.train_number for u in items] == ["103"]


def test_position_with_a_non_utf8_label_is_skipped_and_the_rest_kept():
    m = message(); vehicle_entity(m, timestamp=1_804_000_100); vehicle_entity(m, timestamp=1_804_000_100)
    m.entity[0].vehicle.vehicle.label = "BADX"
    m.entity[1].id = "2"; m.entity[1].vehicle.vehicle.label = "103"
    items = _decoded_or_unavailable(decode_vehicle_positions, _corrupt(m))
    assert items is not None, "expected a skip, not a whole-message failure"
    assert [p.train_number for p in items] == ["103"]


def test_alert_with_non_utf8_text_is_skipped_and_the_rest_kept():
    m = message()
    m.entity.add(id="A1").alert.header_text.translation.add(text="BADX", language="en")
    m.entity.add(id="A2").alert.header_text.translation.add(text="Delays", language="en")
    items = _decoded_or_unavailable(decode_alerts, _corrupt(m))
    assert items is not None, "expected a skip, not a whole-message failure"
    assert [a.id for a in items] == ["A2"]


async def test_bad_status_is_logged_without_the_url_or_token(caplog):
    caplog.set_level(logging.WARNING)
    with pytest.raises(Unavailable):
        await feed_with(lambda r: httpx.Response(503)).vehicle_positions()
    [record] = [r for r in caplog.records if r.name == protobuf_feed.__name__]
    assert record.levelno == logging.WARNING
    assert "vehicle_positions" in record.getMessage() and "503" in record.getMessage()
    assert "secret-token" not in caplog.text and "feed.example" not in caplog.text


def test_skipped_entities_are_logged_with_a_count(caplog):
    caplog.set_level(logging.WARNING)
    m = message(); trip(m, "101", start_date="x"); trip(m, "102", start_date="y"); trip(m, "103")
    decode_trip_updates(m.SerializeToString(), TZ)
    [record] = [r for r in caplog.records if r.name == protobuf_feed.__name__]
    assert record.levelno == logging.WARNING
    assert "2" in record.getMessage() and "trip_updates" in record.getMessage()


def _unusual_records(caplog):
    return [r for r in caplog.records if r.name == protobuf_feed.__name__ and r.levelno >= logging.INFO]


def test_normal_trip_updates_log_nothing(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    for number in ("101", "102"):
        trip(m, number).stop_time_update.add(stop_id="CENTRAL").arrival.time = 1_804_000_300
    decode_trip_updates(m.SerializeToString(), TZ)
    assert _unusual_records(caplog) == []


def test_unusual_trips_are_logged_once_with_counts(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    trip(m, "101").trip.schedule_relationship = CANCELED
    trip(m, "102").trip.schedule_relationship = pb.TripDescriptor.ADDED
    trip(m, "103").stop_time_update.add(stop_id="CENTRAL", schedule_relationship=SKIPPED)
    trip(m, "104")
    m.entity[-1].is_deleted = True
    decode_trip_updates(m.SerializeToString(), TZ)
    records = _unusual_records(caplog)
    assert len(records) == 1 and records[0].levelno == logging.INFO
    text = records[0].getMessage()
    for part in ("canceled=1", "added=1", "skipped stops=1", "deleted=1", "101", "102", "103", "104"):
        assert part in text


def test_unusual_trip_log_lists_at_most_five_trains(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    for number in range(201, 208):
        trip(m, str(number)).trip.schedule_relationship = CANCELED
    decode_trip_updates(m.SerializeToString(), TZ)
    records = _unusual_records(caplog)
    assert len(records) == 1
    text = records[0].getMessage()
    assert "canceled=7" in text
    assert all(str(n) in text for n in range(201, 206))
    assert "206" not in text and "207" not in text


def test_no_data_stops_are_not_unusual(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    trip(m, "101").stop_time_update.add(stop_id="CENTRAL", schedule_relationship=NO_DATA)
    decode_trip_updates(m.SerializeToString(), TZ)
    assert _unusual_records(caplog) == []


def test_other_feeds_never_log_unusual_trips(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    v = m.entity.add(id="1").vehicle
    v.trip.route_id, v.vehicle.label = "RED", "101"
    v.trip.schedule_relationship = CANCELED
    decode_vehicle_positions(m.SerializeToString(), TZ)
    a = message()
    a.entity.add(id="a1", is_deleted=True).alert.header_text.translation.add(text="x", language="en")
    decode_alerts(a.SerializeToString(), TZ)
    assert _unusual_records(caplog) == []


def test_unusual_trip_labels_are_made_safe(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    trip(m, "10\n1").trip.schedule_relationship = CANCELED
    trip(m, "9" * 200).trip.schedule_relationship = CANCELED
    decode_trip_updates(m.SerializeToString(), TZ)
    [record] = _unusual_records(caplog)
    text = record.getMessage()
    assert "\n" not in text
    assert "10?1" in text
    assert max(len(run) for run in text.replace(",", " ").split() if set(run) == {"9"}) == 20


def test_unusual_trips_without_numbers_omit_the_trains_clause(caplog):
    caplog.set_level(logging.INFO)
    m = message()
    m.entity.add(id="gone", is_deleted=True).alert.SetInParent()
    decode_trip_updates(m.SerializeToString(), TZ)
    [record] = _unusual_records(caplog)
    assert "deleted=1" in record.getMessage()
    assert "trains" not in record.getMessage()


def test_a_failing_inspect_hook_does_not_change_decoding(caplog):
    caplog.set_level(logging.WARNING)
    m = message()
    trip(m, "101")
    raw = m.SerializeToString()

    def broken(_message):
        raise KeyError("boom")

    expected = protobuf_feed._decode(raw, TZ, "trip_updates", protobuf_feed._trip_update)
    got = protobuf_feed._decode(raw, TZ, "trip_updates", protobuf_feed._trip_update, broken)
    assert got == expected
    [record] = [r for r in caplog.records if r.name == protobuf_feed.__name__]
    assert record.levelno == logging.WARNING
    assert "KeyError" in record.getMessage()
