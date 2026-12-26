"""Browser coverage for the DLQ Management tab: each queue's depth, and its Replay button.

Replay sits beside Purge for each dead-letter queue. The console asks the operator to confirm, posts
to its own ``/admin/api/dlq/replay/{queue}`` proxy, and reports catalog-api's answer: how many messages
moved and how many remain, or why nothing (409) or only part (502) moved. It runs against the standalone
fake catalog-api, never a real deployment.

Each row also shows its queue's depth from the live reading the Overview draws, both confirms carry
that count, and both buttons are disabled while a live reading says the queue is empty.
"""
# mypy: disable-error-code="no-untyped-def"

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_console import CATALOG_URL, fake_catalog, freeze_live_feed, sign_in


def open_dlq_tab(page: Page) -> None:
    sign_in(page)
    page.click("#tab-btn-dlq")
    expect(page.locator("#dlq-list")).to_be_visible(timeout=10000)
    expect(page.locator("#dlq-list button", has_text="Replay").first).to_be_visible(timeout=10000)


def replay_first_queue(page: Page, *, accept: bool = True) -> str:
    """Click the first Replay button; return the confirm text the operator saw."""
    seen: list[str] = []

    def on_dialog(dialog) -> None:
        seen.append(dialog.message)
        dialog.accept() if accept else dialog.dismiss()

    page.once("dialog", on_dialog)
    page.locator("#dlq-list button", has_text="Replay").first.click()
    return seen[0] if seen else ""


# One reading over the frozen live feed: Discogs reports two of its DLQs, one holding 12 messages and
# one empty; MusicBrainz's broker scrape failed.
DLQ_READING = """
() => window.dashboard.updateDashboard({
  timestamp: new Date().toISOString(),
  databases: [],
  pipelines: {
    discogs: { services: [], queues_available: true, queues: [
      { name: 'groovemap-discogs-graphinator-artists.dlq', messages: 12, messages_ready: 12, messages_unacknowledged: 0, consumers: 0, message_rate: 0, ack_rate: 0 },
      { name: 'groovemap-discogs-graphinator-labels.dlq', messages: 0, messages_ready: 0, messages_unacknowledged: 0, consumers: 0, message_rate: 0, ack_rate: 0 },
    ] },
    musicbrainz: { services: [], queues: [], queues_available: false },
  },
})
"""


def dlq_row(page: Page, queue: str):
    return page.locator(f'#dlq-list [data-dlq-queue="{queue}"]')


def declined_confirm_text(page: Page, button) -> str:
    """Click ``button``, decline its confirm, and return the confirm's text."""
    seen: list[str] = []

    def on_dialog(dialog) -> None:
        seen.append(dialog.message)
        dialog.dismiss()

    page.once("dialog", on_dialog)
    button.click()
    page.wait_for_timeout(200)
    return seen[0] if seen else ""


def replays() -> dict:
    return httpx.get(f"{CATALOG_URL}/__fake__/dlq-replays", timeout=5.0).json()


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestDlqReplayButton:
    def test_every_queue_has_replay_beside_purge(self, page: Page) -> None:
        open_dlq_tab(page)
        replay = page.locator("#dlq-list button", has_text="Replay")
        purge = page.locator("#dlq-list button", has_text="Purge")
        expect(replay).not_to_have_count(0)
        expect(replay).to_have_count(purge.count())

    def test_replay_confirms_then_reports_moved_and_remaining(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 97, "mode": "ok"})
        open_dlq_tab(page)
        confirm_text = replay_first_queue(page)
        assert "Replay" in confirm_text
        expect(page.locator("#toast")).to_contain_text("Replayed 97 message(s)", timeout=10000)
        expect(page.locator("#toast")).to_contain_text("0 remaining")
        assert replays()["parked"] == 0
        assert len(replays()["calls"]) == 1

    def test_declining_the_confirm_sends_nothing(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 4, "mode": "ok"})
        open_dlq_tab(page)
        replay_first_queue(page, accept=False)
        page.wait_for_timeout(500)
        assert replays() == {"calls": [], "parked": 4}

    def test_missing_work_queue_says_nothing_moved(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 5, "mode": "work-queue-missing"})
        open_dlq_tab(page)
        replay_first_queue(page)
        expect(page.locator("#toast")).to_contain_text("Work queue", timeout=10000)
        expect(page.locator("#toast")).to_contain_text("nothing was moved")
        assert replays()["parked"] == 5

    def test_partial_replay_shows_the_exact_moved_and_remaining_counts(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 5, "mode": "partial"})
        open_dlq_tab(page)
        replay_first_queue(page)
        expect(page.locator("#toast")).to_contain_text("Partial replay of", timeout=10000)
        expect(page.locator("#toast")).to_contain_text("2 moved, 3 still parked")
        assert replays()["parked"] == 3

    def test_partial_replay_with_unknown_depth_says_so(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 5, "mode": "partial-unknown"})
        open_dlq_tab(page)
        replay_first_queue(page)
        expect(page.locator("#toast")).to_contain_text("2 moved", timeout=10000)
        expect(page.locator("#toast")).to_contain_text("remaining depth is unknown")
        assert replays()["parked"] == 3

    def test_legacy_partial_replay_still_reports_the_prose_count(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 5, "mode": "partial-legacy"})
        open_dlq_tab(page)
        replay_first_queue(page)
        expect(page.locator("#toast")).to_contain_text("Partial replay", timeout=10000)
        expect(page.locator("#toast")).to_contain_text("2 message(s) moved")
        expect(page.locator("#toast")).to_contain_text("stay parked")
        assert replays()["parked"] == 3


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestDlqDepth:
    def test_rows_show_the_live_depth_and_an_empty_queue_cannot_be_acted_on(self, page: Page) -> None:
        open_dlq_tab(page)
        freeze_live_feed(page)
        page.evaluate(DLQ_READING)
        artists = dlq_row(page, "groovemap-discogs-graphinator-artists.dlq")
        labels = dlq_row(page, "groovemap-discogs-graphinator-labels.dlq")
        expect(artists.locator("[data-dlq-depth]")).to_have_text("12 messages")
        expect(labels.locator("[data-dlq-depth]")).to_have_text("0 messages")
        expect(dlq_row(page, "groovemap-musicbrainz-brainzgraphinator-artists.dlq").locator("[data-dlq-depth]")).to_have_text("unavailable")
        expect(labels.locator('[data-dlq-action="purge"]')).to_be_disabled()
        expect(labels.locator('[data-dlq-action="replay"]')).to_be_disabled()
        expect(artists.locator('[data-dlq-action="purge"]')).to_be_enabled()
        expect(artists.locator('[data-dlq-action="replay"]')).to_be_enabled()

    def test_both_confirms_say_how_many_messages(self, page: Page) -> None:
        fake_catalog("dlq", {"parked": 12, "mode": "ok"})
        open_dlq_tab(page)
        freeze_live_feed(page)
        page.evaluate(DLQ_READING)
        artists = dlq_row(page, "groovemap-discogs-graphinator-artists.dlq")
        expect(artists.locator("[data-dlq-depth]")).to_have_text("12 messages")
        for action in ("purge", "replay"):
            text = declined_confirm_text(page, artists.locator(f'[data-dlq-action="{action}"]'))
            assert "It held 12 messages at the last reading" in text, (action, text)
        assert replays() == {"calls": [], "parked": 12}
