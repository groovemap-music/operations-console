"""Browser coverage for failed loads on Extraction History, sync activity, Audit Log and Ledger.

Each tab names what could not be loaded and the service's status (never the upstream body), shows
no "Loading..." under the error, and recovers on Retry or Refresh once the read works again.
"""
# mypy: disable-error-code="no-untyped-def"

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e_console import sign_in


SECRET = "do-not-show"


def _answer(status: int):
    def handler(route: Route) -> None:
        route.fulfill(status=status, content_type="application/json", body=f'{{"detail": "{SECRET}"}}')

    return handler


def _open(page: Page, tab: str) -> None:
    sign_in(page)
    page.click(f"#tab-btn-{tab}")
    expect(page.locator(f"#tab-{tab}")).to_be_visible()


@pytest.mark.e2e
class TestLoadFailureUi:
    def test_extraction_history_shows_the_error_and_retry_recovers(self, page: Page, test_server: None) -> None:
        page.route("**/admin/api/extractions", _answer(502))
        _open(page, "extractions")
        message = "Extraction history could not be loaded: catalog-api answered 502"
        expect(page.locator("#history-error-msg")).to_have_text(message, timeout=10000)
        expect(page.locator("#history-body")).to_have_text(message)
        expect(page.locator("#tab-extractions")).not_to_contain_text(SECRET)
        page.unroute("**/admin/api/extractions")
        page.click("#history-retry-btn")
        expect(page.locator("#history-error")).to_be_hidden(timeout=10000)
        expect(page.locator("#history-body")).not_to_contain_text("could not be loaded")

    def test_sync_activity_shows_the_error_and_retry_recovers(self, page: Page, test_server: None) -> None:
        page.route("**/admin/api/users/sync-activity", _answer(502))
        _open(page, "users")
        expect(page.locator("#sync-error-msg")).to_have_text("Sync activity could not be loaded: catalog-api answered 502", timeout=10000)
        expect(page.locator("#tab-users")).not_to_contain_text(SECRET)
        page.unroute("**/admin/api/users/sync-activity")
        page.click("#sync-retry-btn")
        expect(page.locator("#sync-error")).to_be_hidden(timeout=10000)

    def test_audit_log_replaces_loading_with_the_error(self, page: Page, test_server: None) -> None:
        page.route("**/admin/api/audit-log*", _answer(502))
        _open(page, "audit-log")
        message = "Audit log could not be loaded: catalog-api answered 502"
        expect(page.locator("#al-error-msg")).to_have_text(message, timeout=10000)
        expect(page.locator("#al-table-body")).to_have_text(message)
        expect(page.locator("#tab-audit-log")).not_to_contain_text("Loading...")
        expect(page.locator("#tab-audit-log")).not_to_contain_text(SECRET)

    def test_ledger_replaces_loading_with_the_error(self, page: Page, test_server: None) -> None:
        page.route("**/admin/api/identity/ledger/**", _answer(502))
        _open(page, "ledger")
        message = "Ledger works could not be loaded: catalog-api answered 502"
        expect(page.locator("#ledger-works-error-msg")).to_have_text(message, timeout=10000)
        expect(page.locator("#ledger-works-body")).to_have_text(message)
        expect(page.locator("#ledger-density-error-msg")).to_have_text("Ledger activity could not be loaded: catalog-api answered 502")
        expect(page.locator("#tab-ledger")).not_to_contain_text("Loading...")
        expect(page.locator("#tab-ledger")).not_to_contain_text(SECRET)

    def test_extraction_analysis_says_when_parsing_errors_could_not_be_loaded(self, page: Page, test_server: None) -> None:
        page.route("**/admin/api/extraction-analysis/*/parsing-errors", _answer(502))
        _open(page, "extraction-analysis")
        message = "Parsing errors could not be loaded: catalog-api answered 502"
        expect(page.locator("#ea-error-msg")).to_have_text(message, timeout=10000)
        expect(page.locator("#ea-refresh-label")).to_have_text("Retry")
        expect(page.locator("#ea-rule-tbody")).not_to_be_empty()
        expect(page.locator("#tab-extraction-analysis")).not_to_contain_text(SECRET)
        page.unroute("**/admin/api/extraction-analysis/*/parsing-errors")
        page.click("#ea-refresh-btn")
        expect(page.locator("#ea-error")).to_be_hidden(timeout=10000)

    def test_media_mapping_coverage_gives_the_status(self, page: Page, test_server: None) -> None:
        page.route("**/admin/api/extraction-analysis/*/media-mapping-coverage", _answer(503))
        _open(page, "extraction-analysis")
        expect(page.locator("#ea-media-mapping-unavailable")).to_have_text(
            "Media mapping coverage could not be loaded: catalog-api answered 503", timeout=10000
        )
