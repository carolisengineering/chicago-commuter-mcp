"""Upstream client for the three GTFS-realtime feeds: protobuf bytes in, domain objects out."""

import logging
from collections.abc import Callable, Iterable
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

logger = logging.getLogger(__name__)

_UNREADABLE = "The live feed returned unreadable data."
_UNREACHABLE = "The live feed could not be reached."

_MAX_BODY_BYTES = 10 * 1024 * 1024

_NO_DATA = pb.TripUpdate.StopTimeUpdate.NO_DATA
_SKIPPED = pb.TripUpdate.StopTimeUpdate.SKIPPED
_CANCELED = pb.TripDescriptor.CANCELED

# What a malformed entity can raise while it is being read:
# - ValueError: strptime on a bad start_date, or datetime.fromtimestamp on a timestamp
#   whose year is out of range.
# - OverflowError, OSError: datetime.fromtimestamp on a timestamp too large for the
#   platform's time functions. Which one depends on the platform and the value.
_ENTITY_ERRORS = (ValueError, OverflowError, OSError)


def _text(value: str | bytes) -> str:
    """A string field's value. The protobuf runtime returns bytes for text that is not valid UTF-8."""
    if isinstance(value, bytes):
        raise ValueError("text is not valid UTF-8")
    return value


def _at(seconds: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(seconds, tz)


def _decode[T](
    raw: bytes,
    tz: ZoneInfo,
    source: str,
    read_entity: Callable[[pb.FeedEntity, datetime, ZoneInfo], T | None],
    inspect: Callable[[pb.FeedMessage], None] | None = None,
) -> FeedSnapshot[T]:
    """Parse a feed message and read its entities.

    A message that does not parse, or whose header timestamp is missing or out of range, is
    Unavailable. An entity that cannot be read is skipped and counted; the feed is Unavailable
    only when nothing was read and at least one entity was skipped for that reason. `inspect`, when
    given, sees the parsed message, deleted entities included, before any entity is read; an
    error it raises is logged and does not affect decoding.
    """
    try:
        message = pb.FeedMessage()
        message.ParseFromString(raw)
        if not message.header.timestamp:
            raise ValueError("no header timestamp")
        fetched_at = _at(message.header.timestamp, tz)
    except (DecodeError, *_ENTITY_ERRORS):
        raise Unavailable(_UNREADABLE) from None
    if inspect is not None:
        try:
            inspect(message)
        except Exception as error:  # a logging check must never stop the feed from being read
            logger.warning("The unusual-trips check failed: %s", type(error).__name__)
    items: list[T] = []
    malformed = 0
    for entity in message.entity:
        if entity.is_deleted:
            continue
        try:
            item = read_entity(entity, fetched_at, tz)
        except _ENTITY_ERRORS:
            malformed += 1
            continue
        if item is not None:
            items.append(item)
    if malformed:
        logger.warning("Skipped %d unreadable entities in the %s feed", malformed, source)
    if malformed and not items:
        raise Unavailable(_UNREADABLE)
    return FeedSnapshot(tuple(items), SourceStamp(source, fetched_at))


def _train_number(trip: pb.TripDescriptor, vehicle: pb.VehicleDescriptor) -> str | None:
    """The train number, or None when the entity has neither a vehicle label nor a trip ID."""
    return _text(vehicle.label) or train_number_from_trip_id(_text(trip.trip_id)) or None


_MAX_LOGGED_TRAINS = 5
_MAX_LOGGED_LABEL = 20


def _log_safe(number: str) -> str:
    """A train number fit for a log line: unprintable characters become '?', cut to 20 characters."""
    return "".join(ch if ch.isprintable() else "?" for ch in number)[:_MAX_LOGGED_LABEL]


def _log_unusual_trips(message: pb.FeedMessage) -> None:
    """Log one INFO line when the trip updates hold anything but plain scheduled trips.

    Counts trips by their schedule relationship (other than SCHEDULED), skipped stops, and
    deleted entities, and names the first few trains. Logs nothing when all counts are zero.
    """
    counts: dict[str, int] = {}
    skipped_stops = deleted = 0
    trains: list[str] = []
    for entity in message.entity:
        unusual = False
        if entity.is_deleted:
            deleted += 1
            unusual = True
        if entity.HasField("trip_update"):
            tu = entity.trip_update
            if (relationship := tu.trip.schedule_relationship) != pb.TripDescriptor.SCHEDULED:
                name = pb.TripDescriptor.ScheduleRelationship.Name(relationship).lower()
                counts[name] = counts.get(name, 0) + 1
                unusual = True
            if skipped := sum(stu.schedule_relationship == _SKIPPED for stu in tu.stop_time_update):
                skipped_stops += skipped
                unusual = True
            if unusual:
                try:
                    number = _train_number(tu.trip, tu.vehicle)
                except ValueError:
                    number = None
                if number is not None:
                    trains.append(_log_safe(number))
    if skipped_stops:
        counts["skipped stops"] = skipped_stops
    if deleted:
        counts["deleted"] = deleted
    if not counts:
        return
    summary = ", ".join(f"{name}={count}" for name, count in counts.items())
    if named := list(dict.fromkeys(trains))[:_MAX_LOGGED_TRAINS]:
        logger.info("Unusual trips in the trip_updates feed: %s; trains %s", summary, ", ".join(named))
    else:
        logger.info("Unusual trips in the trip_updates feed: %s", summary)


def _service_date(trip: pb.TripDescriptor, fetched_at: datetime) -> date:
    if start_date := _text(trip.start_date):
        return datetime.strptime(start_date, "%Y%m%d").date()
    return fetched_at.date()


def _stop_update(stu: pb.TripUpdate.StopTimeUpdate, tz: ZoneInfo) -> StopUpdate:
    def event_time(field: str) -> datetime | None:
        if not stu.HasField(field):
            return None
        seconds = getattr(stu, field).time
        return _at(seconds, tz) if seconds > 0 else None

    return StopUpdate(
        stop_id=_text(stu.stop_id),
        arrival=event_time("arrival"),
        departure=event_time("departure"),
        skipped=stu.schedule_relationship == _SKIPPED,
        no_data=stu.schedule_relationship == _NO_DATA,
    )


def _trip_update(entity: pb.FeedEntity, fetched_at: datetime, tz: ZoneInfo) -> TripUpdate | None:
    if not entity.HasField("trip_update"):
        return None
    tu = entity.trip_update
    train_number = _train_number(tu.trip, tu.vehicle)
    if train_number is None:
        return None
    return TripUpdate(
        line_id=_text(tu.trip.route_id),
        train_number=train_number,
        service_date=_service_date(tu.trip, fetched_at),
        canceled=tu.trip.schedule_relationship == _CANCELED,
        stops=tuple(_stop_update(stu, tz) for stu in tu.stop_time_update),
    )


def _vehicle_position(entity: pb.FeedEntity, fetched_at: datetime, tz: ZoneInfo) -> VehiclePosition | None:
    if not entity.HasField("vehicle"):
        return None
    v = entity.vehicle
    train_number = _train_number(v.trip, v.vehicle)
    if train_number is None:
        return None
    return VehiclePosition(
        line_id=_text(v.trip.route_id),
        train_number=train_number,
        service_date=_service_date(v.trip, fetched_at),
        latitude=v.position.latitude,
        longitude=v.position.longitude,
        bearing=v.position.bearing if v.position.HasField("bearing") else None,
        reported_at=_at(v.timestamp, tz) if v.timestamp else fetched_at,
    )


def _first_text(translated: pb.TranslatedString) -> str | None:
    """The English translation, else one with no language, else the first; None when there are none."""
    translations = translated.translation
    for wanted in (lambda lang: lang == "en" or lang.startswith("en-"), lambda lang: lang == ""):
        for t in translations:
            if wanted(_text(t.language).lower()):
                return _text(t.text)
    return _text(translations[0].text) if translations else None


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(v for v in values if v))


def _alert(entity: pb.FeedEntity, fetched_at: datetime, tz: ZoneInfo) -> Alert | None:
    if not entity.HasField("alert"):
        return None
    a = entity.alert
    return Alert(
        id=_text(entity.id),
        line_ids=_unique(_text(i.route_id) for i in a.informed_entity),
        station_ids=_unique(_text(i.stop_id) for i in a.informed_entity),
        header=_first_text(a.header_text) or "",
        description=_first_text(a.description_text) or "",
        url=_first_text(a.url),
        active_periods=tuple(
            (_at(p.start, tz) if p.start else None, _at(p.end, tz) if p.end else None) for p in a.active_period
        ),
    )


def decode_trip_updates(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[TripUpdate]:
    return _decode(raw, tz, "trip_updates", _trip_update, _log_unusual_trips)


def decode_vehicle_positions(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[VehiclePosition]:
    return _decode(raw, tz, "vehicle_positions", _vehicle_position)


def decode_alerts(raw: bytes, tz: ZoneInfo) -> FeedSnapshot[Alert]:
    return _decode(raw, tz, "alerts", _alert)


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
        return decode_trip_updates(await self._get("trip_updates", self._urls.trip_updates), self._tz)

    async def vehicle_positions(self) -> FeedSnapshot[VehiclePosition]:
        return decode_vehicle_positions(await self._get("vehicle_positions", self._urls.vehicle_positions), self._tz)

    async def alerts(self) -> FeedSnapshot[Alert]:
        return decode_alerts(await self._get("alerts", self._urls.alerts), self._tz)

    async def _get(self, feed: str, url: str) -> bytes:
        # The body is asked for uncompressed and read exactly as sent, so the cap counts the bytes
        # that arrive and a small compressed body can never expand past it. A body compressed
        # anyway does not decode, and the feed is unreadable.
        headers = {"Authorization": f"Bearer {self._token}", "Accept-Encoding": "identity"}
        try:
            async with self._client.stream("GET", url, headers=headers) as response:
                if response.status_code != 200:
                    # Names the feed, never the URL or the token.
                    logger.warning("The %s feed answered with status %d", feed, response.status_code)
                    raise Unavailable(_UNREACHABLE)
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > _MAX_BODY_BYTES:
                        raise Unavailable(_UNREADABLE)
        except httpx.HTTPError:
            raise Unavailable(_UNREACHABLE) from None
        return bytes(body)
