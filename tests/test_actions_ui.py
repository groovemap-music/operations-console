"""Browser coverage for the two headline actions, from click to catalog-api's answer.

A trigger and a purge each run the whole path: the confirm, the console's own proxy route (session gate,
console header, audit), the fake catalog-api's copy of catalog-api's route, and the toast built from its
response. The fake records what it received, so a test proves the upstream saw the request, not only that
the page said so. They also pin the catalog-api response fields the page reads: a purge that says "0" because
the field was renamed would fail here.
"""
# mypy: disable-error-code="no-untyped-def"

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_console import CATALOG_URL, fake_catalog, freeze_live_feed, sign_in


QUEUE = "groovemap-discogs-graphinator-artists.dlq"

ARTISTS_DLQ_READING = f"""
() => window.dashboard.updateDashboard({{
  timestamp: new Date().toISOString(),
  databases: [],
  pipelines: {{
    discogs: {{ services: [], queues_available: true, queues: [
      {{ name: '{QUEUE}', messages: 12, messages_ready: 12, messages_unacknowledged: 0, consumers: 0, message_rate: 0, ack_rate: 0 }},
    ] }},
    musicbrainz: {{ services: [], queues: [], queues_available: false }},
  }},
}})
"""


@pytest.fixture(autouse=True)
def reset_actions():
    """Leave no triggered run or purge behind for the tests that read the extraction history."""
    yield
    fake_catalog("actions")


def received() -> dict:
    """What the fake catalog-api was asked to do since the test reset it."""
    return httpx.get(f"{CATALOG_URL}/__fake__/actions", timeout=5.0).json()


def accept_next_confirm(page: Page) -> list[str]:
    seen: list[str] = []
    page.once("dialog", lambda dialog: (seen.append(dialog.message), dialog.accept()))
    return seen


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestTrigger:
    @pytest.mark.parametrize(
        ("source", "button", "label"), [("discogs", "trigger-discogs-btn", "Discogs"), ("musicbrainz", "trigger-musicbrainz-btn", "MusicBrainz")]
    )
    def test_a_confirmed_trigger_reaches_catalog_api_and_the_run_is_listed(self, page: Page, source: str, button: str, label: str) -> None:
        fake_catalog("actions")
        sign_in(page)
        page.click("#tab-btn-extractions")
        seen = accept_next_confirm(page)
        page.click(f"#{button}")
        expect(page.locator("#toast")).to_contain_text(f"{label} extraction triggered successfully", timeout=10000)
        assert seen and f"Trigger the {label} extraction?" in seen[0]
        assert [call["source"] for call in received()["triggers"]] == [source]
        row = page.locator("#history-body tr").first
        expect(row).to_contain_text(source, timeout=10000)
        expect(row).to_contain_text("running")
        expect(page.locator("#extraction-status")).to_have_text("running")

    def test_a_busy_extractor_is_reported_as_the_upstream_answer(self, page: Page) -> None:
        fake_catalog("actions", {"trigger_mode": "busy"})
        sign_in(page)
        page.click("#tab-btn-extractions")
        accept_next_confirm(page)
        page.click("#trigger-discogs-btn")
        expect(page.locator("#toast")).to_contain_text("Extraction already in progress", timeout=10000)
        assert len(received()["triggers"]) == 1


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestPurge:
    def purge_queue(self, page: Page) -> list[str]:
        sign_in(page)
        page.click("#tab-btn-dlq")
        freeze_live_feed(page)
        page.evaluate(ARTISTS_DLQ_READING)
        row = page.locator(f'#dlq-list [data-dlq-queue="{QUEUE}"]')
        expect(row.locator("[data-dlq-depth]")).to_have_text("12 messages", timeout=10000)
        seen = accept_next_confirm(page)
        row.locator('[data-dlq-action="purge"]').click()
        return seen

    def test_a_confirmed_purge_reports_the_count_catalog_api_sent(self, page: Page) -> None:
        fake_catalog("actions")
        fake_catalog("dlq", {"parked": 12, "mode": "ok"})
        seen = self.purge_queue(page)
        expect(page.locator("#toast")).to_contain_text(f"Purged 12 message(s) from {QUEUE}", timeout=10000)
        assert seen and seen[0].startswith(f"Purge {QUEUE}?")
        assert received()["purges"] == [{"queue": QUEUE, "admin": "admin@example.com"}]
        assert received()["parked"] == 0

    def test_a_broker_failure_is_reported_not_swallowed(self, page: Page) -> None:
        fake_catalog("actions", {"purge_mode": "broker-down"})
        fake_catalog("dlq", {"parked": 12, "mode": "ok"})
        self.purge_queue(page)
        expect(page.locator("#toast")).to_contain_text(f"Purge of {QUEUE} failed", timeout=10000)
        expect(page.locator("#toast")).to_contain_text("RabbitMQ unreachable")
        assert received()["parked"] == 12


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestTabsThatNeededAnUpstream:
    """Tabs that opened in an error state in the demo because nothing answered their reads."""

    @pytest.mark.parametrize(
        ("tab", "error", "read"),
        [
            ("queue-trends", "#qt-error", "**/api/history/queues*"),
            ("system-health", "#sh-error", "**/api/history/health*"),
            ("extraction-analysis", "#ea-error", "**/extraction-analysis/versions"),
        ],
    )
    def test_the_tab_opens_without_an_error(self, page: Page, tab: str, error: str, read: str) -> None:
        sign_in(page)
        with page.expect_response(read) as answer:
            page.click(f"#tab-btn-{tab}")
        assert answer.value.status == 200
        page.wait_for_timeout(500)
        expect(page.locator(error)).to_be_hidden()

    def test_extraction_analysis_loads_the_version_and_its_report(self, page: Page) -> None:
        sign_in(page)
        page.click("#tab-btn-extraction-analysis")
        expect(page.locator("#ea-version-select")).to_have_value("20261201", timeout=10000)
        expect(page.locator("#ea-rule-tbody")).to_contain_text("missing-name", timeout=10000)
