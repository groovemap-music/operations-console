"""Browser coverage for a failed layout route, a blocked WebSocket, and an empty event log.

The Overview never says nothing needs attention without a reading of the pipelines, says what it
could not load and offers a retry, polls /api/metrics (and says so) while the live feed cannot
connect, and does not present an empty event log as all well.
"""
# mypy: disable-error-code="no-untyped-def"

import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e_console import sign_in


BLOCK_WEBSOCKET = """
window.WebSocket = class {
    static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
    constructor() { this.readyState = 0; setTimeout(() => { this.readyState = 3; this.onclose && this.onclose({ code: 1006 }); }, 20); }
    close() {}
};
"""


@pytest.mark.e2e
class TestDegradedFeedsUi:
    def test_failed_layout_is_named_with_a_retry_and_never_reads_as_calm(self, page: Page, test_server: None) -> None:
        asked: list[str] = []

        def refuse(route: Route) -> None:
            asked.append(route.request.url)
            route.fulfill(status=502, content_type="application/json", body="{}")

        page.route("**/api/topology", refuse)
        sign_in(page)
        failure = page.locator("[data-topology-failure]")
        expect(failure).to_contain_text("could not be read", timeout=10000)
        expect(failure).to_contain_text("502")
        expect(page.locator("#attention-summary")).not_to_have_text("Nothing needs attention")
        expect(page.locator("#platform-health")).to_be_attached()
        before = len(asked)
        page.click("[data-topology-failure] .mx-retry")
        page.wait_for_timeout(500)
        assert len(asked) > before
        page.unroute("**/api/topology")
        expect(failure).to_have_count(0, timeout=10000)

    def test_blocked_websocket_keeps_the_board_live_and_says_it_is_polling(self, page: Page, test_server: None) -> None:
        page.add_init_script(BLOCK_WEBSOCKET)
        metrics: list[str] = []

        def count(route: Route) -> None:
            metrics.append(route.request.url)
            route.continue_()

        page.route("**/api/metrics", count)
        sign_in(page)
        expect(page.locator("#reading-age")).to_contain_text("polling", timeout=20000)
        expect(page.locator("#tab-overview")).to_have_attribute("data-stale", "false")
        expect(page.locator(".status-text")).to_have_attribute("data-feed", "disconnected")
        page.wait_for_timeout(11000)
        assert len(metrics) >= 3

    def test_empty_event_log_does_not_read_as_all_well_while_items_are_down(self, page: Page, test_server: None) -> None:
        # The fake API always answers the audit log with an entry, and the empty text shows only until
        # that answer is drawn. Answer it with no entries, so the empty log is the settled state, and
        # hold the assertion until the answer has gone out.
        audited: list[str] = []

        def no_entries(route: Route) -> None:
            audited.append(route.request.url)
            route.fulfill(status=200, content_type="application/json", body='{"entries": [], "total": 0}')

        def something_down(route: Route) -> None:
            body = route.fetch().json()
            body["databases"] = [
                {"name": "PostgreSQL", "status": "unhealthy", "connection_count": None, "size": None, "error": "refused the connection"}
            ]
            route.fulfill(json=body)

        page.add_init_script(BLOCK_WEBSOCKET)
        page.route("**/admin/api/audit-log*", no_entries)
        page.route("**/api/metrics", something_down)
        sign_in(page)
        expect(page.locator("#attention-summary")).not_to_have_text("Nothing needs attention", timeout=20000)
        empty = page.locator("#activityLog .log-empty")
        expect(empty).to_contain_text("No changes since this page opened", timeout=20000)
        expect(empty).to_contain_text(re.compile(r"\d+ items? needs? attention: see the bar above\."))
        assert audited, "the audit log was never asked for"

    def test_frozen_collector_goes_stale_even_while_polling(self, page: Page, test_server: None) -> None:
        """Every poll answers the same snapshot, so the board must age and say so, not read 'updated 1s ago'."""
        page.add_init_script(BLOCK_WEBSOCKET)
        frozen: dict[str, str] = {}

        def serve_one_snapshot(route: Route) -> None:
            if not frozen:
                frozen["body"] = route.fetch().text()
            route.fulfill(status=200, content_type="application/json", body=frozen["body"])

        page.route("**/api/metrics", serve_one_snapshot)
        sign_in(page)
        expect(page.locator("#tab-overview")).to_have_attribute("data-stale", "true", timeout=30000)
        expect(page.locator("#reading-age")).to_contain_text("no new reading")
        expect(page.locator("#stale-banner")).to_be_visible()

    def test_hung_polls_do_not_pile_up(self, page: Page, test_server: None) -> None:
        page.add_init_script(BLOCK_WEBSOCKET)
        opened: list[str] = []
        calls = {"n": 0}

        def hang_after_first(route: Route) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                route.continue_()
                return
            opened.append(route.request.url)  # Never answered.

        page.route("**/api/metrics", hang_after_first)
        sign_in(page)
        page.wait_for_timeout(13000)
        # One poll every ~9 s at most (5 s tick, 4 s timeout), never several open at once.
        assert len(opened) <= 2


@pytest.mark.e2e
class TestUnansweringDatastoresUi:
    def test_old_figures_are_dated_a_refusal_is_plain_and_the_embeddings_record_is_unreadable(self, page: Page, test_server: None) -> None:
        page.add_init_script(BLOCK_WEBSOCKET)

        def degrade(route: Route) -> None:
            body = route.fetch().json()
            body["databases"] = [
                {
                    "name": "PostgreSQL",
                    "status": "unhealthy",
                    "connection_count": 1,
                    "size": "8.00 MB",
                    "error": "did not answer",
                    "answered_at": "2026-12-25T22:18:52+00:00",
                    "no_answer_seconds": 58.0,
                },
                {"name": "Neo4j", "status": "unhealthy", "connection_count": None, "size": None, "error": "refused the connection"},
            ]
            body["jobs"] = [
                {"name": "schema-init", "monitored": False, "detail": "not monitored here"},
                {"name": "embeddings", "monitored": True, "unreadable": True, "detail": "record unreadable: PostgreSQL is not answering"},
            ]
            route.fulfill(json=body)

        page.route("**/api/metrics", degrade)
        sign_in(page)
        note = page.locator("#postgresql-figures-note")
        expect(note).to_contain_text("Figures as of", timeout=20000)
        expect(note).to_contain_text("the last time PostgreSQL answered")
        expect(page.locator("#neo4j-figures-note")).to_have_text("Neo4j refused the connection.")
        expect(page.locator("#job-embeddings .ph-badge")).to_have_text("Unreadable")
        expect(page.locator("#job-embeddings .ph-detail")).to_have_text("record unreadable: PostgreSQL is not answering")
        expect(page.locator("#job-schema-init .ph-badge")).to_have_text("Not monitored")
