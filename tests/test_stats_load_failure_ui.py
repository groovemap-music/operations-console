"""Browser coverage for the User Activity and Storage tabs' failed loads.

A failed read (catalog-api's 404 or 5xx, or the console itself unreachable) replaces every
"Loading..." placeholder in the tab with a message that names what failed and the service's
status, never an upstream body. Refresh recovers the tables once the read succeeds.
"""
# mypy: disable-error-code="no-untyped-def"

import pytest
from playwright.sync_api import Page, expect

from tests.e2e_console import fake_catalog, sign_in


SECRET = "do-not-show"
TABS = {
    "users": ("User statistics", "#registrations-body", "2026-12-23"),
    "storage": ("Storage utilization", "#neo4j-nodes-body, #neo4j-rels-body, #postgres-tables-body, #valkey-keys-body", "Artist"),
}
BODIES = {
    "users": ["#registrations-body"],
    "storage": ["#neo4j-nodes-body", "#neo4j-rels-body", "#postgres-tables-body", "#valkey-keys-body"],
}


@pytest.fixture(autouse=True)
def _healthy_fake(test_server: None):
    fake_catalog("stats-failure", {})
    yield
    fake_catalog("stats-failure", {})


def _open(page: Page, tab: str) -> None:
    sign_in(page)
    page.click(f"#tab-btn-{tab}")
    expect(page.locator(f"#tab-{tab}")).to_be_visible()


def _no_placeholder(page: Page, tab: str) -> None:
    for body in BODIES[tab]:
        expect(page.locator(body)).not_to_contain_text("Loading...", timeout=10000)


@pytest.mark.e2e
class TestStatsLoadFailure:
    @pytest.mark.parametrize("tab", ["users", "storage"])
    def test_healthy_reads_fill_the_tables(self, page: Page, tab: str) -> None:
        _open(page, tab)
        _no_placeholder(page, tab)
        expect(page.locator(f"#{tab}-error")).to_be_hidden()

    @pytest.mark.parametrize("tab", ["users", "storage"])
    @pytest.mark.parametrize("status", [404, 500, 503])
    def test_an_upstream_error_replaces_every_placeholder(self, page: Page, tab: str, status: int) -> None:
        fake_catalog("stats-failure", {"status": status})
        _open(page, tab)
        what = TABS[tab][0]
        message = f"{what} could not be loaded: catalog-api answered {status}"
        for body in BODIES[tab]:
            expect(page.locator(body)).to_have_text(message, timeout=10000)
        expect(page.locator(f"#{tab}-error-msg")).to_have_text(message)
        expect(page.locator(f"#tab-{tab}")).not_to_contain_text(SECRET)
        expect(page.locator(f"#tab-{tab}")).not_to_contain_text("Loading...")

    @pytest.mark.parametrize("tab", ["users", "storage"])
    def test_a_network_failure_replaces_every_placeholder(self, page: Page, tab: str) -> None:
        page.route(f"**/admin/api/{'users/stats' if tab == 'users' else 'storage'}", lambda route: route.abort())
        _open(page, tab)
        message = f"{TABS[tab][0]} could not be loaded: could not reach the console server"
        for body in BODIES[tab]:
            expect(page.locator(body)).to_have_text(message, timeout=10000)
        expect(page.locator(f"#{tab}-error-msg")).to_have_text(message)

    @pytest.mark.parametrize("tab", ["users", "storage"])
    def test_refresh_recovers_the_tables(self, page: Page, tab: str) -> None:
        fake_catalog("stats-failure", {"status": 404})
        _open(page, tab)
        expect(page.locator(BODIES[tab][0])).to_contain_text("could not be loaded", timeout=10000)
        fake_catalog("stats-failure", {})
        page.click(f"#{tab}-refresh-btn" if tab == "users" else "#storage-refresh-btn")
        _no_placeholder(page, tab)
        for body in BODIES[tab]:
            expect(page.locator(body)).not_to_contain_text("could not be loaded")
        expect(page.locator(f"#{tab}-error")).to_be_hidden()
        expect(page.locator(TABS[tab][1]).first).to_contain_text(TABS[tab][2])
