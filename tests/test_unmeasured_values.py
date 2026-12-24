"""A value the console did not measure is null, never a number or a calm state.

Regression (gm-operations-console-4y1g): with PostgreSQL down its card read ``CONNECTIONS 0``
beside ``DB SIZE —``, because a failed read reported ``connection_count=0``; Neo4j's count was a
hard-coded 1; a pipeline service that answered 200 without a ``status`` was recorded healthy; and
the Extraction Control badge read ``Idle`` before any run history had arrived.
"""

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from dashboard import dashboard as console


INDEX_HTML = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "index.html"


def _app() -> console.DashboardApp:
    with patch("dashboard.dashboard.get_config", return_value=Mock(postgres_database="groovemap", rabbitmq_prometheus_url="http://rabbitmq:15692")):
        return console.DashboardApp()


def _answering(body: Any, status_code: int = 200) -> Mock:
    response = MagicMock(status_code=status_code)
    response.json.return_value = body
    return Mock(get=AsyncMock(return_value=response))


def _poll(client: Mock) -> console.ServiceStatus:
    return asyncio.run(console.DashboardApp._poll_service(client, "tableinator", "http://tableinator:8002/health"))


def _postgres(cursor: Any) -> Mock:
    context = Mock()
    context.__aenter__ = AsyncMock(return_value=cursor)
    context.__aexit__ = AsyncMock(return_value=False)
    connection = Mock(cursor=Mock(return_value=context))
    return Mock(get_connection=AsyncMock(return_value=connection))


def _neo4j(session_run: AsyncMock) -> Mock:
    session = AsyncMock()
    session.run = session_run
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    return Mock(session=MagicMock(return_value=session))


class TestAHealthAnswerWithoutAStatus:
    def test_is_unknown_not_healthy(self) -> None:
        status = _poll(_answering({"current_task": "idle"}))
        assert (status.status, status.error) == ("unknown", "health answer has no status")
        # It answered: it was seen, and what it did report is kept.
        assert status.last_seen is not None
        assert status.current_task == "idle"

    @pytest.mark.parametrize("reported", [None, "", 3, ["healthy"]])
    def test_a_status_that_is_not_a_name_is_unknown(self, reported: Any) -> None:
        assert _poll(_answering({"status": reported})).status == "unknown"

    def test_a_reported_status_is_kept_as_reported(self) -> None:
        status = _poll(_answering({"status": "extracting"}))
        assert (status.status, status.error) == ("extracting", None)

    @pytest.mark.asyncio
    async def test_a_pipeline_whose_services_answer_without_a_status_is_unknown_not_down(self) -> None:
        app = _app()
        app._http = _answering({})  # type: ignore[assignment]
        app.get_queue_info = AsyncMock(return_value=[])  # type: ignore[method-assign]
        pipeline = await app._collect_pipeline(console.PIPELINE_CONFIGS["discogs"])
        assert {service.status for service in pipeline.services} == {"unknown"}
        assert pipeline.down is False

    @pytest.mark.asyncio
    async def test_a_pipeline_none_of_whose_services_answer_is_down(self) -> None:
        app = _app()
        app._http = Mock(get=AsyncMock(side_effect=ConnectionError("refused")))  # type: ignore[assignment]
        app.get_queue_info = AsyncMock(return_value=None)  # type: ignore[method-assign]
        assert (await app._collect_pipeline(console.PIPELINE_CONFIGS["discogs"])).down is True


class TestPostgreSQL:
    @pytest.mark.asyncio
    async def test_a_failed_read_has_no_connection_count(self) -> None:
        app = _app()
        app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=ConnectionError("refused")))
        reading = await app.read_postgres()
        assert (reading.status, reading.connection_count, reading.size) == ("unhealthy", None, None)

    @pytest.mark.asyncio
    async def test_a_query_that_returns_no_row_is_not_measured(self) -> None:
        app = _app()
        cursor = Mock(execute=AsyncMock(), fetchone=AsyncMock(side_effect=[None, (None,)]))
        app.postgres_conn = _postgres(cursor)
        reading = await app.read_postgres()
        assert (reading.status, reading.connection_count, reading.size) == ("healthy", None, None)

    @pytest.mark.asyncio
    async def test_a_measured_zero_is_kept(self) -> None:
        app = _app()
        app.postgres_conn = _postgres(Mock(execute=AsyncMock(), fetchone=AsyncMock(side_effect=[(0,), (0,)])))
        reading = await app.read_postgres()
        assert (reading.connection_count, reading.size) == (0, "0 MB")

    def test_past_its_deadline_without_a_healthy_answer_it_has_no_connection_count(self) -> None:
        reading = Mock(answered=True, value=None, silent_for=Mock(return_value=60.0))
        reading.value = console.DatabaseInfo(name="PostgreSQL", status="unhealthy", connection_count=None, size=None, error="refused")
        silent = console.DashboardApp._datastore_of(reading, "PostgreSQL")
        assert silent is not None
        assert (silent.status, silent.connection_count) == ("unhealthy", None)

        never = Mock(answered=False, value=None, silent_for=Mock(return_value=60.0))
        never_read = console.DashboardApp._datastore_of(never, "PostgreSQL")
        assert never_read is not None
        assert (never_read.status, never_read.connection_count, never_read.size) == ("unhealthy", None, None)


class TestNeo4j:
    @pytest.mark.asyncio
    async def test_its_connection_count_is_not_measured_so_it_is_null(self) -> None:
        app = _app()
        stats = AsyncMock(single=AsyncMock(return_value={"nodeCount": 3, "relCount": 2}))
        app.neo4j_driver = _neo4j(AsyncMock(return_value=stats))
        reading = await app.read_neo4j()
        assert reading is not None
        assert (reading.status, reading.connection_count, reading.size) == ("healthy", None, "3 nodes, 2 relationships")

    @pytest.mark.asyncio
    async def test_a_failed_read_has_no_connection_count(self) -> None:
        app = _app()
        app.neo4j_driver = _neo4j(AsyncMock(side_effect=ConnectionError("refused")))
        reading = await app.read_neo4j()
        assert reading is not None
        assert (reading.status, reading.connection_count, reading.size) == ("unhealthy", None, None)


class TestTheDatabasesRoute:
    def test_serves_an_unmeasured_count_as_null(self) -> None:
        app = _app()
        down = [
            console.DatabaseInfo(name="PostgreSQL", status="unhealthy", connection_count=None, size=None, error="refused"),
            console.DatabaseInfo(name="Neo4j", status="healthy", connection_count=None, size="3 nodes, 2 relationships", error=None),
        ]
        app.publish(console.SystemMetrics(pipelines={}, databases=down, timestamp=datetime.now(UTC)))
        test_app = FastAPI(default_response_class=JSONResponse)
        test_app.get("/api/databases")(console.get_databases)
        with patch("dashboard.dashboard.dashboard", app), TestClient(test_app) as client:
            body = client.get("/api/databases").json()
        assert [(db["name"], db["connection_count"]) for db in body] == [("PostgreSQL", None), ("Neo4j", None)]


def test_the_extraction_badge_starts_unknown_not_idle() -> None:
    match = re.search(r'<span id="extraction-status"[^>]*>([^<]*)</span>', INDEX_HTML.read_text(encoding="utf-8"))
    assert match is not None
    assert match.group(1) == "Unknown"
