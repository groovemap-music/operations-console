"""Browser coverage for ``just dev`` itself: the two demo apps, started as the launcher starts them.

This is the README's first-run path. A developer signs in with the printed account, reads a full board
(no matrix cell, DLQ row or record total "not reported"), purges the 12-message queue and watches it
reach 0 everywhere, replays another, and triggers Discogs and sees the run listed.
"""
# mypy: disable-error-code="no-untyped-def"

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import Page, expect

from tests.dev_server import DevServers, serve
from tests.e2e_console import free_port
from tests.fake_catalog_api import ADMIN_EMAIL, ADMIN_PASSWORD


if TYPE_CHECKING:
    from collections.abc import Iterator


ARTISTS_DLQ = "groovemap-discogs-graphinator-artists.dlq"
RELEASES_DLQ = "groovemap-musicbrainz-brainzgraphinator-releases.dlq"


# One demo per test: the purge, replay and trigger tests change the fake's queues and runs, so a shared
# demo made the result depend on the order the tests ran in.
@pytest.fixture
def demo() -> Iterator[DevServers]:
    with serve(port=free_port(), catalog_port=free_port()) as servers:
        yield servers


def sign_in_to_demo(page: Page, demo: DevServers) -> None:
    page.goto(demo.console_url, wait_until="domcontentloaded", timeout=10000)
    page.fill("#login-email", ADMIN_EMAIL)
    page.fill("#login-password", ADMIN_PASSWORD)
    page.click("#login-btn")
    expect(page.locator("#console-view")).to_be_visible(timeout=10000)


def dlq_depth(page: Page, queue: str):
    return page.locator(f'#dlq-list [data-dlq-queue="{queue}"] [data-dlq-depth]')


def open_dlq_tab(page: Page) -> None:
    page.click("#tab-btn-dlq")
    expect(dlq_depth(page, ARTISTS_DLQ)).to_be_visible(timeout=10000)


@pytest.mark.e2e
class TestDemoBoard:
    def test_nothing_reads_not_reported_and_each_extractor_shows_a_total(self, page: Page, demo: DevServers) -> None:
        sign_in_to_demo(page, demo)
        for extractor in ("discogs-extractor-discogs", "musicbrainz-extractor-musicbrainz"):
            expect(page.locator(f"#{extractor}-total-records")).to_have_text(re.compile(r"^[\d,]+$"), timeout=15000)
        expect(page.locator("#tab-overview")).not_to_contain_text("not reported")
        open_dlq_tab(page)
        expect(page.locator("#dlq-list")).not_to_contain_text("not reported")
        expect(page.locator("#dlq-list")).not_to_contain_text("unavailable")
        expect(dlq_depth(page, ARTISTS_DLQ)).to_have_text("12 messages")
        expect(dlq_depth(page, RELEASES_DLQ)).to_have_text("3 messages")


@pytest.mark.e2e
class TestDemoActions:
    def test_a_purge_brings_the_queue_to_zero_on_every_view(self, page: Page, demo: DevServers) -> None:
        sign_in_to_demo(page, demo)
        open_dlq_tab(page)
        expect(dlq_depth(page, ARTISTS_DLQ)).to_have_text("12 messages")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator(f'#dlq-list [data-dlq-queue="{ARTISTS_DLQ}"] [data-dlq-action="purge"]').click()
        expect(page.locator("#toast")).to_contain_text(f"Purged 12 message(s) from {ARTISTS_DLQ}", timeout=10000)
        expect(dlq_depth(page, ARTISTS_DLQ)).to_have_text("0 messages", timeout=15000)
        # The other queue is untouched, and the Overview no longer flags the emptied one.
        expect(dlq_depth(page, RELEASES_DLQ)).to_have_text("3 messages")
        page.click("#tab-btn-overview")
        expect(page.locator("#attention-list")).not_to_contain_text("graphinator-artists", timeout=15000)

    def test_a_replay_moves_the_count(self, page: Page, demo: DevServers) -> None:
        sign_in_to_demo(page, demo)
        open_dlq_tab(page)
        expect(dlq_depth(page, RELEASES_DLQ)).to_have_text("3 messages", timeout=15000)
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator(f'#dlq-list [data-dlq-queue="{RELEASES_DLQ}"] [data-dlq-action="replay"]').click()
        expect(page.locator("#toast")).to_contain_text("Replayed 3 message(s)", timeout=10000)
        expect(dlq_depth(page, RELEASES_DLQ)).to_have_text("0 messages", timeout=15000)

    def test_a_trigger_lists_the_run(self, page: Page, demo: DevServers) -> None:
        sign_in_to_demo(page, demo)
        page.click("#tab-btn-extractions")
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("#trigger-discogs-btn")
        expect(page.locator("#toast")).to_contain_text("Discogs extraction triggered successfully", timeout=10000)
        expect(page.locator("#history-body tr").first).to_contain_text("running", timeout=10000)
