"""Every setting the server and the schedule builder read, validated once at startup."""

import json
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

MIN_REALTIME_TTL_SECONDS = 30


def _require_url(value: str) -> str:
    value = value.strip()
    scheme, separator, rest = value.partition("://")
    if scheme not in ("http", "https") or not separator or not rest or " " in rest:
        raise ValueError("must be an http or https URL")
    return value


class AgencySettings(BaseSettings):
    """What the server and the schedule builder both need to know about the agency."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    agency_timezone: str = "America/Chicago"

    @field_validator("agency_timezone")
    @classmethod
    def _timezone_exists(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown time zone: {value}") from error
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.agency_timezone)


class BuildSettings(AgencySettings):
    """Settings for the schedule builder, which needs no feed credentials."""

    schedule_zip_url: str
    schedule_published_url: str

    _urls = field_validator("schedule_zip_url", "schedule_published_url")(_require_url)


class Settings(AgencySettings):
    """Settings for the server."""

    feed_api_key: str = Field(min_length=1, repr=False)  # kept out of repr so a stray log line cannot leak it
    feed_trip_updates_url: str
    feed_vehicle_positions_url: str
    feed_alerts_url: str

    disclaimer: str

    realtime_ttl_seconds: int = Field(default=30, ge=MIN_REALTIME_TTL_SECONDS)
    upstream_timeout_seconds: float = Field(default=5, gt=0)
    realtime_max_stale_seconds: int = Field(default=300, ge=0)

    schedule_path: Path = Path("data/schedule.db")
    allowed_hosts: Annotated[list[str], NoDecode]
    allowed_origins: Annotated[list[str], NoDecode] = []
    # Other names riders use for a station, as "name=STATION_ID, name=STATION_ID".
    station_aliases: Annotated[dict[str, str], NoDecode] = {}

    _urls = field_validator("feed_trip_updates_url", "feed_vehicle_positions_url", "feed_alerts_url")(_require_url)

    @field_validator("feed_api_key")
    @classmethod
    def _key_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("feed_api_key must not be blank")
        return value.strip()

    @field_validator("disclaimer")
    @classmethod
    def _disclaimer_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("disclaimer must not be blank")
        return value

    @field_validator("allowed_hosts", "allowed_origins", mode="before")
    @classmethod
    def _split_list(cls, value: object) -> object:
        if isinstance(value, str):
            if value.strip().startswith("["):
                return json.loads(value)  # the JSON list form, such as ["a.example", "b.example"]
            return [host.strip() for host in value.split(",") if host.strip()]
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _at_least_one_host(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("allowed_hosts must name at least one host, or every request is refused")
        return value

    @field_validator("station_aliases", mode="before")
    @classmethod
    def _split_aliases(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        aliases = {}
        for entry in (part.strip() for part in value.split(",")):
            if not entry:
                continue
            name, separator, station_id = (piece.strip() for piece in entry.partition("="))
            if not (name and separator and station_id):
                raise ValueError(f"station alias must look like name=STATION_ID, got: {entry}")
            aliases[name] = station_id
        return aliases
