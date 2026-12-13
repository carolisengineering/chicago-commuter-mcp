"""Upstream client for the three GTFS-realtime feeds: protobuf bytes in, domain objects out."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as pb

from commuter_mcp.adapters.upstream_ids import train_number_from_trip_id
from commuter_mcp.domain.errors import Unavailable
from commuter_mcp.domain.model import (
    Alert,
    FeedSnapshot,
    SourceStamp,
    StopUpdate,
    TripUpdate,
    VehiclePosition,
)

_UNREADABLE = "The live feed returned unreadable data."
_UNREACHABLE = "The live feed could not be reached."

_NO_DATA = pb.TripUpdate.StopTimeUpdate.NO_DATA
_SKIPPED = pb.TripUpdate.StopTimeUpdate.SKIPPED
_CANCELED = pb.TripDescriptor.CANCELED

# What a malformed message can raise while it is being read:
# - DecodeError: ParseFromString on bytes that are not a protobuf message.
# - ValueError: strptime on a bad start_date, the missing header timestamp check in
#   _decode, or datetime.fromtimestamp on a timestamp whose year is out of range.
# - OverflowError, OSError: datetime.fromtimestamp on a timestamp too large for the
#   platform's time functions. Which one depends on the platform and the value.
_PARSE_ERRORS = (DecodeError, ValueError, OverflowError, OSError)


def _at(seconds: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(seconds, tz)


def _decode[T](
    raw: bytes,
    tz: ZoneInfo,
    source: str,
    read_entities: Callable[[Iterable[pb.FeedEntity], datetime, ZoneInfo], Iterable[T]],
) -> FeedSnapshot[T]:
    """Parse a feed message and read its entities; any parse failure is Unavailable."""
    try:
        message = pb.FeedMessage()
        message.ParseFromString(raw)
        if not message.header.timestamp:
            raise ValueError("no header timestamp")
        fetched_at = _at(message.header.timestamp, tz)
        items = tuple(read_entities(message.entity, fetched_at, tz))
    except _PARSE_ERRORS:
        raise Unavailable(_UNREADABLE) from None
    return FeedSnapshot(items, SourceStamp(source, fetched_at))


def _train_number(trip: pb.TripDescriptor, vehicle: pb.VehicleDescriptor) -> str | None:
    """The train number, or None when the entity has neither a vehicle label nor a trip ID."""
    return vehicle.label or train_number_from_trip_id(trip.trip_id) or None


def _service_date(trip: pb.TripDescriptor, fetched_at: datetime) -> date:
    if trip.start_date:
        return datetime.strptime(trip.start_date, "%Y%m%d").date()
    return fetched_at.date()


def _stop_update(stu: pb.TripUpdate.StopTimeUpdate, tz: ZoneInfo) -> StopUpdate:
    def event_time(field: str) -> datetime | None:
        if not stu.HasField(field):
            return None
        seconds = getattr(stu, field).time
        return _at(seconds, tz) if seconds > 0 else None

    return StopUpdate(
        stop_id=stu.stop_id,
        arrival=event_time("arrival"),
        departure=event_time("departure"),
        skipped=stu.schedule_relationship == _SKIPPED,
        no_data=stu.schedule_relationship == _NO_DATA,
    )


def _trip_updates(entities: Iterable[pb.FeedEntity], fetched_at: datetime, tz: ZoneInfo) -> Iterator[TripUpdate]:
    for entity in entities:
        if not entity.HasField("trip_update"):
            continue
        tu = entity.trip_update
        train_number = _train_number(tu.trip, tu.vehicle)
        if train_number is None:
            continue
        yield TripUpdate(
            line_id=tu.trip.route_id,
            train_number=train_number,
            service_date=_service_date(tu.trip, fetched_at),
            canceled=tu.trip.schedule_relationship == _CANCELED,
            stops=tuple(_stop_update(stu, tz) for stu in tu.stop_time_update),
        )


def _vehicle_positions(entities: Iterable[pb.FeedEntity], fetched_at: datetime, tz: ZoneInfo) -> Iterator[VehiclePosition]:
    for entity in entities:
        if not entity.HasField("vehicle"):
            continue
        v = entity.vehicle
        train_number = _train_number(v.trip, v.vehicle)
        if train_number is None:
            continue
        yield VehiclePosition(
            line_id=v.trip.route_id,
            train_number=train_number,
            service_date=_service_date(v.trip, fetched_at),
            latitude=v.position.latitude,
            longitude=v.position.longitude,
            bearing=v.position.bearing if v.position.HasField("bearing") else None,
            reported_at=_at(v.timestamp, tz) if v.timestamp else fetched_at,
        )


def _first_text(translated: pb.TranslatedString) -> str:
    return translated.translation[0].text if translated.translation else ""


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(v for v in values if v))


def _alerts(entities: Iterable[pb.FeedEntity], fetched_at: datetime, tz: ZoneInfo) -> Iterator[Alert]:
    for entity in entities:
        if not entity.HasField("alert"):
            continue
        a = entity.alert
        yield Alert(
            id=entity.id,
            line_ids=_unique(i.route_id for i in a.informed_entity),
            station_ids=_unique(i.stop_id for i in a.informed_entity),
            header=_first_text(a.header_text),
            description=_first_text(a.description_text),
            url=_first_text(a.url) if a.HasField("url") and a.url.translation else None,
        )


def decode_trip_updates(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[TripUpdate]:
    return _decode(raw, tz, "trip_updates", _trip_updates)


def decode_vehicle_positions(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[VehiclePosition]:
    return _decode(raw, tz, "vehicle_positions", _vehicle_positions)


def decode_alerts(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[Alert]:
    return _decode(raw, tz, "alerts", _alerts)


@dataclass(frozen=True, slots=True)
class FeedUrls:
    trip_updates: str
    vehicle_positions: str
    alerts: str


class ProtobufRealtimeFeed:
    """The RealtimeFeed port over HTTP. No caching; the timeout lives on the client."""

    def __init__(self, client: httpx.AsyncClient, urls: FeedUrls, token: str, tz: ZoneInfo) -> None:
        self._client = client
        self._urls = urls
        self._token = token
        self._tz = tz

    async def trip_updates(self) -> FeedSnapshot[TripUpdate]:
        return decode_trip_updates(await self._get(self._urls.trip_updates), self._tz)

    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]:
        return decode_vehicle_positions(await self._get(self._urls.vehicle_positions), self._tz)

    async def alerts(self) -> FeedSnapshot[Alert]:
        return decode_alerts(await self._get(self._urls.alerts), self._tz)

    async def _get(self, url: str) -> bytes:
        try:
            response = await self._client.get(url, headers={"Authorization": f"Bearer {self._token}"})
        except httpx.HTTPError:
            raise Unavailable(_UNREACHABLE) from None
        if response.status_code != 200:
            raise Unavailable(_UNREACHABLE)
        return response.content
