"""Phone-width layout: every tab fits a 320 px and a 390 px screen, and nothing overlaps.

The 2026-12-14 ship-readiness review found the console unusable on a phone. Card headers held their
title and controls on one line and pushed the page sideways (Audit Log 453 px wide at 390, with
Refresh outside its card), the Overview's datastore grid kept two columns so the System Event Log
covered the Neo4j and PostgreSQL cards, the Queue Trends tiles crushed five columns into 320 px,
two consumer names collided in the MusicBrainz matrix at 320, and each DLQ row's Purge was a
25 px tall target. These tests measure the rendered page at the review's viewports.
"""
# mypy: disable-error-code="no-untyped-def"

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e_console import sign_in
from tests.test_dashboard_ui import LAYOUT_FAULTS


SMALL_PHONE = {"width": 320, "height": 568}
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
TABS = ["overview", "extractions", "dlq", "users", "storage", "queue-trends", "system-health", "audit-log", "extraction-analysis", "ledger"]  # fmt: skip

# How far the page scrolls sideways, and every visible element that reaches past the right edge of
# the screen without a scrolling (or clipping) ancestor to hold it.
OVERFLOW = """
() => {
  const page = document.documentElement;
  const width = page.clientWidth;
  const held = (el) => {
    for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
      if (getComputedStyle(a).overflowX !== 'visible') return true;
    }
    return false;
  };
  const past = [...document.body.querySelectorAll('*')]
    .filter((el) => el.offsetParent !== null && !held(el) && el.getBoundingClientRect().right > width + 1)
    .map((el) => el.id || `${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]}`);
  return { overflow: Math.max(0, page.scrollWidth - width), past: past.slice(0, 5) };
}
"""


# The datastore cards, their status labels, and the System Event Log card, all read in one layout pass
# so the matrix and platform rows filling in above them cannot shift one box between two reads.
OVERVIEW_BOXES = """
() => {
  const rect = (el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y + scrollY, width: r.width, height: r.height }; };
  return {
    neo4j: rect(document.getElementById('db-neo4j')),
    postgresql: rect(document.getElementById('db-postgresql')),
    neo4jStatus: rect(document.getElementById('neo4j-status-badge')),
    postgresqlStatus: rect(document.getElementById('postgresql-status-badge')),
    log: rect(document.getElementById('activityLog').parentElement),
  };
}
"""


# The two MusicBrainz consumer columns, read in one layout pass once both are drawn and shown. A pipeline
# section stays hidden until the first live reading reports it, and the matrix text is in the page
# before that, so the readiness test is on the rendered box, not on the text. Returns null (so the wait
# goes on) until both boxes have a size; a consumer that never appears, or stays hidden, times out.
MATRIX_CONSUMER_BOXES = """
() => {
  const rect = (id) => {
    const el = document.getElementById(id);
    if (!el || el.offsetParent === null) return null;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 ? { x: r.x, y: r.y + scrollY, width: r.width, height: r.height } : null;
  };
  const graphinator = rect('service-brainzgraphinator');
  const tableinator = rect('service-brainztableinator');
  return graphinator && tableinator ? { graphinator, tableinator } : null;
}
"""


def matrix_consumer_boxes(page: Page) -> dict[str, dict[str, float]]:
    """Both MusicBrainz consumer columns' boxes, from the same layout pass, once they are on screen."""
    boxes = page.wait_for_function(MATRIX_CONSUMER_BOXES, timeout=10000).json_value()
    assert isinstance(boxes, dict)
    return boxes


def overview_boxes(page: Page) -> dict[str, dict[str, float]]:
    """The Overview's datastore and event log boxes once the datastore statistics have loaded."""
    expect(page.locator("#neo4j-nodes")).not_to_have_text("—", timeout=10000)
    expect(page.locator("#postgresql-status-badge")).not_to_have_text("Unknown", timeout=10000)
    return page.evaluate(OVERVIEW_BOXES)


def open_tab(page: Page, tab: str) -> None:
    page.click(f"#tab-btn-{tab}")
    expect(page.locator(f"#tab-{tab}")).to_be_visible(timeout=10000)
    # Each tab fetches its data when it opens (its spinner shows until the answer is drawn); measure
    # what it draws, not the empty shell. The live feed keeps polling, so the network never idles.
    page.wait_for_function(
        "(tab) => ![...document.querySelectorAll(`#tab-${tab} .animate-spin`)].some((el) => el.offsetParent !== null)",
        arg=tab,
        timeout=10000,
    )


# Playwright reports a box's size as the difference of two float coordinates, so a true 44 px box
# can read 43.99976 (Firefox, rows far down the page). The page's own height is exactly 44 px
# (getBoundingClientRect and computed style agree), so allow for float rounding only: 0.01 px.
TOUCH_TARGET_ROUNDING = 0.01


def box(page: Page, selector: str) -> dict[str, float]:
    found = page.locator(selector).bounding_box()
    assert found is not None, selector
    return found


def overlaps(a: dict[str, float], b: dict[str, float]) -> bool:
    return a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"] and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestPhoneLayout:
    @pytest.mark.parametrize("viewport", [SMALL_PHONE, PHONE], ids=["320", "390"])
    def test_no_tab_scrolls_sideways(self, page: Page, viewport: dict[str, int]) -> None:
        """Every tab fits the screen's width; wide tables scroll inside their own card."""
        page.set_viewport_size(viewport)
        sign_in(page)
        faults = {}
        for tab in TABS:
            open_tab(page, tab)
            measured = page.evaluate(OVERFLOW)
            if measured["overflow"] or measured["past"]:
                faults[tab] = measured
        assert faults == {}

    @pytest.mark.parametrize("viewport", [SMALL_PHONE, PHONE], ids=["320", "390"])
    def test_dlq_purge_and_replay_are_whole_touch_targets_on_screen(self, page: Page, viewport: dict[str, int]) -> None:
        """Each row's Purge and Replay are 44 px tall, inside the screen, and apart from each other."""
        page.set_viewport_size(viewport)
        sign_in(page)
        open_tab(page, "dlq")
        rows = page.locator("#dlq-list [data-dlq-queue]")
        expect(rows.first).to_be_visible()
        for i in range(rows.count()):
            row = rows.nth(i)
            purge = row.locator('[data-dlq-action="purge"]').bounding_box()
            replay = row.locator('[data-dlq-action="replay"]').bounding_box()
            assert purge is not None and replay is not None
            for button in (purge, replay):
                assert button["height"] >= 44 - TOUCH_TARGET_ROUNDING
                assert button["width"] >= 44 - TOUCH_TARGET_ROUNDING
                assert button["x"] >= 0 and button["x"] + button["width"] <= viewport["width"]
            assert not overlaps(purge, replay)

    def test_dlq_buttons_stay_compact_on_desktop(self, page: Page) -> None:
        """The 44 px targets are a phone rule: on a desktop each row stays one dense line."""
        page.set_viewport_size(DESKTOP)
        sign_in(page)
        open_tab(page, "dlq")
        purge = page.locator('#dlq-list [data-dlq-action="purge"]').first.bounding_box()
        assert purge is not None
        assert purge["height"] < 44

    @pytest.mark.parametrize("viewport", [SMALL_PHONE, PHONE], ids=["320", "390"])
    def test_overview_event_log_sits_below_the_datastore_cards(self, page: Page, viewport: dict[str, int]) -> None:
        """One column on a phone: the System Event Log covers neither datastore card nor its status."""
        page.set_viewport_size(viewport)
        sign_in(page)
        boxes = overview_boxes(page)
        log = boxes["log"]
        for card in ("neo4j", "postgresql", "neo4jStatus", "postgresqlStatus"):
            assert not overlaps(boxes[card], log), card
            assert boxes[card]["x"] + boxes[card]["width"] <= viewport["width"], card
        assert log["y"] >= boxes["postgresql"]["y"] + boxes["postgresql"]["height"]

    def test_overview_event_log_stays_beside_the_datastore_cards_on_desktop(self, page: Page) -> None:
        """From md up the datastore cards and the event log keep their two columns."""
        page.set_viewport_size(DESKTOP)
        sign_in(page)
        boxes = overview_boxes(page)
        assert boxes["log"]["x"] >= boxes["neo4j"]["x"] + boxes["neo4j"]["width"]
        assert boxes["log"]["y"] < boxes["neo4j"]["y"] + boxes["neo4j"]["height"]

    def test_matrix_consumer_names_fit_at_320(self, page: Page) -> None:
        """At 320 px a two-consumer pipeline stacks, so Brainzgraphinator and Brainztableinator stay whole and apart."""
        page.set_viewport_size(SMALL_PHONE)
        sign_in(page)
        for pipeline in ("discogs", "musicbrainz"):
            expect(page.locator(f'[data-matrix="{pipeline}"]')).to_have_class(re.compile(r"\bmx-stacked\b"))
        expect(page.locator("#musicbrainz-brainzgraphinator-releases-cell .mx-cname")).to_have_text("Brainzgraphinator")
        boxes = matrix_consumer_boxes(page)
        assert not overlaps(boxes["graphinator"], boxes["tableinator"])
        assert page.evaluate(LAYOUT_FAULTS) == {"overflow": 0, "broken": [], "spills": []}

        # A 390 px phone has room for both columns: the grid stays a grid.
        page.set_viewport_size(PHONE)
        expect(page.locator('[data-matrix="musicbrainz"]')).not_to_have_class(re.compile(r"mx-stacked"))
        assert page.evaluate(LAYOUT_FAULTS) == {"overflow": 0, "broken": [], "spills": []}

    @pytest.mark.parametrize("viewport", [SMALL_PHONE, PHONE], ids=["320", "390"])
    def test_audit_log_header_wraps_inside_its_card(self, page: Page, viewport: dict[str, int]) -> None:
        """The filter and Refresh drop under the title instead of hanging outside the card."""
        page.set_viewport_size(viewport)
        sign_in(page)
        open_tab(page, "audit-log")
        card = box(page, "#tab-audit-log > section")
        for control in ("#al-action-filter", "#al-refresh-btn"):
            found = box(page, control)
            assert found["x"] >= card["x"]
            assert found["x"] + found["width"] <= card["x"] + card["width"], control

    def test_storage_count_columns_are_not_clipped_at_320(self, page: Page) -> None:
        """Neo4j's label and relationship tables fit their card, so the Count column is readable."""
        page.set_viewport_size(SMALL_PHONE)
        sign_in(page)
        open_tab(page, "storage")
        body = box(page, "#storage-neo4j-body")
        for table in ("#neo4j-nodes-body", "#neo4j-rels-body"):
            found = page.locator(table).locator("xpath=ancestor::table[1]").bounding_box()
            assert found is not None
            assert found["x"] + found["width"] <= body["x"] + body["width"], table
