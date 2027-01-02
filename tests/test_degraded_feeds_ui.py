"""Browser coverage for a failed layout route, a blocked WebSocket, and an empty event log.

The Overview never says nothing needs attention without a reading of the pipelines, says what it
could not load and offers a retry, polls /api/metrics (and says so) while the live feed cannot
connect, and does not present an empty event log as all well.
"""
# mypy: disable-error-code="no-untyped-def"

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
        sign_in(page)
        expect(page.locator("#activityLog .log-empty")).to_contain_text("No changes since this page opened", timeout=10000)
