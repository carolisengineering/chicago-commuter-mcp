"""The five tool handlers. Each is one call to one service."""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field

from commuter_mcp.domain.model import ToolResult
from commuter_mcp.services.departures import DeparturesService
from commuter_mcp.services.line_status import LineStatusService
from commuter_mcp.services.station_lookup import StationLookup
from commuter_mcp.services.train_location import TrainLocationService
from commuter_mcp.tools.registry import ToolRegistry


@dataclass(frozen=True)
class Services:
    stations: StationLookup
    departures: DeparturesService
    line_status: LineStatusService
    train_location: TrainLocationService


def register_tools(registry: ToolRegistry, services: Services) -> None:
    @registry.register(
        "next_trains",
        "Upcoming trains from a station, with scheduled times and live times where the live feed has them. "
        "Optionally filter by line, destination station, direction, or a start time (24-hour HH:MM). "
        "Station and line names or codes are both accepted.",
        {"station": "CENTRAL"},
    )
    async def next_trains(
        station: str,
        to_station: str | None = None,
        direction: Literal["inbound", "outbound"] | None = None,
        after: Annotated[str | None, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = None,
        limit: Annotated[int, Field(ge=1, le=20)] = 5,
        line: str | None = None,
    ) -> ToolResult:
        return await services.departures.next_trains(station, to_station, direction, after, limit, line)

    @registry.register(
        "train_status",
        "Scheduled and live time for one train at one station, by train number. "
        "Pass the line when the same train number runs on more than one line.",
        {"train_number": "101", "station": "CENTRAL"},
    )
    async def train_status(train_number: str, station: str, line: str | None = None) -> ToolResult:
        return await services.departures.train_status(train_number, station, line)

    @registry.register(
        "line_status",
        "Service alerts currently posted for one line.",
        {"line": "RED"},
    )
    async def line_status(line: str) -> ToolResult:
        return await services.line_status.line_status(line)

    @registry.register(
        "train_location",
        "Last reported position of a train, by train number. "
        "Pass the line when the same train number runs on more than one line.",
        {"train_number": "101"},
    )
    async def train_location(train_number: str, line: str | None = None) -> ToolResult:
        return await services.train_location.train_location(train_number, line)

    @registry.register(
        "find_station",
        "Look up stations by name or code. Returns the closest matches with their codes.",
        {"query": "central"},
    )
    async def find_station(query: str) -> ToolResult:
        return services.stations.search(query)
