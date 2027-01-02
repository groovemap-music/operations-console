"""A dependency that is down is logged once, again when its cause changes, on recovery, and as a counted reminder.

Regression (F6, F15 of the 100x review): with the dependencies down the console wrote about 160 log
lines a minute, and a stopped PostgreSQL showed four different driver texts in 13 seconds.
"""

import logging
from unittest.mock import AsyncMock, Mock, patch

import pytest

from dashboard import dashboard as console
from dashboard import telemetry as console_telemetry
from dashboard.datastore_errors import LOGIN_REJECTED, NO_ANSWER, REFUSED, plain_datastore_error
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
        ],
    )
    def test_the_same_outage_reads_the_same_whatever_the_driver_said(self, error: Exception, plain: str) -> None:
        assert plain_datastore_error(error) == plain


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
