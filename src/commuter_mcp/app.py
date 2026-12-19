"""The composition root: the one place adapters are built and wired into the HTTP app.

Run with: uv run uvicorn commuter_mcp.app:create_app --factory --host 0.0.0.0 --port 8080
"""

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta

from httpx import AsyncClient
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Mount, Route

from commuter_mcp.adapters.caching_feed import CachingRealtimeFeed
from commuter_mcp.adapters.protobuf_feed import FeedUrls, ProtobufRealtimeFeed
from commuter_mcp.adapters.sqlite_schedule import SqliteScheduleRepository
from commuter_mcp.adapters.system_clock import SystemClock
from commuter_mcp.ports import Clock, RealtimeFeed, ScheduleRepository
from commuter_mcp.services.departures import DeparturesService
from commuter_mcp.services.line_status import LineStatusService
from commuter_mcp.services.station_lookup import StationLookup
from commuter_mcp.services.train_location import TrainLocationService
from commuter_mcp.settings import Settings
from commuter_mcp.tools.handlers import Services, register_tools
from commuter_mcp.tools.registry import ToolRegistry

SERVER_NAME = "chicago-commuter-mcp"

# Every method, so no request under /.well-known/ gets anything but the empty 404.
_ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def build_server(settings: Settings, schedule: ScheduleRepository, feed: RealtimeFeed, clock: Clock) -> MCPServer:
    """The MCP server with the five tools, over the given adapters."""
    # Nothing to notify, and an open listen stream keeps a Cloud Run instance billed.
    server = MCPServer(SERVER_NAME, subscriptions=False)
    stations = StationLookup(schedule, settings.station_aliases)
    services = Services(
        stations=stations,
        departures=DeparturesService(schedule, feed, clock, stations),
        line_status=LineStatusService(schedule, feed, clock),
        train_location=TrainLocationService(schedule, feed, clock),
    )
    registry = ToolRegistry(settings.disclaimer)
    register_tools(registry, services)
    registry.install(server)
    return server


def create_app(
    settings: Settings | None = None,
    *,
    schedule: ScheduleRepository | None = None,
    feed: RealtimeFeed | None = None,
    clock: Clock | None = None,
) -> Starlette:
    """The ASGI app. Builds every adapter not passed in, and closes those at shutdown.

    A schedule file that cannot be read raises ScheduleUnreadable, so the process fails to start.
    """
    _configure_logging()
    settings = settings or Settings()  # type: ignore[call-arg]  # read from the environment and .env
    clock = clock or SystemClock(settings.tz)
    owned = AsyncExitStack()  # what this function built, closed in reverse order at shutdown

    # The schedule comes first: if its file is refused, nothing else is open yet.
    if schedule is None:
        repository = SqliteScheduleRepository(settings.schedule_path, settings.tz)
        owned.callback(repository.close)
        schedule = repository
    if feed is None:
        timeout = settings.upstream_timeout_seconds
        client = AsyncClient(timeout=timeout)
        owned.push_async_callback(client.aclose)
        urls = FeedUrls(settings.feed_trip_updates_url, settings.feed_vehicle_positions_url, settings.feed_alerts_url)
        feed = CachingRealtimeFeed(
            ProtobufRealtimeFeed(client, urls, settings.feed_api_key, settings.tz),
            clock,
            ttl=timedelta(seconds=settings.realtime_ttl_seconds),
            max_stale=timedelta(seconds=settings.realtime_max_stale_seconds),
            fetch_timeout=timedelta(seconds=timeout),
        )

    server = build_server(settings, schedule, feed, clock)
    mcp_app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.allowed_hosts,
            allowed_origins=settings.allowed_origins,
        ),
    )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with owned:  # closes the built adapters after the SDK app's own lifespan has finished
            async with mcp_app.router.lifespan_context(mcp_app):
                yield

    return Starlette(
        routes=[
            # First, so it wins over any discovery route the SDK mounts, now or in a later version.
            Route("/.well-known/{path:path}", _not_found, methods=_ALL_METHODS),
            # A GET opens an event stream that stays open, which keeps a Cloud Run instance billed.
            Route("/mcp", _method_not_allowed, methods=["GET"]),
            Mount("/", app=mcp_app),
        ],
        lifespan=lifespan,
    )


async def _not_found(request: Request) -> Response:
    return Response(status_code=404)


async def _method_not_allowed(request: Request) -> Response:
    return Response(status_code=405, headers={"Allow": "POST"})


def _configure_logging() -> None:
    """Log at INFO, set up once (basicConfig does nothing when the root logger has handlers).

    httpx logs each request's URL at INFO, so it is held to WARNING. The SDK's streamable HTTP
    transport logs "Terminating session" at INFO on every stateless request, so it is held there too.
    """
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)
