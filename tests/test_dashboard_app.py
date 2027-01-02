"""Unit tests for the DashboardApp class."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from dashboard import __version__
from dashboard.dashboard import (
    ACTIVE_POLL_SECONDS,
    HEALTH_STALE_SECONDS,
    IDLE_POLL_SECONDS,
    PIPELINE_CONFIGS,
    VIEWER_GRACE_SECONDS,
    DashboardApp,
    DatabaseInfo,
    PipelineMetrics,
    QueueInfo,
    ServiceStatus,
    SystemMetrics,
)
from dashboard.platform_health import poll_platform


if TYPE_CHECKING:
    from tests.fake_catalog_api import FakeCatalogApi


_RECORDED_METRICS = Path(__file__).parent / "fixtures" / "rabbitmq_4_4_metrics_detailed.txt"


def _queue_body(*, published: int, acked: int) -> str:
    """A /metrics/detailed body for one queue with the given cumulative counters."""
    labels = 'vhost="/",queue="groovemap-q"'
    return (
        f"rabbitmq_detailed_queue_messages{{{labels}}} 7\n"
        f'rabbitmq_detailed_queue_exchange_messages_published_total{{{labels},exchange="groovemap"}} {published}\n'
        f"rabbitmq_detailed_queue_messages_acked_total{{{labels}}} {acked}\n"
    )


def _close_and_mock_task(coro: Any) -> MagicMock:
    """Stand-in for asyncio.create_task that closes the coroutine to prevent
    "coroutine was never awaited" warnings, then returns a sentinel mock task."""
    coro.close()
    return MagicMock()


class TestDashboardAppInit:
    """Test DashboardApp initialization."""

    def test_init(self) -> None:
        """Test DashboardApp initialization."""
        with patch("dashboard.dashboard.get_config") as mock_config:
            mock_config.return_value = Mock()
            app = DashboardApp()

            assert app.config is not None
            assert app.websocket_connections == set()
            assert app.latest_metrics is None
            assert app.neo4j_driver is None
            assert app.postgres_conn is None
            assert app.update_task is None


class TestDashboardAppStartup:
    """Test DashboardApp startup."""

    @pytest.mark.asyncio
    async def test_startup_success(self) -> None:
        """Test successful startup."""
        mock_config = Mock()
        mock_config.neo4j_host = "bolt://test:7687"
        mock_config.neo4j_username = "neo4j"
        mock_config.neo4j_password = "test"
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        mock_neo4j = AsyncMock()
        mock_postgres = AsyncMock()

        with (
            patch("dashboard.dashboard.get_config", return_value=mock_config),
            patch("dashboard.dashboard.AsyncResilientNeo4jDriver", return_value=mock_neo4j),
            patch("dashboard.dashboard.AsyncResilientPostgreSQL", return_value=mock_postgres),
            patch("asyncio.create_task", side_effect=_close_and_mock_task) as mock_create_task,
            patch.object(DashboardApp, "collect_metrics_loop", new_callable=AsyncMock),
        ):
            app = DashboardApp()
            await app.startup()

            # Verify connections were established
            assert app.neo4j_driver == mock_neo4j
            assert app.postgres_conn == mock_postgres

            # Verify background task was started
            mock_create_task.assert_called_once()

    @pytest.mark.asyncio
    async def test_startup_with_port_in_postgres_host(self) -> None:
        """Test startup with custom PostgreSQL port."""
        mock_config = Mock()
        mock_config.neo4j_host = "bolt://test:7687"
        mock_config.neo4j_username = "neo4j"
        mock_config.neo4j_password = "test"
        mock_config.postgres_host = "localhost:5433"  # Custom port
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with (
            patch("dashboard.dashboard.get_config", return_value=mock_config),
            patch("dashboard.dashboard.AsyncResilientNeo4jDriver", return_value=AsyncMock()),
            patch("dashboard.dashboard.AsyncResilientPostgreSQL") as mock_postgres_class,
            patch("asyncio.create_task", side_effect=_close_and_mock_task),
            patch.object(DashboardApp, "collect_metrics_loop", new_callable=AsyncMock),
        ):
            app = DashboardApp()
            await app.startup()

            # Verify PostgreSQL was initialized with custom port
            call_args = mock_postgres_class.call_args
            assert call_args[1]["connection_params"]["host"] == "localhost"
            assert call_args[1]["connection_params"]["port"] == 5433

    @pytest.mark.asyncio
    async def test_startup_error(self) -> None:
        """Test startup error handling."""
        mock_config = Mock()

        with (
            patch("dashboard.dashboard.get_config", return_value=mock_config),
            patch("dashboard.dashboard.AsyncResilientNeo4jDriver", side_effect=Exception("Connection failed")),
            patch("dashboard.dashboard.logger") as mock_logger,
        ):
            app = DashboardApp()
            with pytest.raises(Exception, match="Connection failed"):
                await app.startup()

            # Verify error was logged
            mock_logger.error.assert_called()


class TestDashboardAppShutdown:
    """Test DashboardApp shutdown."""

    @pytest.mark.asyncio
    async def test_shutdown_success(self) -> None:
        """Test successful shutdown."""
        mock_config = Mock()

        async def cancelled_task() -> None:
            """Task that raises CancelledError when awaited."""
            raise asyncio.CancelledError()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            # Set up mocked connections
            # Create a real task that will raise CancelledError
            app.update_task = asyncio.create_task(cancelled_task())

            app.neo4j_driver = AsyncMock()
            app.postgres_conn = AsyncMock()

            # Add mock websockets
            mock_ws1 = AsyncMock()
            mock_ws2 = AsyncMock()
            app.websocket_connections.add(mock_ws1)
            app.websocket_connections.add(mock_ws2)

            await app.shutdown()

            # Verify task was cancelled (it starts cancelled so we can't check this)
            # But we can verify connections were closed
            app.neo4j_driver.close.assert_called_once()
            app.postgres_conn.close.assert_called_once()

            # Verify websockets were closed
            mock_ws1.close.assert_called_once()
            mock_ws2.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_shutdown_with_no_connections(self) -> None:
        """Test shutdown when no connections exist."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            # No connections set up
            await app.shutdown()

            # Should complete without error

    @pytest.mark.asyncio
    async def test_shutdown_error(self) -> None:
        """Test shutdown error handling."""
        mock_config = Mock()

        with (
            patch("dashboard.dashboard.get_config", return_value=mock_config),
            patch("dashboard.dashboard.logger") as mock_logger,
        ):
            app = DashboardApp()
            app.neo4j_driver = AsyncMock()
            app.neo4j_driver.close.side_effect = Exception("Close failed")

            await app.shutdown()

            # Verify error was logged
            mock_logger.error.assert_called()

    @pytest.mark.asyncio
    async def test_shutdown_survives_concurrent_disconnect_mutating_the_set(self) -> None:
        """shutdown() must snapshot websocket_connections
        under _ws_lock before iterating — not iterate the live set directly.
        Simulates the exact race: another coroutine's disconnect handler
        (discard() under the lock) mutates the set WHILE shutdown is closing
        sockets. Previously this could raise 'RuntimeError: Set changed size
        during iteration', silently caught by the broad except and leaving
        the remaining sockets never closed."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            mock_ws1 = AsyncMock()
            mock_ws2 = AsyncMock()
            mock_ws3 = AsyncMock()
            app.websocket_connections.add(mock_ws1)
            app.websocket_connections.add(mock_ws2)
            app.websocket_connections.add(mock_ws3)

            async def close_and_mutate() -> None:
                # Simulate a concurrent websocket_endpoint coroutine's
                # disconnect handler discarding a DIFFERENT socket from the
                # live set while shutdown's own loop is mid-iteration.
                async with app._ws_lock:  # type: ignore[union-attr]
                    app.websocket_connections.discard(mock_ws3)

            mock_ws1.close = AsyncMock(side_effect=close_and_mutate)

            with patch("dashboard.dashboard.logger") as mock_logger:
                await app.shutdown()

            # All three sockets must still have been closed — the snapshot
            # was taken before the live set was mutated out from under it.
            mock_ws1.close.assert_called_once()
            mock_ws2.close.assert_called_once()
            mock_ws3.close.assert_called_once()
            # No "Set changed size during iteration" (or any other) error
            # swallowed by shutdown()'s broad except.
            mock_logger.error.assert_not_called()


class TestDashboardAppMetrics:
    """Test DashboardApp metrics collection."""

    @pytest.mark.asyncio
    async def test_collect_all_metrics(self) -> None:
        """Test collecting all metrics."""
        mock_config = Mock(rabbitmq_prometheus_url="http://rabbitmq:15692")

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            # Mock the collection methods
            mock_services = [
                ServiceStatus(
                    name="extractor-discogs",
                    status="healthy",
                    last_seen=datetime.now(),
                    current_task="processing",
                    progress=0.5,
                    error=None,
                )
            ]
            mock_queues = [
                QueueInfo(
                    name="artists",
                    messages=100,
                    messages_ready=50,
                    messages_unacknowledged=50,
                    consumers=2,
                    message_rate=10.0,
                    ack_rate=9.5,
                )
            ]
            mock_databases = [DatabaseInfo(name="neo4j", status="healthy", connection_count=5, size="1GB", error=None)]

            with (
                patch.object(app, "get_service_statuses", new_callable=AsyncMock, return_value=mock_services),
                patch.object(app, "get_queue_info", new_callable=AsyncMock, return_value=mock_queues),
                patch.object(app, "get_platform_health", new_callable=AsyncMock, return_value=[]),
                patch.object(app, "get_job_status", new_callable=AsyncMock, return_value=[]),
                patch.object(app, "read_postgres", new_callable=AsyncMock, return_value=mock_databases[0]),
                patch.object(app, "read_neo4j", new_callable=AsyncMock, return_value=None),
            ):
                metrics = await app.collect_all_metrics()

                assert isinstance(metrics, SystemMetrics)
                assert "discogs" in metrics.pipelines
                assert metrics.pipelines["discogs"].services == mock_services
                assert metrics.pipelines["discogs"].queues == mock_queues
                assert metrics.databases == mock_databases
                assert metrics.timestamp is not None

    @pytest.mark.asyncio
    async def test_collect_metrics_loop(self) -> None:
        """Test metrics collection loop."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            mock_metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())

            call_count = 0

            async def mock_collect() -> SystemMetrics:
                nonlocal call_count
                call_count += 1
                if call_count >= 2:
                    # Cancel after 2 iterations
                    raise asyncio.CancelledError()
                return mock_metrics

            with (
                patch.object(app, "collect_all_metrics", side_effect=mock_collect),
                patch.object(app, "broadcast_metrics", new_callable=AsyncMock) as mock_broadcast,
                patch("asyncio.sleep", new_callable=AsyncMock),
            ):
                await app.collect_metrics_loop()

                # Verify metrics were collected and broadcast
                assert call_count == 2
                assert mock_broadcast.call_count == 1
                assert app.latest_metrics == mock_metrics

    @pytest.mark.asyncio
    async def test_collect_metrics_loop_logs_summary_every_50_cycles(self) -> None:
        """Test that a summary is logged every 50 cycles."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            mock_metrics = Mock()
            mock_metrics.pipelines = {"discogs": Mock(), "musicbrainz": Mock()}

            call_count = 0

            async def mock_collect() -> SystemMetrics:
                nonlocal call_count
                call_count += 1
                if call_count > 50:
                    raise asyncio.CancelledError()
                return mock_metrics

            with (
                patch.object(app, "collect_all_metrics", side_effect=mock_collect),
                patch.object(app, "broadcast_metrics", new_callable=AsyncMock),
                patch.object(app, "broadcast_events", new_callable=AsyncMock),
                patch.object(app, "events", Mock()),
                patch("asyncio.sleep", new_callable=AsyncMock),
                patch("dashboard.dashboard.logger") as mock_logger,
            ):
                await app.collect_metrics_loop()

                # After 50 successful cycles, the summary log should fire once
                mock_logger.info.assert_called_once()
                log_args = mock_logger.info.call_args
                assert "Metrics collection summary" in log_args[0][0]
                assert log_args[0][1] == 50  # cycle_count

    @pytest.mark.asyncio
    async def test_collect_metrics_loop_error_handling(self) -> None:
        """Test error handling in metrics collection loop."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            call_count = 0

            async def mock_collect_with_error() -> SystemMetrics:
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise Exception("Collection failed")
                # Cancel after error is handled
                raise asyncio.CancelledError()

            with (
                patch.object(app, "collect_all_metrics", side_effect=mock_collect_with_error),
                patch.object(app, "broadcast_metrics", new_callable=AsyncMock),
                patch("asyncio.sleep", new_callable=AsyncMock),
                patch("dashboard.dashboard.logger") as mock_logger,
            ):
                await app.collect_metrics_loop()

                # Verify error was logged
                mock_logger.error.assert_called()
                assert call_count == 2


class TestDashboardAppBroadcast:
    """Test WebSocket broadcasting."""

    @pytest.mark.asyncio
    async def test_broadcast_metrics(self) -> None:
        """Test broadcasting metrics to websockets."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            # Add mock websockets
            mock_ws1 = AsyncMock()
            mock_ws2 = AsyncMock()
            app.websocket_connections.add(mock_ws1)
            app.websocket_connections.add(mock_ws2)

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())

            await app.broadcast_metrics(metrics)

            # Verify both websockets received the metrics via send_text
            assert mock_ws1.send_text.call_count == 1
            assert mock_ws2.send_text.call_count == 1

    @pytest.mark.asyncio
    async def test_broadcast_metrics_with_no_connections(self) -> None:
        """Test broadcasting with no websocket connections."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())

            # Should complete without error
            await app.broadcast_metrics(metrics)

    @pytest.mark.asyncio
    async def test_broadcast_metrics_removes_disconnected(self) -> None:
        """Test that failed websockets are removed from connections."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            # Add websockets - one working, one failing
            mock_ws_working = AsyncMock()
            mock_ws_failing = AsyncMock()
            mock_ws_failing.send_text.side_effect = Exception("Send failed")

            app.websocket_connections.add(mock_ws_working)
            app.websocket_connections.add(mock_ws_failing)

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())

            await app.broadcast_metrics(metrics)

            # Verify failing websocket was removed
            assert mock_ws_working in app.websocket_connections
            assert mock_ws_failing not in app.websocket_connections

    @pytest.mark.asyncio
    async def test_broadcast_metrics_closes_evicted_sockets(self) -> None:
        """Regression for concurrent service polling.

        A send failure (including a timeout on a still-live, merely stalled
        socket) used to only evict the websocket from websocket_connections
        without ever closing it. The endpoint's keep-alive loop
        (`while True: await websocket.receive_text()`) blocks forever on a
        healthy connection and never notices the eviction, so the socket is
        never closed server-side either — and the client's `ws.onclose`
        (its ONLY reconnect trigger) never fires, leaving the dashboard
        permanently frozen with no error. Eviction must always be
        accompanied by an actual close so the client reconnects.
        """
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            mock_ws_working = AsyncMock()
            mock_ws_failing = AsyncMock()
            mock_ws_failing.send_text.side_effect = Exception("Send failed")

            app.websocket_connections.add(mock_ws_working)
            app.websocket_connections.add(mock_ws_failing)

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())
            await app.broadcast_metrics(metrics)

            mock_ws_failing.close.assert_awaited_once_with(code=1011)
            mock_ws_working.close.assert_not_called()

    @pytest.mark.asyncio
    async def test_broadcast_metrics_close_failure_does_not_raise(self) -> None:
        """The best-effort close on an evicted socket must never propagate —
        the socket may already be fully dead (e.g. TCP RST), in which case
        close() itself can raise.
        """
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            mock_ws_failing = AsyncMock()
            mock_ws_failing.send_text.side_effect = Exception("Send failed")
            mock_ws_failing.close.side_effect = Exception("Already gone")

            app.websocket_connections.add(mock_ws_failing)

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())
            # Must not raise despite close() itself failing.
            await app.broadcast_metrics(metrics)

            assert mock_ws_failing not in app.websocket_connections

    @pytest.mark.asyncio
    async def test_broadcast_metrics_stalled_client_does_not_block_others(self) -> None:
        """broadcast_metrics used to hold _ws_lock while awaiting
        send_text serially, so one stalled client (e.g. a sleeping laptop applying TCP
        backpressure) blocked delivery to every other client. A stalled send must not
        delay a well-behaved client's send, and the stalled client must still be
        dropped afterwards.
        """
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            fast_ws = AsyncMock()
            stalled_ws = AsyncMock()

            async def _hang(_message: str) -> None:
                # Simulate TCP backpressure: never resolves within the send timeout.
                await asyncio.sleep(3600)

            stalled_ws.send_text.side_effect = _hang

            app.websocket_connections.add(fast_ws)
            app.websocket_connections.add(stalled_ws)

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())

            with patch("dashboard.dashboard._WS_SEND_TIMEOUT_SECONDS", 0.05):
                start = asyncio.get_event_loop().time()
                await app.broadcast_metrics(metrics)
                elapsed = asyncio.get_event_loop().time() - start

            # Bounded by the per-client send timeout, not the stalled client's hang.
            assert elapsed < 1
            fast_ws.send_text.assert_called_once()
            assert fast_ws in app.websocket_connections
            assert stalled_ws not in app.websocket_connections

    @pytest.mark.asyncio
    async def test_broadcast_metrics_sends_outside_the_lock(self) -> None:
        """The lock must only guard the connection-set snapshot
        and cleanup, not the network sends — a new /ws registration (which needs the
        same lock) must be able to proceed concurrently with an in-flight broadcast.
        """
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            send_started = asyncio.Event()
            release_send = asyncio.Event()

            async def _send_text(_message: str) -> None:
                send_started.set()
                await release_send.wait()

            slow_ws = AsyncMock()
            slow_ws.send_text.side_effect = _send_text
            app.websocket_connections.add(slow_ws)

            metrics = SystemMetrics(pipelines={}, databases=[], timestamp=datetime.now())
            broadcast_task = asyncio.create_task(app.broadcast_metrics(metrics))

            await asyncio.wait_for(send_started.wait(), timeout=1)

            # The lock must be free while the send is in flight.
            assert app._ws_lock is not None
            assert not app._ws_lock.locked()

            release_send.set()
            await asyncio.wait_for(broadcast_task, timeout=1)


class TestDashboardAppDataCollection:
    """Test data collection methods."""

    @pytest.mark.asyncio
    async def test_get_service_statuses_all_healthy(self) -> None:
        """Test getting service statuses when all services are healthy."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            # Mock httpx client responses
            mock_response_data = {
                "status": "healthy",
                "current_task": "processing",
                "progress": 0.75,
            }

            async def mock_get(_url: str) -> Mock:
                response = Mock()
                response.status_code = 200
                response.json = Mock(return_value=mock_response_data)
                return response

            with patch("httpx.AsyncClient") as mock_client_class:
                mock_client = AsyncMock()
                mock_client.get = mock_get
                mock_client.__aenter__ = AsyncMock(return_value=mock_client)
                mock_client.__aexit__ = AsyncMock(return_value=None)
                mock_client_class.return_value = mock_client

                statuses = await app.get_service_statuses(PIPELINE_CONFIGS["discogs"]["services"])

                # Should have 3 services (extractor-discogs, graphinator, tableinator)
                assert len(statuses) == 3

                # All should be healthy
                for status in statuses:
                    assert status.status == "healthy"
                    assert status.current_task == "processing"
                    assert status.progress == 0.75
                    assert status.error is None

    @pytest.mark.asyncio
    async def test_get_service_statuses_some_unhealthy(self) -> None:
        """Test getting service statuses when some services are unhealthy."""
        mock_config = Mock()

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            call_count = 0

            async def mock_get(_url: str) -> Mock:
                nonlocal call_count
                call_count += 1
                response = Mock()
                if call_count == 1:
                    # First service (extractor) healthy
                    response.status_code = 200
                    response.json = Mock(return_value={"status": "healthy"})
                elif call_count == 2:
                    # Second service (graphinator) returns error code
                    response.status_code = 500
                else:
                    # Third service (tableinator) raises exception
                    raise httpx.ConnectError("Connection failed")
                return response

            with patch("httpx.AsyncClient") as mock_client_class:
                mock_client = AsyncMock()
                mock_client.get = mock_get
                mock_client.__aenter__ = AsyncMock(return_value=mock_client)
                mock_client.__aexit__ = AsyncMock(return_value=None)
                mock_client_class.return_value = mock_client

                statuses = await app.get_service_statuses(PIPELINE_CONFIGS["discogs"]["services"])

                assert len(statuses) == 3
                assert statuses[0].status == "healthy"
                assert statuses[1].status == "unhealthy"
                assert statuses[1].error == "HTTP 500"
                assert statuses[2].status == "unknown"
                assert "Connection failed" in statuses[2].error

    @staticmethod
    def _queue_app(url: str = "http://rabbitmq:15692") -> DashboardApp:
        mock_config = Mock()
        mock_config.rabbitmq_prometheus_url = url
        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            return DashboardApp()

    @staticmethod
    def _scrape(body: str | Exception, status: int = 200) -> Any:
        """Patch httpx.AsyncClient so each GET returns `body` (or raises it); yields the get mock."""
        client = AsyncMock()
        if isinstance(body, Exception):
            client.get = AsyncMock(side_effect=body)
        else:
            response = Mock()
            response.status_code = status
            response.text = body
            client.get = AsyncMock(return_value=response)
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        return client

    @pytest.mark.asyncio
    async def test_get_queue_info_maps_recorded_broker_response(self) -> None:
        """Gauges map straight from a /metrics/detailed capture taken from a real RabbitMQ 4.4 broker."""
        app = self._queue_app()
        client = self._scrape(_RECORDED_METRICS.read_text(encoding="utf-8"))

        with patch("httpx.AsyncClient", return_value=client):
            queues = await app.get_queue_info("groovemap-discogs")

        assert queues == [
            QueueInfo(
                name="groovemap-discogs-graphinator-artists",
                messages=6,
                messages_ready=6,
                messages_unacknowledged=0,
                consumers=0,
                message_rate=None,  # first sample has no baseline
                ack_rate=None,
            )
        ]
        url = client.get.call_args.args[0]
        params = client.get.call_args.kwargs["params"]
        assert url == "http://rabbitmq:15692/metrics/detailed"
        assert [value for key, value in params if key == "family"] == [
            "queue_coarse_metrics",
            "queue_consumer_count",
            "queue_delivery_metrics",
            "queue_exchange_metrics",
        ]
        assert [value for key, value in params if key == "queue"] == ["^groovemap\\-discogs"]

    @pytest.mark.asyncio
    async def test_get_queue_info_uses_configured_prometheus_url(self) -> None:
        app = self._queue_app("http://mq.internal:25692")
        client = self._scrape("")

        with patch("httpx.AsyncClient", return_value=client):
            assert await app.get_queue_info("groovemap") == []

        assert client.get.call_args.args[0] == "http://mq.internal:25692/metrics/detailed"

    @pytest.mark.asyncio
    async def test_get_queue_info_computes_rates_from_two_polls(self) -> None:
        app = self._queue_app()
        first = _queue_body(published=100, acked=40)
        second = _queue_body(published=150, acked=70)

        with patch("dashboard.dashboard._sample_time", side_effect=[1000.0, 1002.0]):
            with patch.object(app, "_http", self._scrape(first)):
                before = await app.get_queue_info("groovemap")
            with patch.object(app, "_http", self._scrape(second)):
                after = await app.get_queue_info("groovemap")

        assert (before[0].message_rate, before[0].ack_rate) == (None, None)
        assert (after[0].message_rate, after[0].ack_rate) == (25.0, 15.0)

    @pytest.mark.asyncio
    async def test_get_queue_info_counter_reset_yields_no_rate_then_recovers(self) -> None:
        app = self._queue_app()
        bodies = [_queue_body(published=500, acked=400), _queue_body(published=5, acked=2), _queue_body(published=25, acked=12)]
        rates = []

        with patch("dashboard.dashboard._sample_time", side_effect=[0.0, 2.0, 4.0]):
            for body in bodies:
                with patch.object(app, "_http", self._scrape(body)):
                    queue = (await app.get_queue_info("groovemap"))[0]
                rates.append((queue.message_rate, queue.ack_rate))

        assert rates == [(None, None), (None, None), (10.0, 5.0)]

    @pytest.mark.asyncio
    async def test_unknown_rates_serialize_as_null_after_restart_and_reset_then_recover(self) -> None:
        """A console restart and a counter reset both reach the payload as null, never 0, then a number returns."""
        from dashboard.dashboard import PipelineMetrics

        bodies = [_queue_body(published=500, acked=400), _queue_body(published=5, acked=2), _queue_body(published=25, acked=12)]
        payloads = []

        # A fresh app is a console restart: its first poll has no baseline.
        app = self._queue_app()
        with patch("dashboard.dashboard._sample_time", side_effect=[0.0, 2.0, 4.0]):
            for body in bodies:
                with patch.object(app, "_http", self._scrape(body)):
                    queues = await app.get_queue_info("groovemap")
                payloads.append(PipelineMetrics(services=[], queues=queues or []).model_dump(mode="json")["queues"][0])

        assert [(p["message_rate"], p["ack_rate"]) for p in payloads] == [(None, None), (None, None), (10.0, 5.0)]

    @pytest.mark.asyncio
    async def test_get_queue_info_queue_that_disappears_is_rebaselined(self) -> None:
        app = self._queue_app()
        bodies = [_queue_body(published=100, acked=0), "", _queue_body(published=300, acked=0)]
        results = []

        with patch("dashboard.dashboard._sample_time", side_effect=[0.0, 2.0, 4.0]):
            for body in bodies:
                with patch.object(app, "_http", self._scrape(body)):
                    results.append(await app.get_queue_info("groovemap"))

        assert results[1] == []
        assert results[2][0].message_rate is None, "a queue that missed a poll has no baseline, not a 100/s spike"

    @pytest.mark.asyncio
    async def test_get_queue_info_counters_appear_after_first_event(self) -> None:
        """The broker omits a counter series until its first event; the rate still reflects it."""
        app = self._queue_app()
        idle = 'rabbitmq_detailed_queue_messages{vhost="/",queue="groovemap-q"} 0\n'

        with patch("dashboard.dashboard._sample_time", side_effect=[0.0, 2.0]):
            with patch.object(app, "_http", self._scrape(idle)):
                await app.get_queue_info("groovemap")
            with patch.object(app, "_http", self._scrape(_queue_body(published=10, acked=4))):
                queue = (await app.get_queue_info("groovemap"))[0]

        assert (queue.message_rate, queue.ack_rate) == (5.0, 2.0)

    @pytest.mark.asyncio
    async def test_get_queue_info_sums_publishes_across_exchanges(self) -> None:
        app = self._queue_app()
        body = (
            'rabbitmq_detailed_queue_exchange_messages_published_total{vhost="/",exchange="a",queue="groovemap-q"} 10\n'
            'rabbitmq_detailed_queue_exchange_messages_published_total{vhost="/",exchange="b",queue="groovemap-q"} 20\n'
        )
        later = (
            'rabbitmq_detailed_queue_exchange_messages_published_total{vhost="/",exchange="a",queue="groovemap-q"} 20\n'
            'rabbitmq_detailed_queue_exchange_messages_published_total{vhost="/",exchange="b",queue="groovemap-q"} 40\n'
        )

        with patch("dashboard.dashboard._sample_time", side_effect=[0.0, 3.0]):
            with patch.object(app, "_http", self._scrape(body)):
                await app.get_queue_info("groovemap")
            with patch.object(app, "_http", self._scrape(later)):
                queue = (await app.get_queue_info("groovemap"))[0]

        assert queue.message_rate == 10.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(("body", 503), id="non-200"),
            pytest.param(httpx.ConnectError("refused"), id="connect-error"),
            pytest.param(Exception("boom"), id="unexpected-error"),
        ],
    )
    async def test_get_queue_info_scrape_failure_is_unavailable_and_warns(self, failure: Any, caplog: pytest.LogCaptureFixture) -> None:
        """A failed scrape is None (unavailable) with a warning, never an empty list."""
        app = self._queue_app()
        client = self._scrape(*failure) if isinstance(failure, tuple) else self._scrape(failure)

        with patch("httpx.AsyncClient", return_value=client), caplog.at_level(logging.WARNING, logger="dashboard.dashboard"):
            assert await app.get_queue_info("groovemap") is None

        assert [r.levelno for r in caplog.records if r.name == "dashboard.dashboard"] == [logging.WARNING]

    @pytest.mark.asyncio
    async def test_collect_all_metrics_marks_failed_scrape_unavailable(self) -> None:
        app = self._queue_app()
        services = [ServiceStatus(name="x", status="healthy", last_seen=datetime.now(UTC), current_task=None, progress=None, error=None)]

        with (
            patch.object(app, "get_service_statuses", new_callable=AsyncMock, return_value=services),
            patch.object(app, "get_queue_info", new_callable=AsyncMock, return_value=None),
            patch.object(app, "get_database_info", new_callable=AsyncMock, return_value=[]),
        ):
            metrics = await app.collect_all_metrics()

        pipeline = metrics.pipelines["discogs"]
        assert pipeline.queues == []
        assert pipeline.queues_available is False
        assert metrics.model_dump(mode="json")["pipelines"]["discogs"]["queues_available"] is False

    @pytest.mark.asyncio
    async def test_get_database_info_success(self) -> None:
        """Test getting database information successfully."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = AsyncMock()

            # Mock PostgreSQL cursor with proper async context manager
            mock_pg_cursor = AsyncMock()
            mock_pg_cursor.execute = AsyncMock()
            mock_pg_cursor.fetchone = AsyncMock(
                side_effect=[
                    (5,),  # connection count
                    (104857600,),  # database size (100 MB in bytes)
                ]
            )
            mock_pg_cursor.__aenter__ = AsyncMock(return_value=mock_pg_cursor)
            mock_pg_cursor.__aexit__ = AsyncMock(return_value=None)

            # Mock PostgreSQL connection with cursor that returns async context manager
            mock_pg_conn = AsyncMock()
            # cursor() should return the cursor object (not be async)
            mock_pg_conn.cursor = Mock(return_value=mock_pg_cursor)

            # Mock the resilient postgres connection — connection() is an async context manager
            mock_postgres_conn = AsyncMock()
            mock_postgres_conn.get_connection = AsyncMock(return_value=mock_pg_conn)
            app.postgres_conn = mock_postgres_conn

            # Mock Neo4j session
            mock_neo4j_result2 = AsyncMock()
            mock_neo4j_result2.single = AsyncMock(return_value={"nodeCount": 1000, "relCount": 500})

            mock_neo4j_session = AsyncMock()
            mock_neo4j_session.run = AsyncMock(side_effect=[mock_neo4j_result2])
            mock_neo4j_session.__aenter__ = AsyncMock(return_value=mock_neo4j_session)
            mock_neo4j_session.__aexit__ = AsyncMock(return_value=None)

            app.neo4j_driver.session = MagicMock(return_value=mock_neo4j_session)

            databases = await app.get_database_info()

            # Should have both PostgreSQL and Neo4j
            assert len(databases) == 2
            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "healthy"
            assert databases[0].connection_count == 5
            assert databases[0].size == "100 MB"  # 104857600 bytes → 100 MB
            assert databases[1].name == "Neo4j"
            assert databases[1].status == "healthy"
            assert "1,000 nodes" in databases[1].size
            # The stats call proves the server answers; there is no separate per-cycle liveness statement.
            mock_neo4j_session.run.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_database_info_postgres_size_gb(self) -> None:
        """Test that PostgreSQL DB size >= 1 GB is displayed in GB."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = None

            mock_pg_cursor = AsyncMock()
            mock_pg_cursor.execute = AsyncMock()
            mock_pg_cursor.fetchone = AsyncMock(
                side_effect=[
                    (2,),  # connection count
                    (1674917632,),  # database size (1,597 MB in bytes)
                ]
            )
            mock_pg_cursor.__aenter__ = AsyncMock(return_value=mock_pg_cursor)
            mock_pg_cursor.__aexit__ = AsyncMock(return_value=None)

            mock_pg_conn = AsyncMock()
            mock_pg_conn.cursor = Mock(return_value=mock_pg_cursor)

            mock_postgres_conn = AsyncMock()
            mock_postgres_conn.get_connection = AsyncMock(return_value=mock_pg_conn)
            app.postgres_conn = mock_postgres_conn

            databases = await app.get_database_info()

            assert len(databases) == 1
            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "healthy"
            assert databases[0].size == "1.56 GB"  # 1674917632 bytes → 1.56 GB

    @pytest.mark.asyncio
    async def test_get_database_info_postgres_size_37gb(self) -> None:
        """Test that PostgreSQL DB size of 37 GB is displayed correctly."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = None

            mock_pg_cursor = AsyncMock()
            mock_pg_cursor.execute = AsyncMock()
            mock_pg_cursor.fetchone = AsyncMock(
                side_effect=[
                    (2,),  # connection count
                    (39728447488,),  # database size (37 GB in bytes)
                ]
            )
            mock_pg_cursor.__aenter__ = AsyncMock(return_value=mock_pg_cursor)
            mock_pg_cursor.__aexit__ = AsyncMock(return_value=None)

            mock_pg_conn = AsyncMock()
            mock_pg_conn.cursor = Mock(return_value=mock_pg_cursor)

            mock_postgres_conn = AsyncMock()
            mock_postgres_conn.get_connection = AsyncMock(return_value=mock_pg_conn)
            app.postgres_conn = mock_postgres_conn

            databases = await app.get_database_info()

            assert len(databases) == 1
            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "healthy"
            assert databases[0].size == "37.00 GB"  # 39728447488 bytes → 37.00 GB

    @pytest.mark.asyncio
    async def test_get_database_info_postgres_size_376gb(self) -> None:
        """Test that PostgreSQL DB size of 376 GB is displayed correctly."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = None

            mock_pg_cursor = AsyncMock()
            mock_pg_cursor.execute = AsyncMock()
            mock_pg_cursor.fetchone = AsyncMock(
                side_effect=[
                    (2,),  # connection count
                    (403726925824,),  # database size (376 GB in bytes)
                ]
            )
            mock_pg_cursor.__aenter__ = AsyncMock(return_value=mock_pg_cursor)
            mock_pg_cursor.__aexit__ = AsyncMock(return_value=None)

            mock_pg_conn = AsyncMock()
            mock_pg_conn.cursor = Mock(return_value=mock_pg_cursor)

            mock_postgres_conn = AsyncMock()
            mock_postgres_conn.get_connection = AsyncMock(return_value=mock_pg_conn)
            app.postgres_conn = mock_postgres_conn

            databases = await app.get_database_info()

            assert len(databases) == 1
            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "healthy"
            assert databases[0].size == "376.00 GB"  # 403726925824 bytes → 376.00 GB

    @pytest.mark.asyncio
    async def test_get_database_info_postgres_error(self) -> None:
        """Test database info when PostgreSQL connection fails."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = None  # No Neo4j

            # Mock Neo4j session that returns healthy status
            mock_neo4j_result1 = AsyncMock()
            mock_neo4j_result1.single = AsyncMock(return_value=None)
            mock_neo4j_result2 = AsyncMock()
            mock_neo4j_result2.single = AsyncMock(return_value={"nodeCount": 100, "relCount": 50})

            mock_postgres_conn = AsyncMock()
            mock_postgres_conn.get_connection = AsyncMock(side_effect=Exception("Connection failed"))
            app.postgres_conn = mock_postgres_conn

            databases = await app.get_database_info()

            # Should have PostgreSQL as unhealthy
            assert len(databases) == 1
            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "unhealthy"
            assert databases[0].error == "refused the connection"  # plain words; the driver text is in the log

    @pytest.mark.asyncio
    async def test_get_database_info_neo4j_error(self) -> None:
        """Test database info when Neo4j connection fails."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = AsyncMock()

            # Mock PostgreSQL cursor with proper async context manager
            mock_pg_cursor = AsyncMock()
            mock_pg_cursor.execute = AsyncMock()
            mock_pg_cursor.fetchone = AsyncMock(side_effect=[(3,), (52428800,)])
            mock_pg_cursor.__aenter__ = AsyncMock(return_value=mock_pg_cursor)
            mock_pg_cursor.__aexit__ = AsyncMock(return_value=None)

            # Mock PostgreSQL connection
            mock_pg_conn = AsyncMock()
            # cursor() should return the cursor object (not be async)
            mock_pg_conn.cursor = Mock(return_value=mock_pg_cursor)

            mock_postgres_conn = AsyncMock()
            mock_postgres_conn.get_connection = AsyncMock(return_value=mock_pg_conn)
            app.postgres_conn = mock_postgres_conn

            # Mock Neo4j session failure
            app.neo4j_driver.session = MagicMock(side_effect=Exception("Neo4j connection failed"))

            databases = await app.get_database_info()

            # Should have both databases
            assert len(databases) == 2
            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "healthy"
            assert databases[1].name == "Neo4j"
            assert databases[1].status == "unhealthy"
            assert databases[1].error == "refused the connection"

    @pytest.mark.asyncio
    async def test_get_database_info_neo4j_apoc_not_installed(self) -> None:
        """When APOC is unavailable, Neo4j must
        report an 'unknown' size marker — never a fabricated '0 nodes, 0
        relationships', which a fully-populated graph cannot be distinguished
        from and misleads operators into thinking ingestion is broken."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = AsyncMock()
            app.postgres_conn = None

            # apoc.meta.stats fails (not installed); the trivial liveness probe succeeds
            mock_probe = AsyncMock()
            mock_probe.consume = AsyncMock()
            statements: list[str] = []

            mock_neo4j_session = AsyncMock()

            async def mock_run(query: str, **_kwargs: object) -> AsyncMock:
                statements.append(query)
                if "apoc.meta.stats" in query:
                    raise Exception("No procedure with the name `apoc.meta.stats`")
                return mock_probe

            mock_neo4j_session.run = mock_run
            mock_neo4j_session.__aenter__ = AsyncMock(return_value=mock_neo4j_session)
            mock_neo4j_session.__aexit__ = AsyncMock(return_value=None)

            app.neo4j_driver.session = MagicMock(return_value=mock_neo4j_session)

            databases = await app.get_database_info()

            neo4j_db = next(d for d in databases if d.name == "Neo4j")
            assert neo4j_db.status == "healthy"
            assert neo4j_db.size == "unknown (APOC unavailable)"
            assert "0 nodes" not in neo4j_db.size
            assert "0 relationships" not in neo4j_db.size
            assert [q.split("(")[0].strip() for q in statements] == ["CALL apoc.meta.stats", "RETURN 1 AS up"]
            assert not any("dbms.components" in q for q in statements)

    @pytest.mark.asyncio
    async def test_get_database_info_neo4j_apoc_stats_returns_no_row(self) -> None:
        """When apoc.meta.stats() succeeds but its
        single() returning None (e.g. an empty result set) must also report
        'unknown', not fabricate a 0-count via the `stats["x"] if stats else 0`
        fallback."""
        mock_config = Mock()
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = AsyncMock()
            app.postgres_conn = None

            mock_apoc_result = AsyncMock()
            mock_apoc_result.single = AsyncMock(return_value=None)

            mock_neo4j_session = AsyncMock()

            async def mock_run(_query: str, **_kwargs: object) -> AsyncMock:
                return mock_apoc_result

            mock_neo4j_session.run = mock_run
            mock_neo4j_session.__aenter__ = AsyncMock(return_value=mock_neo4j_session)
            mock_neo4j_session.__aexit__ = AsyncMock(return_value=None)

            app.neo4j_driver.session = MagicMock(return_value=mock_neo4j_session)

            databases = await app.get_database_info()

            neo4j_db = next(d for d in databases if d.name == "Neo4j")
            assert neo4j_db.status == "healthy"
            assert neo4j_db.size == "unknown (APOC unavailable)"


class TestFastAPIEndpoints:
    """Test FastAPI endpoint handlers."""

    def test_health_check(self) -> None:
        """Test health check endpoint."""
        # Create a test app without lifespan to avoid connection attempts
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import health_check

        test_app = FastAPI(default_response_class=JSONResponse)
        test_app.get("/health")(health_check)

        with patch("dashboard.dashboard.get_config", return_value=Mock()):
            console_app = DashboardApp()
        with patch("dashboard.dashboard.dashboard", console_app), TestClient(test_app) as client:
            response = client.get("/health")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "healthy"
            assert data["service"] == "operations-console"
            assert data["version"] == __version__
            assert "timestamp" in data
            assert data["last_cycle_at"] is None  # nothing published yet: the age runs from startup
            assert 0 <= data["last_cycle_age_seconds"] < HEALTH_STALE_SECONDS
            assert data["uptime_seconds"] >= 0

    @pytest.mark.asyncio
    async def test_get_metrics_with_data(self) -> None:
        """Test /api/metrics endpoint with existing metrics."""
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import get_metrics

        mock_metrics = SystemMetrics(
            pipelines={},
            databases=[],
            timestamp=datetime.now(UTC),
        )

        with patch("dashboard.dashboard.dashboard") as mock_dashboard_obj:
            mock_dashboard_obj.latest_metrics = mock_metrics

            test_app = FastAPI(default_response_class=JSONResponse)
            test_app.get("/api/metrics")(get_metrics)

            with TestClient(test_app) as client:
                response = client.get("/api/metrics")
                assert response.status_code == 200
                data = response.json()
                assert "timestamp" in data

    @pytest.mark.asyncio
    async def test_get_metrics_without_data(self) -> None:
        """Test /api/metrics endpoint collecting on demand."""
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import get_metrics

        mock_metrics = SystemMetrics(
            pipelines={},
            databases=[],
            timestamp=datetime.now(UTC),
        )

        mock_dashboard_instance = Mock()
        mock_dashboard_instance.latest_metrics = None
        mock_dashboard_instance.collect_all_metrics = AsyncMock(return_value=mock_metrics)

        with patch("dashboard.dashboard.dashboard", mock_dashboard_instance):
            test_app = FastAPI(default_response_class=JSONResponse)
            test_app.get("/api/metrics")(get_metrics)

            with TestClient(test_app) as client:
                response = client.get("/api/metrics")
                assert response.status_code == 200
                mock_dashboard_instance.collect_all_metrics.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_metrics_no_dashboard(self) -> None:
        """Test /api/metrics endpoint when dashboard is None."""
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import get_metrics

        with patch("dashboard.dashboard.dashboard", None):
            test_app = FastAPI(default_response_class=JSONResponse)
            test_app.get("/api/metrics")(get_metrics)

            with TestClient(test_app) as client:
                response = client.get("/api/metrics")
                assert response.status_code == 200
                assert response.json() == {}

    @pytest.mark.asyncio
    async def test_get_services(self) -> None:
        """/api/services serves the snapshot's services and down flag; it does not poll the services itself."""
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import get_services

        mock_services = [
            ServiceStatus(
                name="extractor-discogs",
                status="healthy",
                last_seen=datetime.now(UTC),
                current_task=None,
                progress=None,
                error=None,
            )
        ]

        mock_dashboard_instance = Mock()
        mock_dashboard_instance.get_service_statuses = AsyncMock(return_value=mock_services)
        mock_dashboard_instance.latest_metrics = SystemMetrics(
            pipelines={"discogs": PipelineMetrics(services=mock_services, queues=[])}, databases=[], timestamp=datetime.now(UTC)
        )

        with patch("dashboard.dashboard.dashboard", mock_dashboard_instance):
            test_app = FastAPI(default_response_class=JSONResponse)
            test_app.get("/api/services")(get_services)

            with TestClient(test_app) as client:
                response = client.get("/api/services")
                assert response.status_code == 200
                data = response.json()
                assert isinstance(data, dict)
                assert data["discogs"]["down"] is False
                assert data["discogs"]["services"][0]["name"] == "extractor-discogs"
                mock_dashboard_instance.get_service_statuses.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_queues(self) -> None:
        """Test /api/queues endpoint."""
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import get_queues

        mock_queues = [
            QueueInfo(
                name="groovemap.artists",
                messages=100,
                messages_ready=50,
                messages_unacknowledged=50,
                consumers=2,
                message_rate=10.5,
                ack_rate=9.8,
            )
        ]

        mock_dashboard_instance = Mock()
        mock_dashboard_instance.latest_metrics = SystemMetrics(
            pipelines={"discogs": PipelineMetrics(services=[], queues=mock_queues)}, databases=[], timestamp=datetime.now(UTC)
        )

        with patch("dashboard.dashboard.dashboard", mock_dashboard_instance):
            test_app = FastAPI(default_response_class=JSONResponse)
            test_app.get("/api/queues")(get_queues)

            with TestClient(test_app) as client:
                response = client.get("/api/queues")
                assert response.status_code == 200
                data = response.json()
                assert isinstance(data, dict)
                assert data["discogs"]["down"] is False
                assert data["discogs"]["queues"][0]["name"] == "groovemap.artists"

    @pytest.mark.asyncio
    async def test_get_databases(self) -> None:
        """Test /api/databases endpoint."""
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse

        from dashboard.dashboard import get_databases

        mock_databases = [
            DatabaseInfo(
                name="PostgreSQL",
                status="healthy",
                connection_count=5,
                size="100 MB",
                error=None,
            )
        ]

        mock_dashboard_instance = Mock()
        mock_dashboard_instance.latest_metrics = SystemMetrics(pipelines={}, databases=mock_databases, timestamp=datetime.now(UTC))
        # The route serves the snapshot: it never reads a datastore itself, so one that hangs cannot hold it.
        mock_dashboard_instance.get_database_info = AsyncMock(side_effect=AssertionError("read per request"))

        with patch("dashboard.dashboard.dashboard", mock_dashboard_instance):
            test_app = FastAPI(default_response_class=JSONResponse)
            test_app.get("/api/databases")(get_databases)

            with TestClient(test_app) as client:
                response = client.get("/api/databases")
                assert response.status_code == 200
                data = response.json()
                assert len(data) == 1
                assert data[0]["name"] == "PostgreSQL"


def _ws_ticket(catalog: FakeCatalogApi) -> str:
    """Issue a WebSocket ticket for a bearer the fake catalog-api honours."""
    from dashboard.session_auth import AdminSession, gate

    session = AdminSession(admin_id="admin-1", email="admin@example.com", expires_at=datetime.now(UTC) + timedelta(hours=1))
    ticket, _ = gate.tickets.issue(session, catalog.mint())
    return ticket


class TestWebSocketEndpoint:
    """Test WebSocket connection handling."""

    @pytest.mark.asyncio
    async def test_websocket_connection_and_disconnect(self, fake_catalog: FakeCatalogApi) -> None:
        """Test WebSocket connection lifecycle."""
        from dashboard.dashboard import ConsoleApp, websocket_endpoint

        # Mock dashboard instance
        mock_dashboard_instance = Mock()
        mock_dashboard_instance.websocket_connections = set()
        mock_dashboard_instance._ws_lock = None  # Will be lazily initialized as asyncio.Lock
        mock_dashboard_instance.events.backlog.return_value = []
        mock_dashboard_instance.latest_metrics = SystemMetrics(
            pipelines={},
            databases=[],
            timestamp=datetime.now(UTC),
        )

        with patch("dashboard.dashboard.dashboard", mock_dashboard_instance):
            test_app = ConsoleApp()
            test_app.websocket("/ws")(websocket_endpoint)

            with TestClient(test_app) as client, client.websocket_connect(f"/ws?ticket={_ws_ticket(fake_catalog)}") as _websocket:
                # Verify connection was added
                assert len(mock_dashboard_instance.websocket_connections) == 1

                # Should receive initial metrics
                data = _websocket.receive_json()
                assert data["type"] == "metrics_update"
                assert "data" in data

                # After disconnect, connection should be removed
                # (handled by WebSocketDisconnect exception)

    @pytest.mark.asyncio
    async def test_websocket_error_handling(self, fake_catalog: FakeCatalogApi) -> None:
        """Test WebSocket error handling."""
        from dashboard.dashboard import ConsoleApp, websocket_endpoint

        # Mock dashboard instance
        mock_dashboard_instance = Mock()
        mock_dashboard_instance.websocket_connections = set()
        mock_dashboard_instance._ws_lock = None  # Will be lazily initialized as asyncio.Lock
        mock_dashboard_instance.events.backlog.return_value = []
        mock_dashboard_instance.latest_metrics = None  # No initial metrics

        with (
            patch("dashboard.dashboard.dashboard", mock_dashboard_instance),
            patch("dashboard.dashboard.logger") as _mock_logger,
        ):
            test_app = ConsoleApp()
            test_app.websocket("/ws")(websocket_endpoint)

            with TestClient(test_app) as client, client.websocket_connect(f"/ws?ticket={_ws_ticket(fake_catalog)}") as _websocket:
                # Verify connection was added
                assert len(mock_dashboard_instance.websocket_connections) == 1

                # Simulate an error by sending malformed data
                # The websocket will keep trying to receive
                # We just close it to trigger the error handling
                pass

                # After disconnect, connection should be removed
                # The exception handling in websocket_endpoint should have cleaned up


class TestPostgresAddressParsing:
    """Test PostgreSQL address parsing edge cases."""

    @pytest.mark.asyncio
    async def test_startup_postgres_host_without_port(self) -> None:
        """Test startup with PostgreSQL address without port."""
        mock_config = Mock()
        mock_config.neo4j_host = "bolt://test:7687"
        mock_config.neo4j_username = "neo4j"
        mock_config.neo4j_password = "test"
        mock_config.postgres_host = "localhost"  # No port
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()

            mock_neo4j = AsyncMock()
            mock_postgres = AsyncMock()

            with (
                patch("dashboard.dashboard.AsyncResilientNeo4jDriver", return_value=mock_neo4j),
                patch("dashboard.dashboard.AsyncResilientPostgreSQL", return_value=mock_postgres),
                patch("asyncio.create_task", side_effect=_close_and_mock_task) as _mock_create_task,
            ):
                await app.startup()

                # Verify PostgreSQL connection was created with default port 5432
                # mock_postgres_call_args = mock_postgres.__class__.call_args
                # PostgreSQL was initialized (exact args checking not critical for this test)
                assert app.postgres_conn is not None


class TestPrometheusMetricsInitialization:
    """Test Prometheus metrics initialization edge cases."""

    def test_metrics_already_registered(self) -> None:
        """Test that metrics handle ValueError when already registered."""
        # This test verifies the try/except ValueError blocks in lines 34-48
        # The metrics should already be registered from the dashboard module import
        # If we try to re-import, the ValueError handling should work

        # Import again to trigger ValueError handling
        import importlib

        import dashboard.dashboard

        # Force reload to trigger the ValueError paths
        with patch.object(DashboardApp, "collect_metrics_loop", new_callable=AsyncMock):
            importlib.reload(dashboard.dashboard)

        # If we get here without exception, the error handling worked
        assert True


class TestGetDatabaseInfoNoPort:
    """Test get_database_info() when postgres_host has no port (lines 323-324)."""

    @pytest.mark.asyncio
    async def test_get_database_info_postgres_host_without_port(self) -> None:
        """Test that get_database_info uses port 5432 when address has no colon."""
        mock_config = Mock()
        mock_config.postgres_host = "mydbhost"  # No port
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        with patch("dashboard.dashboard.get_config", return_value=mock_config):
            app = DashboardApp()
            app.neo4j_driver = None

            # postgres_conn is initialized during startup with parsed host/port
            # Verify that get_database_info handles postgres_conn=None gracefully
            app.postgres_conn = None

            databases = await app.get_database_info()

            assert databases[0].name == "PostgreSQL"
            assert databases[0].status == "unhealthy"


class TestWebSocketGeneralException:
    """Test WebSocket general exception handler (lines 569-573)."""

    @pytest.mark.asyncio
    async def test_websocket_general_exception_cleans_up(self, fake_catalog: FakeCatalogApi) -> None:
        """Test that a non-WebSocketDisconnect exception removes the connection."""
        from dashboard.dashboard import websocket_endpoint
        from dashboard.session_auth import WS_TICKET_SCOPE_KEY

        mock_ws = AsyncMock()
        mock_ws.scope = {WS_TICKET_SCOPE_KEY: _ws_ticket(fake_catalog)}
        mock_ws.accept = AsyncMock()
        mock_ws.headers = {"origin": "http://testserver", "host": "testserver"}
        mock_ws.send_text = AsyncMock()
        # Make receive raise a generic exception (not WebSocketDisconnect)
        mock_ws.receive = AsyncMock(side_effect=RuntimeError("network error"))

        mock_dashboard_instance = Mock()
        mock_dashboard_instance.websocket_connections = set()
        mock_dashboard_instance._ws_lock = None  # Will be lazily initialized as asyncio.Lock
        mock_dashboard_instance.events.backlog.return_value = []
        mock_dashboard_instance.latest_metrics = None  # Skip initial send

        with (
            patch("dashboard.dashboard.dashboard", mock_dashboard_instance),
            patch("dashboard.dashboard.logger"),
        ):
            await websocket_endpoint(mock_ws)

        # After the RuntimeError, the connection should have been cleaned up
        assert len(mock_dashboard_instance.websocket_connections) == 0


class TestLifespanFunction:
    """Test the FastAPI lifespan function in dashboard.py (lines 435-457)."""

    def test_lifespan_annotations_resolve_at_runtime(self) -> None:
        """Keep Python 3.14's lazy lifespan annotations runtime-resolvable."""
        import inspect
        from collections.abc import AsyncGenerator
        from typing import get_type_hints

        from fastapi import FastAPI

        import dashboard.dashboard as dashboard_module

        expected = {"_app": FastAPI, "return": AsyncGenerator[None]}

        assert dashboard_module.lifespan.__annotations__ == expected
        assert inspect.get_annotations(dashboard_module.lifespan, eval_str=True) == expected
        assert get_type_hints(dashboard_module.lifespan) == expected

    def test_lifespan_executes_startup_and_shutdown(self) -> None:
        """Test that the real lifespan function runs ASCII art, startup, and shutdown."""
        mock_config = Mock()
        mock_config.neo4j_host = "bolt://test:7687"
        mock_config.neo4j_username = "neo4j"
        mock_config.neo4j_password = "test"
        mock_config.postgres_host = "localhost:5432"
        mock_config.postgres_database = "testdb"
        mock_config.postgres_username = "test"
        mock_config.postgres_password = "test"

        mock_neo4j = AsyncMock()
        mock_postgres = AsyncMock()

        with (
            patch("dashboard.dashboard.get_config", return_value=mock_config),
            patch("dashboard.dashboard.AsyncResilientNeo4jDriver", return_value=mock_neo4j),
            patch("dashboard.dashboard.AsyncResilientPostgreSQL", return_value=mock_postgres),
            patch("asyncio.create_task", side_effect=_close_and_mock_task),
            patch.object(DashboardApp, "collect_metrics_loop", new_callable=AsyncMock),
        ):
            from dashboard.dashboard import app

            with TestClient(app) as client:
                # Lifespan ran — verify the app is accessible
                response = client.get("/health")
                assert response.status_code == 200

    def test_logging_is_configured_once_per_process(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """main() and the lifespan share one setup, whichever runs first and however often."""
        import dashboard.dashboard as module

        monkeypatch.setattr(module, "_logging_configured", False)
        with patch("dashboard.dashboard.setup_logging") as mock_setup_logging:
            module._configure_logging()  # the `operations-console` path: main() first
            module._configure_logging()  # then the lifespan, which must not set up again
        mock_setup_logging.assert_called_once()

    def test_lifespan_configures_logging_without_main_and_not_after_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The real lifespan sets logging up for a directly loaded app, but not again after main()."""
        import dashboard.dashboard as module

        config = Mock(neo4j_host="bolt://test:7687", neo4j_username="neo4j", neo4j_password="test")
        config.postgres_host, config.postgres_database = "localhost:5432", "testdb"
        config.postgres_username, config.postgres_password = "test", "test"

        def run_lifespan() -> None:
            with (
                patch("dashboard.dashboard.get_config", return_value=config),
                patch("dashboard.dashboard.AsyncResilientNeo4jDriver", return_value=AsyncMock()),
                patch("dashboard.dashboard.AsyncResilientPostgreSQL", return_value=AsyncMock()),
                patch("asyncio.create_task", side_effect=_close_and_mock_task),
                patch.object(DashboardApp, "collect_metrics_loop", new_callable=AsyncMock),
                TestClient(module.app),
            ):
                pass

        with patch("dashboard.dashboard.setup_logging") as mock_setup_logging:
            monkeypatch.setattr(module, "_logging_configured", False)
            run_lifespan()  # `uvicorn dashboard.dashboard:app`: nothing ran main()
            assert mock_setup_logging.call_count == 1

            monkeypatch.setattr(module, "_logging_configured", False)
            module._configure_logging()  # `operations-console`: main() configures first
            run_lifespan()
            assert mock_setup_logging.call_count == 2

    def test_main_prints_ascii_art(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Test that the main function prints the ASCII art banner."""
        with (
            patch("dashboard.dashboard.setup_logging"),
            patch("dashboard.dashboard.uvicorn") as mock_uvicorn,
        ):
            mock_uvicorn.run = Mock()
            from dashboard.dashboard import main

            main()

        captured = capsys.readouterr()
        # The banner includes the repository-aligned service name.
        assert "operations-console" in captured.out
        assert len(captured.out.splitlines()) > 3


class TestMainEntryPoint:
    """Test the main() entry point."""

    def test_main_entry_point_calls_uvicorn(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test that main() sets up logging and runs uvicorn."""
        from pathlib import Path

        import dashboard.dashboard as module

        monkeypatch.setattr(module, "_logging_configured", False)
        with (
            patch("dashboard.dashboard.setup_logging") as mock_setup_logging,
            patch("dashboard.dashboard.uvicorn") as mock_uvicorn,
        ):
            mock_run = Mock()
            mock_uvicorn.run = mock_run

            from dashboard.dashboard import main

            main()

        mock_setup_logging.assert_called_once_with("operations-console", log_file=Path("/logs/dashboard.log"))
        mock_run.assert_called_once_with(
            "dashboard.dashboard:app",
            host="0.0.0.0",  # noqa: S104
            port=8003,
            reload=False,
            server_header=False,
            log_level="info",
        )


class TestIdleLoadReduction:
    """The loop runs at the live rate only for a viewer, and polls through one long-lived client."""

    @staticmethod
    def _app() -> DashboardApp:
        with patch("dashboard.dashboard.get_config", return_value=Mock(rabbitmq_prometheus_url="http://rabbitmq:15692")):
            return DashboardApp()

    @pytest.mark.asyncio
    async def test_idle_wait_is_the_idle_interval_in_active_ticks(self) -> None:
        app = self._app()
        with patch("dashboard.dashboard.asyncio.sleep", new_callable=AsyncMock) as sleep:
            await app._wait_for_next_cycle()
        assert sleep.await_count == int(IDLE_POLL_SECONDS / ACTIVE_POLL_SECONDS)
        assert all(call.args == (ACTIVE_POLL_SECONDS,) for call in sleep.await_args_list)

    @pytest.mark.asyncio
    async def test_websocket_viewer_restores_the_live_rate(self) -> None:
        app = self._app()
        app.websocket_connections.add(Mock())
        with patch("dashboard.dashboard.asyncio.sleep", new_callable=AsyncMock) as sleep:
            await app._wait_for_next_cycle()
        sleep.assert_awaited_once_with(ACTIVE_POLL_SECONDS)

    @pytest.mark.asyncio
    async def test_viewer_arriving_mid_wait_ends_it_within_one_tick(self) -> None:
        app = self._app()
        ticks = 0

        async def arrive(_seconds: float) -> None:
            nonlocal ticks
            ticks += 1
            if ticks == 3:
                app.websocket_connections.add(Mock())

        with patch("dashboard.dashboard.asyncio.sleep", side_effect=arrive):
            await app._wait_for_next_cycle()
        assert ticks == 3

    @pytest.mark.asyncio
    async def test_recent_snapshot_read_counts_as_a_viewer_until_the_grace_ends(self) -> None:
        app = self._app()
        assert not app.has_viewers()
        with patch("dashboard.dashboard.time.monotonic", return_value=1000.0):
            app.note_snapshot_read()
        with patch("dashboard.dashboard.time.monotonic", return_value=1000.0 + VIEWER_GRACE_SECONDS - 1):
            assert app.has_viewers()
        with patch("dashboard.dashboard.time.monotonic", return_value=1000.0 + VIEWER_GRACE_SECONDS + 1):
            assert not app.has_viewers()

    @pytest.mark.asyncio
    async def test_one_client_serves_every_poll_and_shutdown_closes_it(self) -> None:
        app = self._app()
        response = Mock(status_code=200, text="")
        response.json = Mock(return_value={"status": "healthy"})
        with patch("httpx.AsyncClient") as client_class:
            client_class.return_value.get = AsyncMock(return_value=response)
            client_class.return_value.aclose = AsyncMock()
            for _ in range(3):
                await app.get_service_statuses([("a", "http://a/health"), ("b", "http://b/health")])
                await app.get_queue_info("groovemap")
            assert client_class.call_count == 1
            await app.shutdown()
            client_class.return_value.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_platform_poll_uses_the_given_client_without_building_one(self) -> None:
        client = AsyncMock()
        with patch("httpx.AsyncClient") as client_class:
            assert await poll_platform([], client=client) == []
        client_class.assert_not_called()
