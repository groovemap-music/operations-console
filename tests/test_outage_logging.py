"""A dependency that is down is logged once, again when its cause changes, on recovery, and as a counted reminder.

Regression (F6, F15 of the 100x review): with the dependencies down the console wrote about 160 log
lines a minute, and a stopped PostgreSQL showed four different driver texts in 13 seconds.
"""

import asyncio
import logging
from unittest.mock import AsyncMock, Mock, patch

import pytest

from dashboard import dashboard as console
from dashboard import readings as readings_module
from dashboard import telemetry as console_telemetry
from dashboard.datastore_errors import (
    ANSWERED_WITH_ERROR,
    CANNOT_READ,
    LOGIN_REJECTED,
    NO_ANSWER,
    NO_ANSWER_IN_TIME,
    REFUSED,
    TOO_MANY_CONNECTIONS,
    UNEXPECTED,
    classify_datastore_error,
)
from dashboard.outage_log import OutageLog, RepeatFilter


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _log(clock: Clock) -> tuple[OutageLog, logging.Logger, list[logging.LogRecord]]:
    logger = logging.getLogger(f"test.outage.{id(clock)}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    logger.addHandler(handler)
    return OutageLog(logger, clock, reminder_seconds=60.0), logger, records


class TestOutageLog:
    def test_a_long_outage_is_one_line_and_a_reminder_a_minute_with_the_count(self) -> None:
        clock = Clock()
        log, _, records = _log(clock)
        for _ in range(150):  # five minutes at the two-second tick
            log.failed("PostgreSQL", REFUSED, "connection to server at 10.0.0.5 refused")
            clock.now += 2.0
        assert len(records) == 5  # the first failure, then one reminder per minute
        assert "150" not in records[0].getMessage()
        assert "failures so far" in records[-1].getMessage()

    def test_a_change_of_cause_is_logged_at_once(self) -> None:
        clock = Clock()
        log, _, records = _log(clock)
        log.failed("PostgreSQL", REFUSED)
        log.failed("PostgreSQL", REFUSED)
        log.failed("PostgreSQL", LOGIN_REJECTED)
        assert len(records) == 2
        assert "differently" in records[1].getMessage()

    def test_recovery_is_logged_once_and_only_after_a_failure(self) -> None:
        clock = Clock()
        log, _, records = _log(clock)
        assert log.recovered("PostgreSQL") is False
        log.failed("PostgreSQL", REFUSED)
        clock.now = 30.0
        assert log.recovered("PostgreSQL") is True
        assert log.recovered("PostgreSQL") is False
        assert [r.levelno for r in records] == [logging.WARNING, logging.INFO]
        assert "recovered after 30 s" in records[1].getMessage()

    def test_the_next_outage_after_a_recovery_is_logged_again(self) -> None:
        clock = Clock()
        log, _, records = _log(clock)
        log.failed("Neo4j", REFUSED)
        log.recovered("Neo4j")
        log.failed("Neo4j", REFUSED)
        assert len(records) == 3


class TestRepeatFilter:
    @staticmethod
    def _record(message: str) -> logging.LogRecord:
        return logging.LogRecord("common.neo4j_resilient", logging.WARNING, __file__, 1, message, None, None)

    def test_a_retry_line_differing_only_in_numbers_is_held_back_and_counted(self) -> None:
        clock = Clock()
        gate = RepeatFilter(clock, reminder_seconds=60.0)
        kept = []
        for attempt in range(1, 40):
            clock.now += 2.0
            record = self._record(f"⚠️ Neo4j transaction failed (attempt {attempt}/5): down. Retrying in {attempt * 0.5:.1f} seconds...")
            if gate.filter(record):
                kept.append(record.getMessage())
        assert len(kept) == 2  # the first, and one reminder after a minute
        assert "similar lines held back" in kept[1]

    def test_a_different_line_is_never_held_back(self) -> None:
        gate = RepeatFilter(Clock())
        assert gate.filter(self._record("one")) and gate.filter(self._record("another"))


class _Sql(Exception):
    def __init__(self, text: str, sqlstate: str) -> None:
        super().__init__(text)
        self.sqlstate = sqlstate


class TestPlainDatastoreErrors:
    @pytest.mark.parametrize(
        ("error", "plain"),
        [
            (Exception("terminating connection due to administrator command"), REFUSED),
            (Exception("AsyncPostgreSQL: Failed to establish connection after 3 attempts: connection to server at 10.1.2.3 refused"), REFUSED),
            (Exception("AsyncPostgreSQL: Connection unavailable — a reconnect is in progress"), REFUSED),
            (ConnectionRefusedError(61, "Connection refused"), REFUSED),
            (TimeoutError(), NO_ANSWER),
            (Exception('FATAL: password authentication failed for user "console"'), LOGIN_REJECTED),
            (Exception("The client is unauthorized due to authentication failure"), LOGIN_REJECTED),
            (_Sql("FATAL: terminating connection due to administrator command", "57P01"), REFUSED),
            (_Sql("the database system is starting up", "57P03"), REFUSED),
            (_Sql("the database system is shutting down", "57P02"), REFUSED),
            (_Sql("connection failure", "08006"), REFUSED),
            (_Sql("password authentication failed", "28P01"), LOGIN_REJECTED),
            (_Sql("too many clients already", "53300"), TOO_MANY_CONNECTIONS),
            (_Sql('permission denied for table "artist_embeddings"', "42501"), CANNOT_READ),
            (_Sql('relation "artist_embeddings" does not exist', "42P01"), CANNOT_READ),
            (_Sql("canceling statement due to statement timeout", "57014"), NO_ANSWER_IN_TIME),
            (_Sql('database "nope" does not exist', "3D000"), ANSWERED_WITH_ERROR),
            (ValueError("a bug in our own code"), UNEXPECTED),
        ],
    )
    def test_the_same_outage_reads_the_same_whatever_the_driver_said(self, error: Exception, plain: str) -> None:
        assert classify_datastore_error(error) == plain


def _app() -> console.DashboardApp:
    with patch("dashboard.dashboard.get_config", return_value=Mock(postgres_database="groovemap", rabbitmq_prometheus_url="http://rabbitmq:15692")):
        return console.DashboardApp()


@pytest.mark.asyncio
async def test_the_card_message_is_steady_and_names_no_host_or_class(caplog: pytest.LogCaptureFixture) -> None:
    app = _app()
    texts = [
        "terminating connection due to administrator command",
        "AsyncPostgreSQL: Failed to establish connection to db.internal:5432",
        "psycopg.OperationalError: connection to db.internal failed: Connection refused",
    ]
    messages = set()
    with caplog.at_level(logging.INFO):
        for text in texts * 5:
            app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=Exception(text)))
            reading = await app.read_postgres()
            messages.add(reading.error)
    assert messages == {REFUSED}
    # The detail stays in the log, once per cause, not once per try.
    failing = [r for r in caplog.records if "PostgreSQL is failing" in r.getMessage()]
    assert len(failing) == 1


@pytest.mark.asyncio
async def test_every_failed_poll_is_still_counted_though_it_is_logged_once() -> None:
    app = _app()
    app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=ConnectionError("refused")))
    with patch.object(console_telemetry, "poll_span", wraps=console_telemetry.poll_span) as span:
        outcomes = []
        for _ in range(20):
            await app.read_postgres()
        outcomes = [call.args[0] for call in span.call_args_list]
    assert len(outcomes) == 20


@pytest.mark.asyncio
async def test_with_both_datastores_down_the_console_writes_a_few_lines_a_minute(caplog: pytest.LogCaptureFixture) -> None:
    """Measured: a minute of two-second polls of two datastores, and the retry lines the driver adds."""
    app = _app()
    app.neo4j_driver = Mock(session=Mock(side_effect=ConnectionError("Unable to retrieve routing information")))
    app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=ConnectionError("refused")))
    driver_log = logging.getLogger("common.neo4j_resilient")
    clock = Clock()
    for existing in driver_log.filters:
        if isinstance(existing, RepeatFilter):
            existing._clock = clock
    with caplog.at_level(logging.INFO):
        for _ in range(30):
            await app.read_postgres()
            await app.read_neo4j()
            for attempt in range(5):  # what the driver adds per attempt
                driver_log.warning("⚠️ Async Neo4j transaction failed (attempt %d/5): down. Retrying in %d seconds...", attempt + 1, attempt)
            clock.now += 2.0
    lines = [r for r in caplog.records if r.levelno >= logging.INFO]
    assert len(lines) <= 8, [r.getMessage() for r in lines]


@pytest.mark.asyncio
async def test_the_log_keeps_the_driver_text_but_not_a_password(caplog: pytest.LogCaptureFixture) -> None:
    app = _app()
    app.postgres_conn = Mock(get_connection=AsyncMock(side_effect=Exception("could not connect: host=db.internal password=hunter2 dbname=x")))
    with caplog.at_level(logging.INFO):
        reading = await app.read_postgres()
    assert "hunter2" not in caplog.text
    assert "db.internal" in caplog.text  # the detail stays where an operator looks for it
    assert "db.internal" not in (reading.error or "")


class TestTheMessageStaysSteadyWhileARetryIsInFlight:
    def test_refused_then_in_flight_then_refused_is_one_message(self) -> None:
        now = [0.0]
        reading: readings_module.Reading = readings_module.Reading("postgres", AsyncMock(), clock=lambda: now[0])
        refused = console.DatabaseInfo(name="PostgreSQL", status="unhealthy", connection_count=None, size=None, error=REFUSED, answered_at=None)
        reading.value, reading.answered = refused, True
        seen = []
        # refused (answered), then a retry takes longer than the collector timeout, then refused again
        for silent in (0.0, 4.0, 10.0, 18.0, 0.0):
            reading._waiting_since = None if silent == 0.0 else now[0] - silent
            database = _app()._datastore_of(reading, "PostgreSQL")
            seen.append(database.error)
        assert set(seen) == {REFUSED}

    def test_a_datastore_with_no_known_failure_reads_did_not_answer(self) -> None:
        now = [100.0]
        reading: readings_module.Reading = readings_module.Reading("postgres", AsyncMock(), clock=lambda: now[0])
        reading._waiting_since = 0.0
        assert _app()._datastore_of(reading, "PostgreSQL").error == NO_ANSWER

    def test_a_datastore_that_answered_before_it_went_silent_reads_did_not_answer(self) -> None:
        now = [100.0]
        reading: readings_module.Reading = readings_module.Reading("postgres", AsyncMock(), clock=lambda: now[0])
        reading.value = console.DatabaseInfo(name="PostgreSQL", status="healthy", connection_count=1, size="8 MB", error=None)
        reading.answered = True
        reading._waiting_since = 0.0
        database = _app()._datastore_of(reading, "PostgreSQL")
        assert (database.error, database.size) == (NO_ANSWER, "8 MB")


@pytest.mark.asyncio
async def test_a_frozen_datastore_is_logged_once_and_its_recovery_too(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console, "COLLECTOR_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(console, "ACTIVE_POLL_SECONDS", 0.02)
    app = _app()
    frozen = asyncio.Event()

    async def hang() -> console.DatabaseInfo:
        await frozen.wait()
        return console.DatabaseInfo(name="PostgreSQL", status="healthy", connection_count=1, size="8 MB", error=None)

    app._postgres_reading = readings_module.Reading("postgres", hang)
    with (
        patch.object(app, "get_platform_health", AsyncMock(return_value=[])),
        patch.object(app, "_collect_pipeline", AsyncMock(side_effect=ConnectionError("down"))),
        caplog.at_level(logging.INFO, logger="dashboard.dashboard"),
    ):
        for _ in range(8):
            await app.collect_all_metrics()
        frozen.set()
        await asyncio.sleep(0.01)
        await app.collect_all_metrics()
    lines = [r.getMessage() for r in caplog.records if "PostgreSQL" in r.getMessage()]
    assert len(lines) == 2, lines
    assert "is failing: did not answer" in lines[0]
    assert "recovered" in lines[1]


def test_the_repeat_filter_is_on_every_library_logger_that_retries() -> None:
    _app()
    for name in ("common.postgres_resilient", "common.neo4j_resilient", "common.db_resilience"):
        assert any(isinstance(f, RepeatFilter) for f in logging.getLogger(name).filters), name
