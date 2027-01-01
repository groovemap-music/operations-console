"""Console test application: the production routes over a fixed metrics source.

``create_test_app`` serves the console's real route table, including the session gate on every
data route, the ticketed WebSocket, the admin proxy, and the static shell, over a
``DashboardApp`` whose collectors return fixed readings instead of polling services, RabbitMQ,
Neo4j, and PostgreSQL. Session validation goes wherever ``dashboard.session_auth.gate`` points:
the in-process fake catalog-api in unit tests, or the standalone fake server the browser suite
starts and names through ``API_HOST`` / ``API_PORT``.
"""

import asyncio
import contextlib
import os
from collections.abc import AsyncGenerator, Callable  # noqa: TC003  # FastAPI resolves lifespan annotations at runtime.
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
from fastapi import FastAPI  # noqa: TC002  # FastAPI resolves lifespan annotations at runtime.
from fastapi.responses import JSONResponse

from dashboard import __version__, history
from dashboard import dashboard as console
from dashboard.catalog_contract import (
    CONSUMER_SOURCES,
    DISCOGS_EXCHANGE_PREFIX,
    MUSICBRAINZ_EXCHANGE_PREFIX,
    dead_letter_queue_name,
    entity_types,
    queue_name,
)
from dashboard.config import DashboardConfig
from dashboard.dashboard import DashboardApp
from dashboard.platform_health import GROUP_APPLICATIONS, GROUP_DATA, GROUP_OBSERVABILITY, JobStatus, PlatformService
from dashboard.session_auth import SessionRejected, session_rejected_handler


_CONFIG = DashboardConfig(
    neo4j_host="neo4j://localhost:7687",
    neo4j_username="test",
    neo4j_password="test",
    postgres_host="localhost:5432",
    postgres_username="test",
    postgres_password="test",
    postgres_database="test",
)

_MUSICBRAINZ_SERVICES = {"extractor-musicbrainz", "brainzgraphinator", "brainztableinator"}
_DISCOGS_SERVICES = {"extractor-discogs", "graphinator", "tableinator"}

# Readings are built on each call from `console.*`, never bound at import: a test that reloads
# dashboard.dashboard replaces the model classes the production aggregation validates against.
_QUEUE_READINGS: dict[str, list[tuple[str, int, int, int, float, float]]] = {
    DISCOGS_EXCHANGE_PREFIX: [
        (f"{DISCOGS_EXCHANGE_PREFIX}-graphinator-artists", 10, 5, 2, 0.5, 0.3),
        (f"{DISCOGS_EXCHANGE_PREFIX}-tableinator-artists", 8, 3, 1, 0.4, 0.2),
    ],
    MUSICBRAINZ_EXCHANGE_PREFIX: [
        (f"{MUSICBRAINZ_EXCHANGE_PREFIX}-brainzgraphinator-artists", 5, 2, 1, 0.3, 0.2),
    ],
}


# The demo (``just dev``) reports every queue the matrix lists and every dead-letter queue, built from the
# catalog-events contract's consumers and entities rather than a hand list. Work-queue depths are fixed;
# each DLQ's depth is read from the demo's fake catalog-api, so a purge or replay moves it.
DEMO_DLQ = dead_letter_queue_name("graphinator", "artists")


def _demo_source(prefix: str) -> str:
    return "discogs" if prefix == DISCOGS_EXCHANGE_PREFIX else "musicbrainz"


def _demo_queues(prefix: str, depths: dict[str, int]) -> list[tuple[str, int, int, int, int, float, float]]:
    """Every work queue and DLQ of one pipeline as ``(name, messages, ready, unacked, consumers, rate, ack)``."""
    source = _demo_source(prefix)
    readings = []
    position = 0
    for consumer, info in CONSUMER_SOURCES.items():
        if info["source"] != source:
            continue
        for entity in entity_types(source):
            position += 1
            ready = 2 + (position * 7) % 23
            readings.append((queue_name(consumer, entity), ready + 1, ready, 1, 1, 0.5 + position / 10, 0.4 + position / 10))
            dlq = dead_letter_queue_name(consumer, entity)
            readings.append((dlq, depths.get(dlq, 0), depths.get(dlq, 0), 0, 0, 0.0, 0.0))
    return readings


_HISTORY_POINTS = 12
_HISTORY_QUEUES = (
    (f"{DISCOGS_EXCHANGE_PREFIX}-graphinator-artists", 10.0),
    (f"{DISCOGS_EXCHANGE_PREFIX}-tableinator-artists", 8.0),
    (DEMO_DLQ, 12.0),
)
_HISTORY_TARGETS = (("catalog-api", 1.0, 12.0), ("neo4j", 1.0, 8.0), ("postgresql", 0.995, 5.0))


def _matrix(metric: dict[str, str], start: float, end: float, value: float) -> dict[str, Any]:
    """One range-query series: ``_HISTORY_POINTS`` samples spread over the span, gently varying around ``value``."""
    step = (end - start) / (_HISTORY_POINTS - 1)
    return {"metric": metric, "values": [[start + i * step, str(value * (0.9 + 0.2 * (i % 3) / 2))] for i in range(_HISTORY_POINTS)]}


def fixture_victoria_metrics(request: httpx.Request) -> httpx.Response:
    """A small, fixed VictoriaMetrics: the answers ``dashboard.history`` needs to draw Queue Trends and System Health.

    It answers the same two routes the console runs PromQL against (``/api/v1/query_range`` and ``/api/v1/query``)
    with the fields the real queries select; it is chosen by the query text, so a reshaped query fails loudly here
    instead of drawing an empty chart.
    """
    params = request.url.params
    query = params.get("query", "")
    result: list[dict[str, Any]] | None = None
    if request.url.path == "/api/v1/query_range":
        start, end = float(params["start"]), float(params["end"])
        queue_fields = {
            "rabbitmq_queue_messages_ready{": 0.6,
            "rabbitmq_queue_messages_unacked{": 0.2,
            "rabbitmq_queue_messages{": 1.0,
            "rabbitmq_queue_consumers{": 0.1,
            "rabbitmq_detailed_queue_exchange_messages_published_total{": 0.05,
            "rabbitmq_detailed_queue_messages_acked_total{": 0.04,
        }
        scale = next((factor for needle, factor in queue_fields.items() if needle in query), None)
        if scale is not None:
            floor = 1.0 if "consumers" in query else 0.0
            result = [_matrix({"queue": name}, start, end, max(base * scale, floor)) for name, base in _HISTORY_QUEUES]
        elif "histogram_quantile" in query:
            quantile = 0.5 if "(0.5," in query else 0.95 if "(0.95," in query else 0.99
            result = [_matrix({}, start, end, 20.0 * quantile + 10)]
        elif query.startswith("sum by (target) (increase"):
            result = [_matrix({"target": name}, start, end, availability) for name, availability, _ms in _HISTORY_TARGETS]
        elif query.startswith("1000 * sum by (target)"):
            result = [_matrix({"target": name}, start, end, ms / 1000) for name, _availability, ms in _HISTORY_TARGETS]
    elif request.url.path == "/api/v1/query":
        now = float(params.get("time", "0"))
        labels = {"service_name": "catalog-api", "http_route": "/api/admin/storage"}
        value = (
            240.0
            if query.startswith("topk")
            else 6.0
            if "5.." in query
            else (35.0 if "(0.99" in query else 18.0)
            if "histogram_quantile" in query
            else None
        )
        if value is not None:
            result = [{"metric": labels, "value": [now, str(value)]}]
    if result is None:
        # A query the history module starts sending that no branch above answers: say so instead of drawing an empty chart.
        return httpx.Response(
            400, json={"status": "error", "error": "the fixture store has no answer for this query", "query": query, "path": request.url.path}
        )
    return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})


class MockDashboardApp(DashboardApp):
    """The real dashboard aggregation and broadcast loop over fixed collector readings."""

    def __init__(self, include_musicbrainz: bool = True, parked_marker: bool = False, include_discogs: bool = True, demo: bool = False) -> None:
        """Initialise without reading datastore configuration from the environment.

        ``include_musicbrainz`` / ``include_discogs`` False: none of that pipeline's services answers, so it is down.

        ``parked_marker`` is the end of a load: both Discogs consumers of ``artists`` are cancelled with
        the terminal marker queued. Graphinator lists the type in ``awaiting_extraction_complete``;
        Tableinator is a service version that does not report the field. The expected-wait bound is the
        production one; the wait lapses when a test calls ``age_awaiting_marker``, never with elapsed time.
        """
        with patch("dashboard.dashboard.get_config", return_value=_CONFIG):
            super().__init__()
        self.include_musicbrainz = include_musicbrainz
        self.include_discogs = include_discogs
        self.parked_marker = parked_marker
        self.demo = demo

    def age_awaiting_marker(self) -> int:
        """Move every expected wait's start back by the bound, so the next reading finds it lapsed.

        The wait clock starts at the first reading the detector sees, which is when this app starts, not
        when a browser reads it; a test that raced that clock failed on slow runners. Ageing the wait
        replaces elapsed time: before the call the wait is quiet however slow the browser was, after it
        the next reading is past the bound. Returns how many waits were aged.
        """
        shift = timedelta(seconds=self.events.awaiting_marker_seconds)
        waits = self.events._awaiting_since  # the detector's own clock, moved by the test control
        for key, since in waits.items():
            waits[key] = since - shift
        return len(waits)

    async def startup(self) -> None:
        """Take the first reading, then run the real collection loop; no datastore clients are opened.

        The first reading is in place (and is the event baseline) before the app serves a request, so a
        request or a seeded event cannot race the loop's first poll, which waits one interval.
        """
        self.publish(await self.collect_all_metrics())
        self.update_task = asyncio.create_task(self._loop_after_first_interval())

    async def _loop_after_first_interval(self) -> None:
        await asyncio.sleep(2)
        await self.collect_metrics_loop()

    async def shutdown(self) -> None:
        """Stop the loop and close any live sockets."""
        if self.update_task:
            self.update_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.update_task
        await self.websockets.close_all()

    async def get_service_statuses(self, service_configs: list[tuple[str, str]]) -> list[console.ServiceStatus]:
        """Every service of a deployed pipeline is healthy; none of an undeployed pipeline's services answers."""
        statuses = []
        for name, _url in service_configs:
            deployed = (self.include_musicbrainz or name not in _MUSICBRAINZ_SERVICES) and (self.include_discogs or name not in _DISCOGS_SERVICES)
            statuses.append(
                console.ServiceStatus(
                    name=name,
                    status="healthy" if deployed else "unknown",
                    last_seen=datetime(2024, 1, 1, tzinfo=UTC) if deployed else None,
                    current_task=None,
                    progress=None,
                    error=None if deployed else "not deployed",
                    awaiting_extraction_complete=["artists"] if self.parked_marker and name == "graphinator" else None,
                    extraction_progress=self._demo_extraction_progress(name),
                )
            )
        return statuses

    def _demo_extraction_progress(self, service: str) -> dict[str, int] | None:
        """The demo's extractors report per-type counts and their total, so the matrix's Total records reads a number."""
        if not self.demo or service not in {"extractor-discogs", "extractor-musicbrainz"}:
            return None
        counts = {entity: 1000 * (position + 1) for position, entity in enumerate(entity_types(service.removeprefix("extractor-")))}
        return {**counts, "total": sum(counts.values())}

    async def get_queue_info(self, prefix: str) -> list[console.QueueInfo] | None:
        """Fixed queue readings for the pipeline behind ``prefix``; the demo's dead-letter depths come from its fake catalog-api."""
        if self.demo:
            depths = await self._read_demo_dlq_depths()
            if depths is None:
                return None
            return [
                console.QueueInfo(
                    name=name,
                    messages=messages,
                    messages_ready=ready,
                    messages_unacknowledged=unacked,
                    consumers=consumers,
                    message_rate=rate,
                    ack_rate=ack,
                )
                for name, messages, ready, unacked, consumers, rate, ack in _demo_queues(prefix, depths)
            ]
        return [
            console.QueueInfo(
                name=name,
                messages=messages,
                messages_ready=ready,
                messages_unacknowledged=unacked,
                consumers=0 if self.parked_marker and name.endswith("-artists") and prefix == DISCOGS_EXCHANGE_PREFIX else 1,
                message_rate=rate,
                ack_rate=ack,
            )
            for name, messages, ready, unacked, rate, ack in _QUEUE_READINGS.get(prefix, [])
        ]

    async def _read_demo_dlq_depths(self) -> dict[str, int] | None:
        """How many messages each DLQ holds, asked of the fake catalog-api in place of a broker; None when it does not answer."""
        url = f"http://{os.environ.get('API_HOST', '127.0.0.1')}:{os.environ.get('API_PORT', '8004')}/__fake__/dlq-depths"
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                return {str(name): int(count) for name, count in response.json().items()}
        except httpx.HTTPError, ValueError:
            return None

    async def get_platform_health(self) -> list[PlatformService]:
        """One healthy service per group; nothing is probed."""
        seen = datetime(2024, 1, 1, tzinfo=UTC)
        return [
            PlatformService(name=name, group=group, status="healthy", last_seen=seen, error=None)
            for name, group in (("catalog-api", GROUP_APPLICATIONS), ("valkey", GROUP_DATA), ("grafana", GROUP_OBSERVABILITY))
        ]

    async def get_job_status(self) -> list[JobStatus]:
        """Jobs without a readable record."""
        return [JobStatus(name="schema-init", monitored=False, detail="not monitored here")]

    async def read_postgres(self) -> console.DatabaseInfo:
        """A fixed, healthy PostgreSQL reading."""
        return console.DatabaseInfo(name="PostgreSQL", status="healthy", connection_count=5, size="100.5 MB", error=None)

    async def read_neo4j(self) -> console.DatabaseInfo | None:
        """A fixed, healthy Neo4j reading."""
        return console.DatabaseInfo(name="Neo4j", status="healthy", connection_count=None, size="1,000 nodes, 5,000 relationships", error=None)


def _lifespan(
    include_musicbrainz: bool, parked_marker: bool = False, include_discogs: bool = True, demo: bool = False
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        previous = console.dashboard
        console.dashboard = MockDashboardApp(
            include_musicbrainz=include_musicbrainz, parked_marker=parked_marker, include_discogs=include_discogs, demo=demo
        )
        # History answers from a small fixed store, unless a test already installed its own.
        own_history = history._transport is None
        if own_history:
            history._transport = httpx.MockTransport(fixture_victoria_metrics)
        await console.dashboard.startup()
        await console.session_gate.start()
        try:
            yield
        finally:
            if own_history:
                history._transport = None
            await console.session_gate.aclose()
            await console.dashboard.shutdown()
            console.dashboard = previous

    return lifespan


def create_test_app(include_musicbrainz: bool = True, parked_marker: bool = False, include_discogs: bool = True, demo: bool = False) -> FastAPI:
    """Create the console app with the production routes and a fixed metrics source."""
    app = console.ConsoleApp(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        title="GrooveMap Operations Console",
        version=__version__,
        default_response_class=JSONResponse,
        lifespan=_lifespan(include_musicbrainz, parked_marker, include_discogs, demo),
    )
    app.add_exception_handler(SessionRejected, session_rejected_handler)

    if parked_marker:
        # Only the parked-marker app has a control, so the default app still serves exactly the production
        # routes. Registered before them: their static catch-all would otherwise answer this path.
        @app.post("/__fake__/age-awaiting-marker")
        async def age_awaiting_marker() -> dict[str, int]:
            return {"aged": console.dashboard.age_awaiting_marker()}  # type: ignore[attr-defined]

    app.router.routes.extend(console.app.router.routes)

    return app


def create_test_app_with_musicbrainz() -> FastAPI:
    """Create the console test app with the MusicBrainz pipeline deployed."""
    return create_test_app(include_musicbrainz=True)


def create_test_app_without_musicbrainz() -> FastAPI:
    """Create the console test app with no MusicBrainz service answering: its pipeline is down."""
    return create_test_app(include_musicbrainz=False)


def create_test_app_with_both_pipelines_down() -> FastAPI:
    """Create the console test app with no service of either pipeline answering: both pipelines are down."""
    return create_test_app(include_musicbrainz=False, include_discogs=False)


def create_test_app_with_parked_marker() -> FastAPI:
    """Create the console test app at the end of a load: ``artists`` consumers cancelled, marker queued."""
    return create_test_app(parked_marker=True)


def create_demo_app() -> FastAPI:
    """The app ``just dev`` serves: the suite's readings plus every matrix queue and one dead-letter queue with messages."""
    return create_test_app(demo=True)
