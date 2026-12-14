"""Browser coverage that the console loads and signs in with no third-party host reachable.

The console page used to pull Chart.js, Luxon, its Chart.js adapter and its fonts from public
CDNs, as parser-blocking ``<script>`` and stylesheet tags in ``<head>``. When one of those hosts
stalled, ``DOMContentLoaded`` waited on it: CI run 47741790875 lost 30 s to a timed-out
``cdn.jsdelivr.net`` request while the console itself answered ``GET /`` in 8 ms, and the
sign-in navigation timed out. Everything the page needs is now served by the console itself, so
an unreachable internet cannot delay or break it.
"""
# mypy: disable-error-code="no-untyped-def"

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e_console import sign_in


LOCAL_HOSTS = {"localhost", "127.0.0.1"}
BROWSER_PACKAGES = json.loads((Path(__file__).resolve().parents[1] / "package.json").read_text())["devDependencies"]


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestConsoleWithoutTheInternet:
    def test_sign_in_completes_while_every_other_host_hangs(self, page: Page) -> None:
        """Off-host requests are held open, never answered, the way a stalled CDN behaves."""
        held: list[str] = []

        def hang(route: Route) -> None:
            held.append(route.request.url)  # Neither fulfilled nor aborted: the request stays pending.

        page.route(lambda url: urlsplit(url).hostname not in LOCAL_HOSTS, hang)
        sign_in(page)
        expect(page.locator("#console-view")).to_be_visible()
        assert held == [], f"the console page requested third-party hosts: {held}"

    def test_charts_render_from_the_console_s_own_chart_library(self, page: Page) -> None:
        """Chart.js, Luxon and the time-scale adapter are the console's own same-origin files."""
        page.route(lambda url: urlsplit(url).hostname not in LOCAL_HOSTS, lambda route: route.abort())
        sign_in(page)
        # Chart.js's own date adapter throws "not implemented"; the Luxon one formats the time scale's ticks.
        assert (
            page.evaluate("() => { try { return new Chart._adapters._date({ zone: 'UTC' }).format(0, 'yyyy'); } catch { return null; } }") == "1970"
        )
        assert page.evaluate("() => Chart.version") == BROWSER_PACKAGES["chart.js"]
        assert page.evaluate("() => luxon.VERSION") == BROWSER_PACKAGES["luxon"]
