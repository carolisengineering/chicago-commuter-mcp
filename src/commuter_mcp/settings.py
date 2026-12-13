"""Every setting the server and the schedule builder read, validated once at startup."""

from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

MIN_REALTIME_TTL_SECONDS = 30


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    feed_api_key: str = Field(min_length=1, repr=False)  # kept out of repr so a stray log line cannot leak it
    feed_trip_updates_url: str = Field(min_length=1)
    feed_vehicle_positions_url: str = Field(min_length=1)
    feed_alerts_url: str = Field(min_length=1)

    # Used only by the schedule builder.
    schedule_zip_url: str = ""
    schedule_published_url: str = ""

    disclaimer: str
    agency_timezone: str = "America/Chicago"

    realtime_ttl_seconds: int = Field(default=30, ge=MIN_REALTIME_TTL_SECONDS)
    upstream_timeout_seconds: float = Field(default=5, gt=0)
    realtime_max_stale_seconds: int = Field(default=300, ge=0)

    schedule_path: Path = Path("data/schedule.db")
    allowed_hosts: Annotated[list[str], NoDecode] = ["localhost:8080", "127.0.0.1:8080"]

    @field_validator("disclaimer")
    @classmethod
    def _disclaimer_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("disclaimer must not be blank")
        return value

    @field_validator("agency_timezone")
    @classmethod
    def _timezone_exists(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown time zone: {value}") from error
        return value

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return [host.strip() for host in value.split(",") if host.strip()]
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.agency_timezone)
