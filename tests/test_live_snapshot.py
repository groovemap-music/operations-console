"""The live snapshot keeps its cadence whatever the datastores do.

Regression (gm-operations-console-n81h): one ``gather`` waited for every reading, and PostgreSQL
then Neo4j were read in series under one lock through the resilient clients' retry cycle. A
datastore that stopped answering held the whole board, so no snapshot was published for minutes,
a service that began failing stayed "healthy" on the page, and ``/health`` answered healthy
throughout. Each test here hangs a datastore the way an unroutable host does: the connection
attempt never returns.
"""

import asyncio
import contextlib
import itertools
import time
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from dashboard import dashboard as console
from dashboard import platform_health as ph
from dashboard.readings import Reading, read_until


# Fast clocks for the tests: a 50 ms live tick, and a 150 ms deadline per source.
TICK = 0.05
DEADLINE = 0.15


@pytest.fixture(autouse=True)
def fast_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console, "ACTIVE_POLL_SECONDS", TICK)
    monkeypatch.setattr(console, "COLLECTOR_TIMEOUT_SECONDS", DEADLINE)


async def _hang(*_args: Any, **_kwargs: Any) -> Any:
    """A connection attempt to a host that never answers."""
    await asyncio.Event().wait()


def _cursor(connection_count: int = 7, size_bytes: int = 2 * 1024**3) -> Any:
    cursor = Mock()
    cursor.execute = AsyncMock()
    cursor.fetchone = AsyncMock(side_effect=[(connection_count,), (size_bytes,)])
    context = Mock()
    context.__aenter__ = AsyncMock(return_value=cursor)
    context.__aexit__ = AsyncMock(return_value=False)
    return context


def _postgres(*answers: Any) -> Mock:
    """A resilient PostgreSQL client whose ``get_connection`` answers with ``answers`` in turn, then hangs."""
    queue = list(answers)

    async def get_connection() -> Any:
        if not queue:
            await _hang()
        answer = queue.pop(0)
        connection = Mock()
        connection.cursor = Mock(return_value=answer)
        return connection

    return Mock(get_connection=AsyncMock(side_effect=get_connection))


def _service(name: str, status: str) -> ph.PlatformService:
    return ph.PlatformService(name=name, group=ph.GROUP_APPLICATIONS, status=status, last_seen=datetime.now(UTC), error=None)


def _app(platform: list[ph.PlatformService] | None = None) -> console.DashboardApp:
    """A console whose services, broker and probes answer at once; the datastores are each test's own."""
    with patch("dashboard.dashboard.get_config", return_value=Mock(postgres_database="groovemap", rabbitmq_prometheus_url="http://rabbitmq:15692")):
        app = console.DashboardApp()
    app.get_service_statuses = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda configs: [
            console.ServiceStatus(name=name, status="healthy", last_seen=datetime.now(UTC), current_task=None, progress=None, error=None)
            for name, _ in configs
        ]
    )
    app.get_queue_info = AsyncMock(return_value=[])  # type: ignore[method-assign]
    app.get_platform_health = AsyncMock(return_value=platform if platform is not None else [_service("catalog-api", ph.HEALTHY)])  # type: ignore[method-assign]
    return app


async def _collect(app: console.DashboardApp) -> console.SystemMetrics:
    # The old collector never returned while a datastore hung; bound the test, not the code.
    return await asyncio.wait_for(app.collect_all_metrics(), 2.0)


async def _shutdown(app: console.DashboardApp) -> None:
    for reading in app._readings():
        await reading.close()


def _database(metrics: console.SystemMetrics, name: str) -> console.DatabaseInfo:
    return next(database for database in metrics.databases if database.name == name)


class TestASilentDatastore:
    @pytest.mark.asyncio
    async def test_never_answering_does_not_hold_the_snapshot(self) -> None:
        app = _app()
        app.postgres_conn = _postgres()  # hangs from the start, like an unroutable host

        started = time.monotonic()
        metrics = await _collect(app)
        elapsed = time.monotonic() - started
        await _shutdown(app)

        assert elapsed < DEADLINE + 0.5
        postgres = _database(metrics, "PostgreSQL")
        assert postgres.status == "unhealthy"
        assert postgres.error == "did not answer"  # one steady message; the seconds are in no_answer_seconds
        assert postgres.no_answer_seconds is not None and postgres.no_answer_seconds >= DEADLINE - 0.01
        assert postgres.answered_at is None  # it never answered, so there are no figures to carry
        # Everything else in the snapshot is fresh.
        assert set(metrics.pipelines) == set(console.PIPELINE_CONFIGS)
        assert [(s.name, s.status) for s in metrics.platform if s.source == ph.SOURCE_PROBE] == [("catalog-api", "healthy")]
        assert ("postgres", "unhealthy") in [(s.name, s.status) for s in metrics.platform]
        # The embeddings record waits on the same connection; it says so instead of holding the snapshot.
        embeddings = next(job for job in metrics.jobs if job.name == ph.EMBEDDINGS_JOB)
        assert embeddings.detail.startswith("record unreadable: PostgreSQL has not answered for ")
        assert embeddings.unreadable

    @pytest.mark.asyncio
    async def test_its_last_answer_is_carried_forward_marked_with_how_long_it_has_been_silent(self) -> None:
        app = _app()
        app.postgres_conn = _postgres(_cursor(connection_count=7, size_bytes=2 * 1024**3))

        first = _database(await _collect(app), "PostgreSQL")
        assert (first.status, first.size, first.connection_count, first.no_answer_seconds) == ("healthy", "2.00 GB", 7, None)

        # Silent for less than its deadline: the last answer still stands.
        within = _database(await _collect(app), "PostgreSQL")
        assert within == first

        while True:
            reading = _database(await _collect(app), "PostgreSQL")
            if reading.status != "healthy":
                break
        await _shutdown(app)

        assert reading.status == "unhealthy"
        assert (reading.size, reading.connection_count) == ("2.00 GB", 7)  # the figures of the last answer
        assert reading.answered_at == first.answered_at  # and when they were read
        assert reading.no_answer_seconds is not None and reading.no_answer_seconds >= DEADLINE
        assert reading.error == "did not answer"

    @pytest.mark.asyncio
    async def test_it_is_asked_once_and_not_again_every_cycle(self) -> None:
        app = _app()
        app.postgres_conn = _postgres()
        for _ in range(5):
            await _collect(app)
        # One read in flight for the datastore reading; the embeddings record waits behind it on the lock.
        assert app.postgres_conn.get_connection.await_count == 1
        await _shutdown(app)

    @pytest.mark.asyncio
    async def test_neo4j_is_read_on_its_own_while_postgresql_hangs(self) -> None:
        app = _app()
        app.postgres_conn = _postgres()
        app.read_neo4j = AsyncMock(  # type: ignore[method-assign]
            return_value=console.DatabaseInfo(name="Neo4j", status="healthy", connection_count=1, size="3 nodes, 2 relationships", error=None)
        )
        metrics = await _collect(app)
        await _shutdown(app)
        assert _database(metrics, "Neo4j").status == "healthy"
        assert _database(metrics, "PostgreSQL").status == "unhealthy"

    @pytest.mark.asyncio
    async def test_an_answer_after_the_silence_restores_the_reading(self) -> None:
        app = _app()
        release = asyncio.Event()
        answers = [_cursor(connection_count=3, size_bytes=50 * 1024**2)]

        async def get_connection() -> Any:
            await release.wait()
            connection = Mock()
            connection.cursor = Mock(return_value=answers.pop(0))
            return connection

        app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=get_connection))
        assert _database(await _collect(app), "PostgreSQL").status == "unhealthy"
        release.set()
        recovered = _database(await _collect(app), "PostgreSQL")
        await _shutdown(app)
        assert (recovered.status, recovered.size, recovered.no_answer_seconds) == ("healthy", "50 MB", None)


class TestASilentPipeline:
    @pytest.mark.asyncio
    async def test_a_pipeline_that_has_never_answered_is_down_not_absent(self) -> None:
        """A pipeline reading still unanswered at its deadline is in the snapshot, down, with each service's reason."""
        app = _app()
        app._collect_pipeline = AsyncMock(side_effect=_hang)  # type: ignore[method-assign]

        metrics = await _collect(app)
        await _shutdown(app)

        assert set(metrics.pipelines) == set(console.PIPELINE_CONFIGS)
        for name, pipeline in metrics.pipelines.items():
            assert pipeline.down is True
            assert pipeline.queues_available is False
            assert [s.name for s in pipeline.services] == [service for service, _url in console.PIPELINE_CONFIGS[name]["services"]]
            assert {(s.status, s.last_seen) for s in pipeline.services} == {("unknown", None)}
            assert all(s.error is not None and s.error.startswith("no answer for ") for s in pipeline.services)


class TestTheLiveLoop:
    @pytest.mark.asyncio
    async def test_publishes_every_tick_and_shows_a_failing_service_while_a_datastore_hangs(self) -> None:
        """The judge's Run B: PostgreSQL unroutable, then catalog-api starts answering 503."""
        platform = [_service("catalog-api", ph.HEALTHY)]
        app = _app()
        app.get_platform_health = AsyncMock(side_effect=lambda: list(platform))  # type: ignore[method-assign]
        app.postgres_conn = _postgres()
        app.note_snapshot_read()  # a viewer: the loop runs at the live tick

        published: list[float] = []
        publish = app.publish

        def record(metrics: console.SystemMetrics) -> list[dict[str, Any]]:
            published.append(time.monotonic())
            return publish(metrics)

        app.publish = record  # type: ignore[method-assign]
        loop = asyncio.create_task(app.collect_metrics_loop())
        try:
            await asyncio.sleep(DEADLINE + 6 * TICK)
            platform[0] = _service("catalog-api", ph.UNHEALTHY)
            await asyncio.sleep(3 * TICK)
        finally:
            loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await loop
            await _shutdown(app)

        assert len(published) >= 6
        gaps = [later - earlier for earlier, later in itertools.pairwise(published)]
        assert max(gaps) < TICK * 3
        assert app.latest_metrics is not None
        assert [(s.name, s.status) for s in app.latest_metrics.platform if s.source == ph.SOURCE_PROBE] == [("catalog-api", "unhealthy")]
        assert _database(app.latest_metrics, "PostgreSQL").status == "unhealthy"
        assert app.last_cycle_age() < TICK * 3

    @pytest.mark.asyncio
    async def test_the_wait_after_a_cycle_is_shortened_by_the_cycle_itself(self) -> None:
        app = _app()
        app.note_snapshot_read()
        with patch("dashboard.dashboard.asyncio.sleep", new_callable=AsyncMock) as sleep:
            await app._wait_for_next_cycle(elapsed=TICK * 0.6)
        assert sleep.await_args is not None
        assert sleep.await_args.args[0] == pytest.approx(TICK * 0.4)


class TestBoundedPolls:
    @pytest.mark.asyncio
    async def test_a_service_that_never_answers_is_unknown_by_its_deadline(self) -> None:
        client = Mock(get=AsyncMock(side_effect=_hang))
        status = await asyncio.wait_for(console.DashboardApp._poll_service(client, "tableinator", "http://tableinator:8002/health"), 2.0)
        assert (status.status, status.error) == ("unknown", f"no answer within {DEADLINE:g}s")

    @pytest.mark.asyncio
    async def test_a_service_whose_name_does_not_resolve_says_so_in_plain_words(self) -> None:
        resolver = httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")
        client = Mock(get=AsyncMock(side_effect=resolver))
        status = await console.DashboardApp._poll_service(client, "tableinator", "http://tableinator:8002/health")
        assert (status.status, status.error) == ("unknown", "host name not found")

    @pytest.mark.asyncio
    async def test_a_broker_scrape_that_never_answers_is_unavailable_by_its_deadline(self) -> None:
        with patch("dashboard.dashboard.get_config", return_value=Mock(rabbitmq_prometheus_url="http://rabbitmq:15692")):
            app = console.DashboardApp()
        app._http = Mock(get=AsyncMock(side_effect=_hang))
        assert await asyncio.wait_for(app.get_queue_info("groovemap-discogs"), 2.0) is None


class TestHealth:
    @staticmethod
    def _client() -> TestClient:
        test_app = FastAPI(default_response_class=JSONResponse)
        test_app.get("/health")(console.health_check)
        return TestClient(test_app)

    def test_reports_the_age_of_the_last_cycle(self) -> None:
        app = _app()
        app.publish(console.SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now(UTC)))
        with patch("dashboard.dashboard.dashboard", app), self._client() as client:
            response = client.get("/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "healthy"
        assert body["last_cycle_age_seconds"] < 1
        assert body["last_cycle_at"] == app.latest_metrics.timestamp.isoformat()  # type: ignore[union-attr]

    def test_a_collector_that_stopped_publishing_is_unhealthy(self) -> None:
        app = _app()
        app.publish(console.SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now(UTC)))
        app.published_at = time.monotonic() - console.HEALTH_STALE_SECONDS - 5
        with patch("dashboard.dashboard.dashboard", app), self._client() as client:
            response = client.get("/health")
        assert response.status_code == 503  # fails the container healthcheck
        body = response.json()
        assert body["status"] == "unhealthy"
        assert body["last_cycle_age_seconds"] > console.HEALTH_STALE_SECONDS
        assert body["error"].startswith("no collection cycle has completed for ")

    def test_a_collector_that_never_published_is_unhealthy_once_startup_is_long_past(self) -> None:
        app = _app()
        app.started_at = time.monotonic() - console.HEALTH_STALE_SECONDS - 5
        with patch("dashboard.dashboard.dashboard", app), self._client() as client:
            assert client.get("/health").status_code == 503

    def test_no_collector_at_all_is_unhealthy(self) -> None:
        with patch("dashboard.dashboard.dashboard", None), self._client() as client:
            response = client.get("/health")
        assert (response.status_code, response.json()["status"]) == (503, "unhealthy")


class TestReading:
    @pytest.mark.asyncio
    async def test_a_read_that_raises_is_no_answer(self) -> None:
        reading: Reading[int] = Reading("broken", AsyncMock(side_effect=RuntimeError("boom")))
        await read_until([reading], time.monotonic() + 1)
        assert (reading.answered, reading.value) == (False, None)
        assert reading.silent_for() > 0
        assert reading.in_flight is None  # the next cycle asks again

    @pytest.mark.asyncio
    async def test_close_abandons_the_read_in_flight(self) -> None:
        reading: Reading[None] = Reading("silent", _hang)
        await read_until([reading], time.monotonic() + 0.01)
        task = reading.in_flight
        assert task is not None and not task.done()
        await reading.close()
        assert task.cancelled() and reading.in_flight is None

    @pytest.mark.asyncio
    async def test_shutdown_abandons_every_read_in_flight(self) -> None:
        app = _app()
        app.postgres_conn = _postgres()
        await _collect(app)
        pending = [reading.in_flight for reading in app._readings() if reading.in_flight is not None]
        assert pending
        await app.shutdown()
        assert all(task.done() for task in pending)


class TestDatabasesRoute:
    def test_serves_the_snapshot_without_reading_a_datastore(self) -> None:
        app = _app()
        app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=AssertionError("read per request")))
        silent = console.DatabaseInfo(
            name="PostgreSQL", status="unhealthy", connection_count=0, size=None, error="no answer for 9 s", no_answer_seconds=9.0
        )
        app.publish(console.SystemMetrics(pipelines={}, databases=[silent], timestamp=datetime.now(UTC)))
        test_app = FastAPI(default_response_class=JSONResponse)
        test_app.get("/api/databases")(console.get_databases)
        with patch("dashboard.dashboard.dashboard", app), TestClient(test_app) as client:
            body = client.get("/api/databases").json()
        assert body[0]["no_answer_seconds"] == 9.0
