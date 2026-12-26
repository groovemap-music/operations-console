"""The startup log says "client created" before any connection is tried, and "connected" only on success.

Regression (gm-operations-console-8jek): with both datastores down the log read "Connected to Neo4j"
and "Connected to PostgreSQL" at startup, then "Connection attempt 1 failed" 80 ms later.
"""

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from dashboard import dashboard as console


def _app() -> console.DashboardApp:
    with patch("dashboard.dashboard.get_config", return_value=Mock(postgres_database="groovemap", rabbitmq_prometheus_url="http://rabbitmq:15692")):
        return console.DashboardApp()


def _postgres(fetchone: Any) -> Mock:
    cursor = Mock(execute=AsyncMock(), fetchone=fetchone)
    context = Mock()
    context.__aenter__ = AsyncMock(return_value=cursor)
    context.__aexit__ = AsyncMock(return_value=False)
    connection = Mock(cursor=Mock(return_value=context))
    return Mock(get_connection=AsyncMock(return_value=connection))


def _connected(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Connected") or " Connected " in r.getMessage()]


@pytest.mark.asyncio
async def test_startup_logs_client_created_not_connected(caplog: pytest.LogCaptureFixture) -> None:
    config = Mock(neo4j_host="bolt://x:7687", neo4j_username="u", neo4j_password="secret-pw", postgres_host="pg:5432", postgres_database="d")
    config.postgres_username = "u"
    config.postgres_password = "secret-pw"
    with (
        patch("dashboard.dashboard.get_config", return_value=config),
        patch("dashboard.dashboard.AsyncResilientNeo4jDriver", return_value=AsyncMock()),
        patch("dashboard.dashboard.AsyncResilientPostgreSQL", return_value=AsyncMock()),
        patch("dashboard.dashboard.console_telemetry.register_neo4j_gauges"),
        patch.object(console.DashboardApp, "collect_metrics_loop", new_callable=AsyncMock),
        caplog.at_level(logging.INFO),
    ):
        app = console.DashboardApp()
        await app.startup()
        await asyncio.sleep(0)
    text = caplog.text
    assert "client created" in text
    assert "Connected" not in text
    assert "secret-pw" not in text


@pytest.mark.asyncio
async def test_down_datastore_never_logs_connected_and_up_logs_once(caplog: pytest.LogCaptureFixture) -> None:
    app = _app()
    app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=ConnectionError("refused")))
    with caplog.at_level(logging.INFO):
        await app.read_postgres()
        await app.read_postgres()
    assert _connected(caplog) == []

    app.postgres_conn = _postgres(AsyncMock(side_effect=[(3,), (1024,), (3,), (1024,)]))
    with caplog.at_level(logging.INFO):
        await app.read_postgres()
        await app.read_postgres()
    assert _connected(caplog) == ["Connected to PostgreSQL"]


@pytest.mark.asyncio
async def test_connected_is_logged_again_after_a_recovery(caplog: pytest.LogCaptureFixture) -> None:
    app = _app()
    good = _postgres(AsyncMock(side_effect=[(3,), (1024,)] * 2))
    app.postgres_conn = good
    with caplog.at_level(logging.INFO):
        await app.read_postgres()
        app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=ConnectionError("refused")))
        await app.read_postgres()
        app.postgres_conn = good
        await app.read_postgres()
    assert _connected(caplog) == ["Connected to PostgreSQL", "Connected to PostgreSQL"]
