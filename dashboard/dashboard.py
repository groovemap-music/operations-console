#!/usr/bin/env python3
"""Operations console for monitoring GrooveMap components."""

import asyncio
import contextlib
import logging
import os
import re
import time
from collections.abc import AsyncGenerator  # noqa: TC003  # FastAPI resolves lifespan annotations at runtime.
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import meteorjson as orjson
import uvicorn
from common import (
    AsyncResilientNeo4jDriver,
    AsyncResilientPostgreSQL,
    instrument_fastapi_app,
    instrument_httpx,
    neo4j_security_kwargs,
    parse_postgres_host_port,
    setup_logging,
    setup_telemetry,
    shutdown_telemetry,
    start_event_loop_monitor,
)
from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.datastructures import MutableHeaders

from dashboard import SERVICE_NAME, __version__
from dashboard import telemetry as console_telemetry
from dashboard.admin_proxy import configure as configure_admin_proxy
from dashboard.admin_proxy import public_router as admin_public_router
from dashboard.admin_proxy import router as admin_router
from dashboard.catalog_contract import DISCOGS_EXCHANGE_PREFIX, MUSICBRAINZ_EXCHANGE_PREFIX
from dashboard.config import get_config, listen_address
from dashboard.datastore_errors import NO_ANSWER, classify_datastore_error, loggable_detail
from dashboard.deep_links import router as deep_links_router
from dashboard.events import EventDetector
from dashboard.grafana_alerts import router as grafana_alerts_router
from dashboard.history import router as history_router
from dashboard.outage_log import OutageLog, install_repeat_filter
from dashboard.platform_health import (
    JOB_CACHE_SECONDS,
    LAST_EMBEDDINGS_LOAD_SQL,
    PROBE_TIMEOUT_SECONDS,
    JobStatus,
    PlatformService,
    build_probes,
    datastore_services,
    embeddings_job,
    embeddings_silent,
    embeddings_unreadable,
    plain_cause,
    poll_platform,
    unmonitored_jobs,
)
from dashboard.progress import configure as configure_progress
from dashboard.progress import router as progress_router
from dashboard.queue_metrics import RateTracker, parse_queue_samples, scrape_params
from dashboard.readings import Reading, read_until
from dashboard.session_auth import (
    WS_CLOSE_POLICY_VIOLATION,
    WS_CLOSE_UNAUTHENTICATED,
    WS_CLOSE_UNAVAILABLE,
    WS_TICKET_SCOPE_KEY,
    AdminSession,
    SessionRejected,
    cache_seconds_from_env,
    cookie_secure_from_env,
    grace_seconds_from_env,
    install_ticket_redaction,
    origin_matches_host,
    request_authorization,
    require_console_request,
    require_session,
    session_cookie,
    session_rejected_handler,
    take_ws_ticket,
)
from dashboard.session_auth import gate as session_gate
from dashboard.topology import build_topology


# Suppress per-request httpx INFO logs (health checks every 2s are too noisy)
logging.getLogger("httpx").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

SOURCE_REPOSITORY = "https://github.com/groovemap-music/operations-console"


def source_url(revision: str | None) -> str:
    """Return corresponding source when given an exact Git commit."""
    if revision is not None and re.fullmatch(r"[0-9a-f]{40}", revision):
        return f"{SOURCE_REPOSITORY}/tree/{revision}"
    return SOURCE_REPOSITORY


SOURCE_URL = source_url(os.environ.get("GROOVEMAP_SOURCE_REVISION"))

STARTUP_BANNER = r"""
                         GrooveMap operations-console
                        _   _                                     _
 ___ _ __  ___ _ _ __ _| |_(_)___ _ _  ______ __ ___ _ _  ___ ___| |___
/ _ \ '_ \/ -_) '_/ _` |  _| / _ \ ' \(_-<___/ _/ _ \ ' \(_-</ _ \ / -_)
\___/ .__/\___|_| \__,_|\__|_\___/_||_/__/   \__\___/_||_/__/\___/_\___|
    |_|
""".strip("\n")

# CORS origins configurable via environment variable (comma-separated list)
_cors_origins_raw = os.environ.get("CORS_ORIGINS", "")
_cors_origins = [o.strip() for o in _cors_origins_raw.split(",") if o.strip()] if _cors_origins_raw else None


# Per-client cap on how long broadcast_metrics waits on a single websocket.send_text().
# send_text applies TCP backpressure and can block indefinitely for a stalled client
# (sleeping laptop, zero-window peer); this bounds the blast radius to that one client.
_WS_SEND_TIMEOUT_SECONDS = 5.0

# How often an open WebSocket re-validates the session it was opened with. Matches the
# session cache's 30-second ceiling, so a revoked session loses its live feed within about a
# minute even when no browser tab is left polling to notice.
_WS_SESSION_RECHECK_SECONDS = 30.0

# A state-changing request must come from the console's own pages, never a cross-site form; the
# check runs first, so a forged request costs no catalog-api call. Safe methods skip it.
_CONSOLE_REQUEST = [Depends(require_console_request)]
# Every route that returns pipeline, queue, or datastore data requires a live admin session.
_SESSION_REQUIRED = [*_CONSOLE_REQUEST, Depends(require_session)]


class ServiceStatus(BaseModel):
    """Model for service status information."""

    name: str
    status: str  # healthy, unhealthy, unknown, starting, extracting
    last_seen: datetime | None
    current_task: str | None
    progress: float | None  # 0.0 to 1.0
    error: str | None
    extraction_progress: dict[str, int] | None = None  # extractor only: per-type counts + total
    last_extraction_time: dict[str, float | None] | None = None  # extractor only: seconds since last activity
    # Loaders and enrichers only: types whose consumer is cancelled until their extraction_complete
    # arrives. None means the service does not report the field, which is not an empty list.
    awaiting_extraction_complete: list[str] | None = None


class QueueCondition(BaseModel):
    """A work queue's standing problem, decided by the server's EventDetector."""

    kind: str  # "no-consumer", "stalled", or "awaiting-marker" (an expected wait, not a fault)
    label: str  # what the matrix and the attention bar print, e.g. "STALLED · no acks 2m"


class QueueInfo(BaseModel):
    """Model for RabbitMQ queue information.

    The rates are computed from counter deltas between polls; a queue with no computable rate
    (first sample, counter reset, missed poll) reports None; 0.0 is a computed zero.
    """

    name: str
    messages: int
    messages_ready: int
    messages_unacknowledged: int
    consumers: int
    message_rate: float | None  # messages per second; None when not computable this interval
    ack_rate: float | None  # acknowledgments per second; None when not computable this interval
    condition: QueueCondition | None = None  # set by EventDetector.observe for a work queue that is stalled or has no consumer


class DatabaseInfo(BaseModel):
    """One datastore's reading.

    A datastore that has not answered the console's read for longer than its deadline is
    ``unhealthy`` with ``no_answer_seconds`` set, and keeps the figures of its last answer, read at
    ``answered_at``. A fresh reading has ``no_answer_seconds`` None.
    """

    name: str
    status: str
    # None when the datastore was not measured: it did not answer, or it does not report the figure
    # (Neo4j). Never a stand-in 0 or 1, which would read as a real count.
    connection_count: int | None
    size: str | None
    error: str | None
    answered_at: datetime | None = None  # when the figures were read; None when the datastore never answered
    no_answer_seconds: float | None = None  # how long the datastore has gone without answering; None when it just did


class PipelineMetrics(BaseModel):
    """Metrics for a single data pipeline (Discogs or MusicBrainz)."""

    services: list[ServiceStatus]
    queues: list[QueueInfo]
    queues_available: bool = True  # False when the broker scrape failed; `queues` is then empty, not an idle pipeline
    down: bool = False  # True when no service of the pipeline answered: it is down, not absent


class SystemMetrics(BaseModel):
    """Model for system-wide metrics."""

    pipelines: dict[str, PipelineMetrics]
    databases: list[DatabaseInfo]
    timestamp: datetime
    platform: list[PlatformService] = []  # every long-running service outside the pipelines, in display order
    jobs: list[JobStatus] = []  # one-shot jobs: the last run where a durable record is readable


class WebSocketConnections:
    """Own the synchronized set of dashboard WebSocket connections."""

    def __init__(self) -> None:
        self.connections: set[WebSocket] = set()
        self.lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock:
        if self.lock is None:
            self.lock = asyncio.Lock()
        return self.lock

    async def add(self, websocket: WebSocket) -> None:
        async with self._get_lock():
            self.connections.add(websocket)
            console_telemetry.record_websocket_connection_delta(1)

    async def discard(self, websocket: WebSocket) -> None:
        async with self._get_lock():
            if websocket in self.connections:
                self.connections.discard(websocket)
                console_telemetry.record_websocket_connection_delta(-1)

    async def close_all(self) -> None:
        async with self._get_lock():
            targets = list(self.connections)
            self.connections.clear()
            console_telemetry.record_websocket_connection_delta(-len(targets))
        for websocket in targets:
            with contextlib.suppress(Exception):
                await websocket.close()

    async def broadcast(self, message: str) -> None:
        if not self.connections:
            return

        async with self._get_lock():
            targets = list(self.connections)

        async def send(websocket: WebSocket) -> WebSocket | None:
            try:
                await asyncio.wait_for(websocket.send_text(message), timeout=_WS_SEND_TIMEOUT_SECONDS)
            except Exception:
                return websocket
            return None

        results = await asyncio.gather(*(send(websocket) for websocket in targets))
        disconnected = {websocket for websocket in results if websocket is not None}
        if not disconnected:
            return

        async with self._get_lock():
            self.connections -= disconnected
            console_telemetry.record_websocket_connection_delta(-len(disconnected))

        for websocket in disconnected:
            with contextlib.suppress(Exception):
                await websocket.close(code=1011)


# Queue prefixes are ALWAYS env-derived by the generated catalog contract, exactly like
# the extractor and all four consumers.
# Hardcoding the defaults here made the dashboard the only component that ignored a
# prefix override: the queue-name filter matched nothing, and get_queue_info logs
# nothing on a zero-match 200, so both pipeline panes silently showed an empty,
# healthy-looking pipeline while queues backed up (retained queue-prefix regression).
# Health ports are role-based and identical across sources: the producer on 8000, the graph
# enricher (neo4j consumer) on 8001, the SQL loader (postgresql consumer) on 8002. Deriving
# each service's URL from its role keeps the two sources from drifting apart again.
PRODUCER_HEALTH_PORT = 8000
CONSUMER_HEALTH_PORTS: dict[str, int] = {"neo4j": 8001, "postgresql": 8002}


def _health_url(service: str, port: int) -> str:
    return f"http://{service}:{port}/health"


def _pipeline_config(label: str, producer: str, consumers: list[dict], queue_prefix: str, entity_types: list[str]) -> dict:
    return {
        "label": label,
        "producer": producer,
        "consumers": consumers,
        "services": [
            (producer, _health_url(producer, PRODUCER_HEALTH_PORT)),
            *((c["name"], _health_url(c["name"], CONSUMER_HEALTH_PORTS[c["datastore"]])) for c in consumers),
        ],
        "queue_prefix": queue_prefix,
        "entity_types": entity_types,
    }


PIPELINE_CONFIGS: dict[str, dict] = {
    "discogs": _pipeline_config(
        "Discogs",
        "extractor-discogs",
        [{"name": "graphinator", "datastore": "neo4j"}, {"name": "tableinator", "datastore": "postgresql"}],
        DISCOGS_EXCHANGE_PREFIX,
        ["masters", "releases", "artists", "labels"],
    ),
    "musicbrainz": _pipeline_config(
        "MusicBrainz",
        "extractor-musicbrainz",
        [{"name": "brainzgraphinator", "datastore": "neo4j"}, {"name": "brainztableinator", "datastore": "postgresql"}],
        MUSICBRAINZ_EXCHANGE_PREFIX,
        ["release-groups", "releases", "artists", "labels"],
    ),
}


# Cadence of the background collection loop. With a viewer (an open WebSocket, or a recent HTTP read of
# the snapshot) it stays at the two-second live rate. With nobody watching, nothing consumes the readings
# but the event backlog, so it drops to the idle rate; a viewer arriving ends the wait within one active tick.
ACTIVE_POLL_SECONDS = 2.0
IDLE_POLL_SECONDS = 30.0
# How long an HTTP read of the snapshot keeps the loop at the active rate.
VIEWER_GRACE_SECONDS = 30.0
# Timeout of the one long-lived client shared by the service and RabbitMQ polls.
HTTP_TIMEOUT_SECONDS = 5.0
# Each source's own deadline, as a whole: a service or broker poll that has not answered by then is
# reported as not answering, and a datastore read past it is published as "no answer for N s" with
# its last figures carried forward. The same bound as the platform probes.
COLLECTOR_TIMEOUT_SECONDS = PROBE_TIMEOUT_SECONDS
# /health reports the console unhealthy (HTTP 503, which fails the container healthcheck) when no
# collection cycle has completed for this long. Two idle intervals: an idle console with no viewer
# still completes a cycle every IDLE_POLL_SECONDS.
HEALTH_STALE_SECONDS = 2 * IDLE_POLL_SECONDS


def _topology_pipelines() -> list[dict[str, Any]]:
    pipelines: list[dict[str, Any]] = build_topology(PIPELINE_CONFIGS)["pipelines"]
    return pipelines


def _sample_time() -> float:
    """When a queue sample was taken, in monotonic seconds: the clock the rates are computed against."""
    return time.monotonic()


def _reported_status(data: dict[str, Any]) -> tuple[str, str | None]:
    """The status a health answer reports, and the error to show beside it.

    A 200 is only proof the service answered, not that it is healthy: an answer with no status, or
    one that is not a string, is ``unknown``.
    """
    status = data.get("status")
    if isinstance(status, str) and status:
        return status, None
    return "unknown", "health answer has no status"


def _database_size(raw_bytes: int | None) -> str | None:
    """PostgreSQL's size as "2.00 GB" or "100 MB"; None when it was not measured."""
    if raw_bytes is None:
        return None
    return f"{raw_bytes / 1024**3:,.2f} GB" if raw_bytes >= 1024**3 else f"{raw_bytes / 1024**2:,.0f} MB"


def _type_list(value: Any) -> list[str] | None:
    """A service's list of type names, or None when it is absent or not a list of strings."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return None


class DashboardApp:
    """Main dashboard application."""

    def __init__(self) -> None:
        """Initialize the dashboard application."""
        self.config = get_config()
        self.websockets = WebSocketConnections()
        self.latest_metrics: SystemMetrics | None = None
        self._rate_trackers: dict[str, RateTracker] = {}
        self.events = EventDetector(
            dead_letter_queues=frozenset(queue for pipeline in _topology_pipelines() for queue in pipeline["dead_letter_queues"]),
            work_queues=frozenset(
                queue["name"] for pipeline in _topology_pipelines() for consumer in pipeline["consumers"] for queue in consumer["queues"]
            ),
            queue_owners={
                queue["name"]: (consumer["name"], queue["entity"])
                for pipeline in _topology_pipelines()
                for consumer in pipeline["consumers"]
                for queue in consumer["queues"]
            },
        )
        self.neo4j_driver: AsyncResilientNeo4jDriver | None = None
        self.postgres_conn: AsyncResilientPostgreSQL | None = None
        # Datastores whose last read succeeded: "connected" is logged on the transition, not per poll.
        self._connected: set[str] = set()
        # A failing dependency is logged when it starts, changes cause, recovers, and as a counted reminder.
        self._outages = OutageLog(logger)
        install_repeat_filter(prefix="common")
        self.update_task: asyncio.Task | None = None
        # One PostgreSQL connection serves both the datastore reading and the embeddings record.
        self._postgres_lock: asyncio.Lock | None = None
        self._job_cache: tuple[float, list[JobStatus]] | None = None
        self._http: httpx.AsyncClient | None = None
        self._last_snapshot_read = float("-inf")
        self.started_at = time.monotonic()
        self.published_at: float | None = None
        # Every source of the snapshot, read in the background (see dashboard.readings).
        self._pipeline_readings = {name: Reading(f"pipeline:{name}", self._pipeline_reader(name)) for name in PIPELINE_CONFIGS}
        # Each reads through the method at call time, so a subclass or a patched method is what runs.
        self._platform_reading: Reading[list[PlatformService]] = Reading("platform", lambda: self.get_platform_health())
        self._postgres_reading: Reading[DatabaseInfo] = Reading("postgres", lambda: self.read_postgres())
        self._neo4j_reading: Reading[DatabaseInfo | None] = Reading("neo4j", lambda: self.read_neo4j())
        self._jobs_reading: Reading[list[JobStatus]] = Reading("jobs", lambda: self.get_job_status())

    @property
    def websocket_connections(self) -> set[WebSocket]:
        """Compatibility view of the connection set owned by ``websockets``."""
        return self.websockets.connections

    @websocket_connections.setter
    def websocket_connections(self, connections: set[WebSocket]) -> None:
        self.websockets.connections = connections

    @property
    def _ws_lock(self) -> asyncio.Lock | None:
        return self.websockets.lock

    @_ws_lock.setter
    def _ws_lock(self, lock: asyncio.Lock | None) -> None:
        self.websockets.lock = lock

    @property
    def http(self) -> httpx.AsyncClient:
        """The one long-lived client for every poll, so connections are reused instead of rebuilt each cycle."""
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)
        return self._http

    def note_snapshot_read(self) -> None:
        """Record that an HTTP client just read the snapshot, so the loop stays live for a while."""
        self._last_snapshot_read = time.monotonic()

    def has_viewers(self) -> bool:
        """Whether anyone is watching: an open WebSocket, or an HTTP read of the snapshot within the grace window."""
        return bool(self.websocket_connections) or time.monotonic() - self._last_snapshot_read < VIEWER_GRACE_SECONDS

    async def _wait_for_next_cycle(self, elapsed: float = 0.0) -> None:
        """Sleep until the next collection: one active tick with viewers, else the idle interval cut short by a viewer.

        ``elapsed`` is how long the cycle just published took; the first tick is shortened by it, so
        with a viewer a snapshot is published every ACTIVE_POLL_SECONDS from the start of the last.
        """
        waited = 0.0
        tick = max(ACTIVE_POLL_SECONDS - elapsed, 0.0)
        while True:
            await asyncio.sleep(tick)
            waited += ACTIVE_POLL_SECONDS
            tick = ACTIVE_POLL_SECONDS
            if self.has_viewers() or waited >= IDLE_POLL_SECONDS:
                return

    def last_cycle_age(self) -> float:
        """Seconds since the last snapshot was published, or since startup when none has been yet."""
        return time.monotonic() - (self.published_at if self.published_at is not None else self.started_at)

    def publish(self, metrics: SystemMetrics) -> list[dict[str, Any]]:
        """Make ``metrics`` the snapshot every reader sees, and return the events it raises."""
        # Observing first, so the readings carry the queue conditions the detector decides.
        events = self.events.observe(metrics)
        self.latest_metrics = metrics
        self.published_at = time.monotonic()
        return events

    def _note_reachable(self, datastore: str, reachable: bool) -> None:
        """Log "connected" on the first successful read of ``datastore``, and again after a recovery."""
        if not reachable:
            self._connected.discard(datastore)
        elif datastore not in self._connected:
            self._outages.recovered(datastore)
            self._connected.add(datastore)
            logger.info("Connected to %s", datastore)

    async def startup(self) -> None:
        """Initialize connections on startup."""
        try:
            self.neo4j_driver = AsyncResilientNeo4jDriver(
                uri=self.config.neo4j_host,
                auth=(self.config.neo4j_username, self.config.neo4j_password),
                max_retries=5,
                **neo4j_security_kwargs(),
            )
            logger.info("🔗 Neo4j client created (not yet connected)")

            console_telemetry.register_neo4j_gauges(self.neo4j_driver)

            host, port = parse_postgres_host_port(self.config.postgres_host)

            self.postgres_conn = AsyncResilientPostgreSQL(
                connection_params={
                    "host": host,
                    "port": port,
                    "dbname": self.config.postgres_database,
                    "user": self.config.postgres_username,
                    "password": self.config.postgres_password,
                },
                max_retries=5,
            )
            logger.info("🐘 PostgreSQL client created (not yet connected)")

            self.update_task = asyncio.create_task(self.collect_metrics_loop())
            logger.info("📊 Started metrics collection")

        except Exception as e:
            logger.error(f"❌ Startup error: {e}")
            raise

    async def shutdown(self) -> None:
        """Clean up connections on shutdown."""
        try:
            if self.update_task:
                self.update_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.update_task

            for reading in self._readings():
                await reading.close()

            if self._http is not None:
                await self._http.aclose()
                self._http = None

            if self.neo4j_driver:
                console_telemetry.reset_neo4j_gauges()
                await self.neo4j_driver.close()
            if self.postgres_conn:
                await self.postgres_conn.close()

            await self.websockets.close_all()

            logger.info("✅ Shutdown complete")

        except Exception as e:
            logger.error(f"❌ Shutdown error: {e}")

    async def collect_metrics_loop(self) -> None:
        """Continuously collect metrics in the background."""
        cycle_count = 0
        while True:
            loop_start = time.perf_counter()
            try:
                metrics = await self.collect_all_metrics()
                events = self.publish(metrics)
                cycle_count += 1

                # Broadcast to all connected websockets
                await self.broadcast_metrics(metrics)
                await self.broadcast_events(events)

                # Log a summary every 50 cycles (~100s) instead of every request
                if cycle_count % 50 == 0:
                    pipeline_names = list(metrics.pipelines.keys()) if metrics.pipelines else []
                    ws_count = len(self.websocket_connections)
                    logger.info(
                        "📊 Metrics collection summary: cycles=%d, pipelines=%s, websocket_clients=%d",
                        cycle_count,
                        pipeline_names,
                        ws_count,
                    )

                console_telemetry.record_poll_duration(
                    console_telemetry.POLL_TARGET_LOOP, console_telemetry.POLL_OUTCOME_SUCCESS, time.perf_counter() - loop_start
                )

                await self._wait_for_next_cycle(time.perf_counter() - loop_start)

            except asyncio.CancelledError:
                break
            except Exception as e:
                console_telemetry.record_poll_duration(
                    console_telemetry.POLL_TARGET_LOOP, console_telemetry.POLL_OUTCOME_FAILURE, time.perf_counter() - loop_start
                )
                logger.error(f"❌ Error collecting metrics: {e}")
                await asyncio.sleep(5)

    def _readings(self) -> list[Reading[Any]]:
        return [*self._pipeline_readings.values(), self._platform_reading, self._postgres_reading, self._neo4j_reading, self._jobs_reading]

    def _pipeline_reader(self, name: str) -> Any:
        async def read() -> PipelineMetrics:
            return await self._collect_pipeline(PIPELINE_CONFIGS[name])

        return read

    async def collect_all_metrics(self) -> SystemMetrics:
        """Collect all system metrics: the pipelines, the platform services, the datastores, and the jobs.

        Every source is read at once, in the background, and the snapshot is assembled by the end
        of the live tick (``ACTIVE_POLL_SECONDS``) whatever any source does. A source that has not
        answered by then is published with its last answer; one that has never answered is waited
        for up to its own deadline (``COLLECTOR_TIMEOUT_SECONDS``), after which a datastore is
        reported as not answering. A pipeline none of whose services answered is still reported,
        marked ``down``: it is down, not absent.
        """
        readings = self._readings()
        await read_until(readings, time.monotonic() + ACTIVE_POLL_SECONDS)
        # A source that has never answered is waited for until its own deadline, once: after that
        # it is reported as not answering, and later cycles keep the live tick.
        first = {reading: COLLECTOR_TIMEOUT_SECONDS - reading.silent_for() for reading in readings if not reading.answered}
        first = {reading: left for reading, left in first.items() if left > 0}
        if first:
            await read_until(first, time.monotonic() + max(first.values()))

        databases = [
            database
            for database in (self._datastore_of(self._postgres_reading, "PostgreSQL"), self._datastore_of(self._neo4j_reading, "Neo4j"))
            if database is not None
        ]
        platform = self._platform_reading.value or []
        pipelines = {name: self._pipeline_of(reading, PIPELINE_CONFIGS[name]) for name, reading in self._pipeline_readings.items()}
        return SystemMetrics(
            pipelines=pipelines,
            databases=databases,
            timestamp=datetime.now(UTC),
            platform=[*self._platform_with_datastores(platform, databases)],
            jobs=self._jobs_of(self._jobs_reading),
        )

    def _datastore_of(self, reading: Reading[Any], name: str) -> DatabaseInfo | None:
        """A datastore's reading: its last answer, or, past its deadline without one, "no answer for N s".

        The figures of the last answer are carried forward, so the board keeps the size it last
        read, but the status is not: a datastore that does not answer is not healthy.
        """
        silent = reading.silent_for()
        last: DatabaseInfo | None = reading.value
        if reading.answered and silent < COLLECTOR_TIMEOUT_SECONDS:
            if last is not None and last.status == "healthy":
                self._outages.recovered(last.name)
            return last
        if reading.answered and last is None:
            return None  # the source reports no such datastore (Neo4j without a driver)
        healthy = last is not None and last.status == "healthy"
        cause = last.error if last is not None and not healthy and last.error else NO_ANSWER
        # A frozen datastore ends no read with an error, so its state change is logged here, once.
        self._outages.failed(last.name if last is not None else name, cause)
        return DatabaseInfo(
            name=last.name if last is not None else name,
            status="unhealthy",
            connection_count=last.connection_count if last is not None and healthy else None,
            size=last.size if last is not None and healthy else None,
            # Steady: the cause a read last ended with stands until the datastore answers or a read ends with
            # another; only a datastore with no known failure "did not answer". The seconds are in no_answer_seconds.
            error=cause,
            answered_at=last.answered_at if last is not None else None,
            no_answer_seconds=round(silent, 1),
        )

    @staticmethod
    def _pipeline_of(reading: Reading[PipelineMetrics], config: dict) -> PipelineMetrics:
        """A pipeline's last answer; one that has never answered is down, with every service not answering.

        Every configured pipeline is in the snapshot, so no route reports a pipeline as absent
        because its reading has not come back yet.
        """
        if reading.value is not None:
            return reading.value
        error = f"no answer for {reading.silent_for():.0f} s"
        return PipelineMetrics(
            services=[
                ServiceStatus(name=name, status="unknown", last_seen=None, current_task=None, progress=None, error=error)
                for name, _url in config["services"]
            ],
            queues=[],
            queues_available=False,
            down=True,
        )

    @staticmethod
    def _jobs_of(reading: Reading[list[JobStatus]]) -> list[JobStatus]:
        """The jobs' last answer; before the first, the embeddings record as not answering yet."""
        if reading.answered and reading.value is not None:
            return reading.value
        return [*unmonitored_jobs(), embeddings_silent(reading.silent_for())]

    async def _collect_pipeline(self, config: dict) -> PipelineMetrics:
        services, queues = await asyncio.gather(self.get_service_statuses(config["services"]), self.get_queue_info(config["queue_prefix"]))
        return PipelineMetrics(
            services=services,
            queues=queues or [],
            queues_available=queues is not None,
            # Down means no service answered: one that answered without a status is unknown, but it was seen.
            down=all(service.status == "unknown" and service.last_seen is None for service in services),
        )

    @staticmethod
    def _platform_with_datastores(probed: list[PlatformService], databases: list[DatabaseInfo]) -> list[PlatformService]:
        """The probed services, with the datastores the console is connected to placed first in the Data group."""
        stores = datastore_services(databases)
        first_data = next((index for index, service in enumerate(probed) if service.group == "data"), len(probed))
        return [*probed[:first_data], *stores, *probed[first_data:]]

    async def get_platform_health(self) -> list[PlatformService]:
        """Check every long-running platform service at once."""
        return await poll_platform(build_probes(self.config.rabbitmq_prometheus_url), client=self.http)

    async def get_job_status(self) -> list[JobStatus]:
        """One-shot jobs: the last embeddings load from its durable record, the rest as not monitored.

        Reused for ``JOB_CACHE_SECONDS``: the embeddings run is monthly.
        """
        now = time.monotonic()
        if self._job_cache is not None and now - self._job_cache[0] < JOB_CACHE_SECONDS:
            return self._job_cache[1]
        jobs = [*unmonitored_jobs(), await self._embeddings_job()]
        self._job_cache = (now, jobs)
        return jobs

    def _postgres(self) -> asyncio.Lock:
        if self._postgres_lock is None:
            self._postgres_lock = asyncio.Lock()
        return self._postgres_lock

    async def _embeddings_job(self) -> JobStatus:
        try:
            if self.postgres_conn is None:
                return embeddings_unreadable(None)
            async with self._postgres():
                conn = await self.postgres_conn.get_connection()
                async with conn.cursor() as cur:
                    await cur.execute(LAST_EMBEDDINGS_LOAD_SQL)
                    row = await cur.fetchone()
            self._outages.recovered("Embeddings load record")
            return embeddings_job(tuple(row) if row else None)
        except Exception as error:
            # The job is monitored; its record cannot be read right now: PostgreSQL did not answer, or
            # the console's role has no table or grant. The log keeps the driver's text, once per cause.
            reason = embeddings_unreadable(error)
            self._outages.failed("Embeddings load record", reason.detail, loggable_detail(error))
            return reason

    @staticmethod
    async def _poll_service(client: httpx.AsyncClient, name: str, url: str) -> ServiceStatus:
        with console_telemetry.poll_span(name) as poll:
            try:
                response = await asyncio.wait_for(client.get(url), COLLECTOR_TIMEOUT_SECONDS)
                if response.status_code != 200:
                    poll.failed()
                    return ServiceStatus(
                        name=name,
                        status="unhealthy",
                        last_seen=datetime.now(UTC),
                        current_task=None,
                        progress=None,
                        error=f"HTTP {response.status_code}",
                    )

                data = response.json()
                status, error = _reported_status(data)
                return ServiceStatus(
                    name=name,
                    status=status,
                    last_seen=datetime.now(UTC),
                    current_task=data.get("current_task"),
                    progress=data.get("progress"),
                    error=error,
                    extraction_progress=data.get("extraction_progress"),
                    last_extraction_time=data.get("last_extraction_time"),
                    awaiting_extraction_complete=_type_list(data.get("awaiting_extraction_complete")),
                )
            except TimeoutError as error:
                poll.failed(error)
                message = f"no answer within {COLLECTOR_TIMEOUT_SECONDS:g}s"
                return ServiceStatus(name=name, status="unknown", last_seen=None, current_task=None, progress=None, error=message)
            except Exception as error:
                poll.failed(error)
                return ServiceStatus(
                    name=name, status="unknown", last_seen=None, current_task=None, progress=None, error=plain_cause(error) or str(error)
                )

    async def get_service_statuses(self, service_configs: list[tuple[str, str]]) -> list[ServiceStatus]:
        """Poll the services at once through the shared client; the readings keep configuration order."""
        return list(await asyncio.gather(*(self._poll_service(self.http, name, url) for name, url in service_configs)))

    async def get_queue_info(self, prefix: str) -> list[QueueInfo] | None:
        """Read live queue metrics for queues under ``prefix`` from the RabbitMQ Prometheus endpoint.

        Returns None when the scrape fails, so callers report the data as unavailable instead of
        presenting an empty, healthy-looking pipeline.
        """
        with console_telemetry.poll_span(console_telemetry.POLL_TARGET_RABBITMQ) as poll:
            try:
                response = await asyncio.wait_for(
                    self.http.get(f"{self.config.rabbitmq_prometheus_url}/metrics/detailed", params=scrape_params(prefix)),
                    COLLECTOR_TIMEOUT_SECONDS,
                )
                if response.status_code != 200:
                    poll.failed()
                    self._outages.failed("RabbitMQ queue metrics", f"the endpoint returned status {response.status_code}")
                    return None
                samples = parse_queue_samples(response.text)
                self._outages.recovered("RabbitMQ queue metrics")
            except httpx.ConnectError as e:
                poll.failed(e)
                self._outages.failed("RabbitMQ queue metrics", "the endpoint is unreachable")
                return None
            except TimeoutError as e:
                poll.failed(e)
                self._outages.failed("RabbitMQ queue metrics", f"the endpoint gave no answer within {COLLECTOR_TIMEOUT_SECONDS:g}s")
                return None
            except Exception as e:
                poll.failed(e)
                self._outages.failed("RabbitMQ queue metrics", "the read failed", loggable_detail(e))
                return None

        rates = self._rate_trackers.setdefault(prefix, RateTracker()).update(samples, _sample_time())
        return [
            QueueInfo(
                name=queue,
                messages=sample.messages,
                messages_ready=sample.messages_ready,
                messages_unacknowledged=sample.messages_unacknowledged,
                consumers=sample.consumers,
                message_rate=rates[(vhost, queue)][0],
                ack_rate=rates[(vhost, queue)][1],
            )
            for (vhost, queue), sample in sorted(samples.items(), key=lambda item: item[0][1])
        ]

    async def get_database_info(self) -> list[DatabaseInfo]:
        """Read both datastores at once, each on its own; a datastore the console has no client for is left out."""
        postgres, neo4j = await asyncio.gather(self.read_postgres(), self.read_neo4j())
        return [postgres] if neo4j is None else [postgres, neo4j]

    async def read_postgres(self) -> DatabaseInfo:
        """Read PostgreSQL's connection count and size; any failure is an unhealthy reading with its error."""
        with console_telemetry.poll_span(console_telemetry.POLL_TARGET_POSTGRES) as poll:
            try:
                if self.postgres_conn is None:
                    raise RuntimeError("PostgreSQL resilient connection not initialized")
                # The resilient connection manages the single connection internally; it is
                # never closed here. Autocommit is always True on pool connections, so
                # rollback() is a no-op — omitted per the autocommit contract.
                async with self._postgres():
                    conn = await self.postgres_conn.get_connection()
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT COUNT(*) FROM pg_stat_activity WHERE datname = %s",
                            (self.config.postgres_database,),
                        )
                        result = await cur.fetchone()
                        connection_count: int | None = result[0] if result else None

                        await cur.execute(
                            "SELECT pg_database_size(%s)",
                            (self.config.postgres_database,),
                        )
                        result = await cur.fetchone()
                        # pg_database_size is NULL for a database that does not exist: not measured, not 0 MB.
                        raw_bytes: int | None = result[0] if result else None
                db_size = _database_size(raw_bytes)
                self._note_reachable("PostgreSQL", True)
                return DatabaseInfo(
                    name="PostgreSQL",
                    status="healthy",
                    connection_count=connection_count,
                    size=db_size,
                    error=None,
                    answered_at=datetime.now(UTC),
                )
            except Exception as e:
                poll.failed(e)
                self._note_reachable("PostgreSQL", False)
                cause = classify_datastore_error(e)
                self._outages.failed("PostgreSQL", cause, loggable_detail(e))
                return DatabaseInfo(
                    name="PostgreSQL", status="unhealthy", connection_count=None, size=None, error=cause, answered_at=datetime.now(UTC)
                )

    async def read_neo4j(self) -> DatabaseInfo | None:
        """Read Neo4j's graph size; any failure is an unhealthy reading with its error. None without a driver."""
        if not self.neo4j_driver:
            return None
        with console_telemetry.poll_span(console_telemetry.POLL_TARGET_NEO4J) as poll:
            try:
                async with self.neo4j_driver.session() as session:
                    # Get database size — fall back to an "unknown" marker if APOC
                    # is not installed. node_count/rel_count stay None (never a
                    # fabricated 0) so a fully-populated graph can never render as
                    # "0 nodes, 0 relationships" — a hard count for an unmeasured
                    # quantity is indistinguishable from a genuinely empty graph
                    # and misleads operators into thinking ingestion is broken
                    # (retained APOC fallback regression).
                    node_count: int | None
                    rel_count: int | None
                    try:
                        result = await session.run("CALL apoc.meta.stats() YIELD nodeCount, relCount")
                        stats = await result.single()
                        node_count = stats["nodeCount"] if stats else None
                        rel_count = stats["relCount"] if stats else None
                    except Exception:
                        # APOC not installed — avoid full graph scan which is too
                        # expensive for the metrics loop on large datasets. The stats call
                        # no longer doubles as the liveness check, so prove the server
                        # answers with a trivial statement; if it is down this raises and
                        # the reading is unhealthy, as before.
                        node_count = None
                        rel_count = None
                        probe = await session.run("RETURN 1 AS up")
                        await probe.consume()

                    size = (
                        f"{node_count:,} nodes, {rel_count:,} relationships"
                        if node_count is not None and rel_count is not None
                        else "unknown (APOC unavailable)"
                    )

                self._note_reachable("Neo4j", True)
                return DatabaseInfo(
                    name="Neo4j",
                    status="healthy",
                    # Not measured. dbms.listConnections() shows a non-admin role only its own
                    # connection, so its count would be a fabricated 1; null renders as "—".
                    connection_count=None,
                    size=size,
                    error=None,
                    answered_at=datetime.now(UTC),
                )
            except Exception as e:
                poll.failed(e)
                self._note_reachable("Neo4j", False)
                cause = classify_datastore_error(e)
                self._outages.failed("Neo4j", cause, loggable_detail(e))
                return DatabaseInfo(name="Neo4j", status="unhealthy", connection_count=None, size=None, error=cause, answered_at=datetime.now(UTC))

    async def broadcast_metrics(self, metrics: SystemMetrics) -> None:
        """Broadcast metrics to all connected websockets."""
        if not self.websocket_connections:
            return
        message = orjson.dumps(
            {
                "type": "metrics_update",
                "data": metrics.model_dump(mode="json"),
            }
        ).decode()
        await self.websockets.broadcast(message)

    async def broadcast_events(self, events: list[dict[str, Any]]) -> None:
        """Stream newly detected events to every connected websocket."""
        if not events or not self.websocket_connections:
            return
        for event in events:
            await self.websockets.broadcast(orjson.dumps({"type": "event", "data": event}).decode())


_logging_configured = False


def _configure_logging() -> None:
    """Set up logging once per process.

    main() calls this before uvicorn starts so the banner and uvicorn's startup lines are
    structured; the lifespan calls it for servers that load the app without main(). Whichever
    runs first wins, so the runtime's unwritable-log-file warning is emitted only once.
    """
    global _logging_configured
    if _logging_configured:
        return
    setup_logging(SERVICE_NAME, log_file=Path("/logs/dashboard.log"))
    _logging_configured = True


# Create the dashboard app instance
dashboard: DashboardApp | None = None


# Create FastAPI app with lifespan
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Manage application lifecycle."""
    _configure_logging()
    setup_telemetry(SERVICE_NAME, service_version=__version__)
    console_telemetry.redact_outbound_urls()
    instrument_fastapi_app(_app)
    instrument_httpx()
    # The lifespan already runs on the server's event loop, so this is the first place in the
    # process where the loop the console actually serves on can be sampled. It returns None
    # (after one log line) whenever there is nothing to sample into — no endpoint, metrics
    # export off, or no `otel` extra — and shutdown_telemetry() cancels the task on the way
    # out, so nothing here has to be undone in the shutdown half below.
    start_event_loop_monitor()
    logger.info("🚀 Starting GrooveMap operations-console...")

    global dashboard
    dashboard = DashboardApp()
    await dashboard.startup()
    await session_gate.start()
    try:
        yield
    finally:
        await session_gate.aclose()
        await dashboard.shutdown()
        shutdown_telemetry()


# Content-Security-Policy for the console's own pages: one origin serves every script, style, font, image
# and the live WebSocket, so nothing is allowed from elsewhere. Scripts are all static files (the theme
# bootstrap is /theme.js), so there is no 'unsafe-inline' or 'unsafe-eval' for scripts. Styles keep
# 'unsafe-inline' because the page carries style attributes and a <style> block, and the charts set
# styles from script. `frame-ancestors 'none'` stops any site framing the console.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "manifest-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)

# Set on every HTTP response, pages, API, static files and errors alike. X-Frame-Options backs up
# frame-ancestors for older browsers.
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class ConsoleApp(FastAPI):
    """FastAPI app that takes the WebSocket ticket out of the query string before anything reads it.

    Middleware, including the OpenTelemetry middleware ``instrument_fastapi_app`` wraps around
    the whole stack, runs inside ``__call__``, so stripping here is the only point every
    request-target reader sits behind.
    """

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Strip the ticket, then serve the request with the security headers on every HTTP response."""
        take_ws_ticket(scope)
        if scope["type"] != "http":
            await super().__call__(scope, receive, send)
            return

        async def send_with_security_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=list(message.get("headers", [])))
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                message = {**message, "headers": headers.raw}
            await send(message)

        await super().__call__(scope, receive, send_with_security_headers)


install_ticket_redaction()

# No interactive docs or OpenAPI document: anonymous callers get the login shell and /health
# only. `app.openapi()` still builds the schema, and the AGPL source link stays in the page.
app = ConsoleApp(
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    title="GrooveMap Operations Console",
    version=__version__,
    license_info={"name": "GNU Affero General Public License v3 only", "identifier": "AGPL-3.0-only"},
    openapi_external_docs={"description": "Corresponding source for this console revision", "url": SOURCE_URL},
    default_response_class=JSONResponse,
    lifespan=lifespan,
)
app.add_exception_handler(SessionRejected, session_rejected_handler)


def install_cors(target: FastAPI, origins: list[str] | None) -> None:
    """Open read-only, bearer-header access to ``origins``; none (the default) installs nothing.

    The console's own pages are same-origin and need no CORS. Other origins never get
    credentials (the session cookie) or the X-GrooveMap-Console header, so none of them can act
    with a signed-in browser's session; ``require_console_request`` refuses them regardless.
    """
    if origins:
        target.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False, allow_methods=["GET"], allow_headers=["Authorization"])


install_cors(app, _cors_origins)


@app.get("/health")
async def health_check() -> JSONResponse:
    """Health check endpoint for Docker and monitoring: is the live collection still publishing?

    Reports the age of the last completed collection cycle (from startup until the first). Older
    than ``HEALTH_STALE_SECONDS``, or with no collector running at all, the console is unhealthy
    and answers 503, which fails the container healthcheck.
    """
    now = datetime.now(UTC)
    if dashboard is None:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "service": SERVICE_NAME,
                "version": __version__,
                "timestamp": now.isoformat(),
                "error": "the collector is not running",
            },
        )
    age = dashboard.last_cycle_age()
    healthy = age <= HEALTH_STALE_SECONDS
    content: dict[str, Any] = {
        "status": "healthy" if healthy else "unhealthy",
        "service": SERVICE_NAME,
        "version": __version__,
        "timestamp": now.isoformat(),
        "uptime_seconds": round(time.monotonic() - dashboard.started_at, 1),
        "last_cycle_at": dashboard.latest_metrics.timestamp.isoformat() if dashboard.latest_metrics else None,
        "last_cycle_age_seconds": round(age, 1),
    }
    if not healthy:
        content["error"] = f"no collection cycle has completed for {age:.0f} s"
    return JSONResponse(status_code=200 if healthy else 503, content=content)


async def current_metrics() -> SystemMetrics | None:
    """The snapshot every pipeline route serves: the live loop's latest, or one collected now before the first.

    ``/api/metrics``, ``/api/services`` and ``/api/queues`` all read it, so they cannot disagree about
    which pipelines exist or which are down. None when the console has no dashboard.
    """
    if not dashboard:
        return None
    dashboard.note_snapshot_read()
    if dashboard.latest_metrics:
        return dashboard.latest_metrics
    return await dashboard.collect_all_metrics()


@app.get("/api/metrics", dependencies=_SESSION_REQUIRED)
async def get_metrics() -> JSONResponse:
    """Get current system metrics."""
    metrics = await current_metrics()
    return JSONResponse(content=metrics.model_dump(mode="json") if metrics else {})


@app.get("/api/services", dependencies=_SESSION_REQUIRED)
async def get_services() -> JSONResponse:
    """Every pipeline's service statuses and ``down`` flag, from the same snapshot as ``/api/metrics``.

    A pipeline none of whose services answered is listed with ``down: true``; its services carry
    ``last_seen: null`` and the reason in ``error``, exactly as ``/api/metrics`` reports them.
    """
    metrics = await current_metrics()
    if metrics is None:
        return JSONResponse(content={})
    return JSONResponse(
        content={
            name: {"down": pipeline.down, "services": [s.model_dump(mode="json") for s in pipeline.services]}
            for name, pipeline in metrics.pipelines.items()
        }
    )


@app.get("/api/queues", dependencies=_SESSION_REQUIRED)
async def get_queues() -> JSONResponse:
    """Every pipeline's queues and ``down`` flag, from the same snapshot as ``/api/metrics``.

    Serving the snapshot (rather than scraping per request) keeps the rate window at the loop's
    two-second poll. A pipeline whose scrape failed has ``queues_available: false`` and
    ``queues: null``: unavailable, not an empty pipeline.
    """
    metrics = await current_metrics()
    if metrics is None:
        return JSONResponse(content={})
    return JSONResponse(
        content={
            name: {
                "down": pipeline.down,
                "queues_available": pipeline.queues_available,
                "queues": [q.model_dump(mode="json") for q in pipeline.queues] if pipeline.queues_available else None,
            }
            for name, pipeline in metrics.pipelines.items()
        }
    )


@app.get("/api/queue-prefixes", dependencies=_SESSION_REQUIRED)
async def get_queue_prefixes() -> JSONResponse:
    """Expose the env-derived exchange/queue prefixes to the admin frontend.

    admin.js builds DLQ names it POSTs to the API, which validates them against
    _VALID_DLQ_NAMES (itself env-derived). Its compiled-in literals are only defaults;
    under a DISCOGS_EXCHANGE_PREFIX / MUSICBRAINZ_EXCHANGE_PREFIX override every Purge
    button would 404 without this (retained queue-prefix regression).
    """
    return JSONResponse(content={"discogs": DISCOGS_EXCHANGE_PREFIX, "musicbrainz": MUSICBRAINZ_EXCHANGE_PREFIX})


@app.get("/api/topology", dependencies=_SESSION_REQUIRED)
async def get_topology() -> JSONResponse:
    """Describe the pipelines the Overview lays out: producers, per-entity queues, consumers, DLQs, datastores."""
    return JSONResponse(content=build_topology(PIPELINE_CONFIGS))


@app.get("/api/databases", dependencies=_SESSION_REQUIRED)
async def get_databases() -> JSONResponse:
    """The datastore readings of the live loop's latest snapshot.

    Served from the snapshot, never read per request, so a datastore that does not answer cannot
    hold the request: its reading says how long it has gone without answering.
    """
    if not dashboard or not dashboard.latest_metrics:
        return JSONResponse(content=[])
    dashboard.note_snapshot_read()
    return JSONResponse(content=[d.model_dump(mode="json") for d in dashboard.latest_metrics.databases])


@app.get("/api/session")
async def get_session(session: AdminSession = Depends(require_session)) -> JSONResponse:
    """Report the live admin session; the console shell polls this to notice expiry or revocation.

    ``verified`` is false while catalog-api cannot answer and the console is honouring a session
    it confirmed moments ago; ``grace_until`` says until when the console stays open, read-only.
    """
    return JSONResponse(
        content={
            "admin_id": session.admin_id,
            "email": session.email,
            "expires_at": session.expires_at.isoformat(),
            "verified": not session.read_only,
            "grace_until": session.grace_until.isoformat() if session.grace_until else None,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/ws-ticket", dependencies=_CONSOLE_REQUEST)
async def issue_ws_ticket(request: Request) -> JSONResponse:
    """Mint a single-use ticket, valid for 30 seconds, that opens one live WebSocket.

    The socket itself authenticates with the ticket only, never the cookie, so a cross-site
    page cannot open it: it would first need a ticket, which only a console page can request.
    """
    session, token = await session_gate.validate(request_authorization(request))
    ticket, lifetime = session_gate.tickets.issue(session, token)
    return JSONResponse(content={"ticket": ticket, "expires_in": int(lifetime)}, headers={"Cache-Control": "no-store"})


def _ws_close_code(rejected: SessionRejected) -> int:
    """4401 when the session is missing or dead; 4503 when catalog-api could not answer."""
    return WS_CLOSE_UNAVAILABLE if rejected.reason in {"unavailable", "read-only"} else WS_CLOSE_UNAUTHENTICATED


async def _discard_websocket(websocket: WebSocket) -> None:
    if dashboard and dashboard._ws_lock:
        async with dashboard._ws_lock:
            if websocket in dashboard.websocket_connections:
                dashboard.websocket_connections.discard(websocket)
                console_telemetry.record_websocket_connection_delta(-1)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time updates, opened with a ticket from ``POST /api/ws-ticket``.

    The ticket is redeemed and its bearer re-validated with catalog-api, bypassing the session
    cache, before anything is sent. A missing, reused, expired, or logged-out ticket is accepted
    only to be closed with 4401: a close before accept reaches the browser as a bare handshake
    failure, which it cannot tell from a network drop. While open, the socket re-validates its
    session against catalog-api (again bypassing the cache) on a fixed 30-second schedule and at
    the session's expiry, and closes with 4401 as soon as catalog-api stops honouring it, or with
    4503 when catalog-api cannot answer, so the browser backs off instead of signing out. While
    catalog-api cannot answer, a session it confirmed within the grace window keeps its feed
    until the grace ends (the feed is read-only); only then does the socket close with 4503. The
    console never expects client frames; any that arrive are discarded and cannot postpone a
    re-check.
    """
    origin = websocket.headers.get("origin")
    if not origin_matches_host(origin, websocket.headers.get("host")):
        # Refused before accept (a 403 handshake) and before the ticket is redeemed, so a page on
        # another origin gets nothing and cannot spend the ticket. Only the origin is logged.
        logger.warning("WebSocket refused: Origin %r does not match the Host", (origin or "")[:200])
        await websocket.close(code=WS_CLOSE_POLICY_VIOLATION)
        return
    grant = session_gate.tickets.redeem(websocket.scope.get(WS_TICKET_SCOPE_KEY))
    await websocket.accept()
    if grant is None:
        await websocket.close(code=WS_CLOSE_UNAUTHENTICATED)
        return
    try:
        session = await session_gate.validate_token(grant.token, fresh=True)
    except SessionRejected as rejected:
        await websocket.close(code=_ws_close_code(rejected))
        return

    if dashboard:
        if dashboard._ws_lock is None:
            dashboard._ws_lock = asyncio.Lock()
        async with dashboard._ws_lock:
            dashboard.websocket_connections.add(websocket)
            console_telemetry.record_websocket_connection_delta(1)

    try:
        # Send initial metrics
        if dashboard and dashboard.latest_metrics:
            await websocket.send_text(
                orjson.dumps(
                    {
                        "type": "metrics_update",
                        "data": dashboard.latest_metrics.model_dump(mode="json"),
                    }
                ).decode()
            )

        # The recent events follow, so a reconnecting client does not start with an empty log.
        if dashboard:
            await websocket.send_text(orjson.dumps({"type": "event_backlog", "data": dashboard.events.backlog()}).decode())

        # Keep the connection alive until the client leaves or the session ends. The re-check
        # deadline is monotonic and only moves after a re-check, so client frames cannot hold
        # it off; it is tested before every receive, so a client that always has a frame
        # queued cannot starve it either.
        next_check = time.monotonic() + _WS_SESSION_RECHECK_SECONDS
        while True:
            if time.monotonic() >= next_check or session.usable_seconds() <= 0:
                try:
                    session = await session_gate.validate_token(grant.token, fresh=True)
                except SessionRejected as rejected:
                    await _discard_websocket(websocket)
                    await websocket.close(code=_ws_close_code(rejected))
                    return
                next_check = time.monotonic() + _WS_SESSION_RECHECK_SECONDS
            wait = max(min(next_check - time.monotonic(), session.usable_seconds()), 0.0)
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=wait)
            except TimeoutError:
                continue
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            # Any other frame is not part of the console's protocol and is discarded.

    except WebSocketDisconnect:
        await _discard_websocket(websocket)
    except Exception as e:
        logger.error(f"❌ WebSocket error: {e}")
        await _discard_websocket(websocket)


# Admin proxy routes (must be before StaticFiles catch-all)
# Note: reads env vars at import time; this is acceptable because
# Docker containers set env vars before module import.
_admin_api_host = os.getenv("API_HOST", "api")
_admin_api_port = int(os.getenv("API_PORT", "8004"))
configure_admin_proxy(_admin_api_host, _admin_api_port)
session_gate.configure(
    _admin_api_host,
    _admin_api_port,
    cache_seconds=cache_seconds_from_env(os.getenv("SESSION_CACHE_SECONDS")),
    grace_seconds=grace_seconds_from_env(os.getenv("SESSION_GRACE_SECONDS")),
)
session_cookie.secure = cookie_secure_from_env(os.getenv("SESSION_COOKIE_SECURE"))
# Login and logout are mounted without the console's gate: catalog-api validates both itself, and
# logout must reach it even when the console cannot confirm the session. Every other admin route
# also needs a live session here, so an anonymous request is refused before it reaches catalog-api.
# Login and logout are still refused when forged cross-site.
app.include_router(admin_public_router, dependencies=_CONSOLE_REQUEST)
app.include_router(admin_router, dependencies=_SESSION_REQUIRED)
app.include_router(history_router, dependencies=_SESSION_REQUIRED)
configure_progress(build_topology(PIPELINE_CONFIGS)["pipelines"])
app.include_router(progress_router, dependencies=_SESSION_REQUIRED)
app.include_router(grafana_alerts_router, dependencies=_SESSION_REQUIRED)
app.include_router(deep_links_router, dependencies=_SESSION_REQUIRED)


@app.get("/admin")
@app.get("/admin.html")
async def redirect_admin() -> RedirectResponse:
    """The admin tabs live in the console shell at /; keep old admin links working."""
    return RedirectResponse("/", status_code=307)


# Mount static files for the UI
static_dir = Path(__file__).parent / "static"


@app.get("/")
@app.get("/index.html")
async def serve_index() -> HTMLResponse:
    """Serve the console shell; it shows only the login form until a session is confirmed."""
    index_path = static_dir / "index.html"
    try:
        content = index_path.read_text().replace("__GROOVEMAP_SOURCE_URL__", SOURCE_URL)
    except FileNotFoundError:
        return HTMLResponse("<h1>Console page not found</h1>", status_code=404)
    return HTMLResponse(content)


app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")


def main() -> None:  # pragma: no cover
    """Entry point for the GrooveMap operations-console service."""
    host, port = listen_address(os.environ)
    _configure_logging()
    print(STARTUP_BANNER)
    uvicorn.run(
        "dashboard.dashboard:app",
        host=host,
        port=port,
        reload=False,
        server_header=False,
        log_level=os.getenv("LOG_LEVEL", "INFO").lower(),
    )


if __name__ == "__main__":
    main()
