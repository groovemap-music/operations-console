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

from tests.e2e_console import fake_catalog, freeze_live_feed, sign_in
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


PHONE_375 = {"width": 375, "height": 667}
READABLE_PHONES = [SMALL_PHONE, PHONE_375, PHONE]
READABLE_IDS = ["320", "375", "390"]
MIN_TEXT_PX = 12
MIN_TARGET_PX = 44

# Every visible text node set in type smaller than 12 px, by the element that holds it.
SMALL_TEXT = """
(min) => {
  const small = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const el = node.parentElement;
    if (!node.textContent.trim() || !el || el.closest('canvas, script, style, [hidden]')) continue;
    const style = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    if (style.display === 'none' || style.visibility === 'hidden' || box.width < 2 || box.height < 2) continue;
    if (el.offsetParent === null && style.position !== 'fixed') continue;
    const size = parseFloat(style.fontSize);
    if (size < min) small.push(`${size}px ${el.id || String(el.className).split(' ')[0] || el.tagName}: ${node.textContent.trim().slice(0, 24)}`);
  }
  return small;
}
"""

# The boxes of everything on the Overview a finger presses, and the first data on the screen.
PHONE_TARGETS = """
() => {
  const rect = (el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y + scrollY, width: r.width, height: r.height }; };
  const found = {};
  const add = (name, el) => { if (el && el.offsetParent !== null) found[name] = rect(el); };
  add('theme', document.getElementById('theme-toggle'));
  add('logout', document.getElementById('logout-btn'));
  add('attention-toggle', document.getElementById('attention-toggle'));
  add('attention-more', document.getElementById('attention-more'));
  document.querySelectorAll('#tab-bar .tab-btn').forEach((el) => add(`tab ${el.dataset.tab}`, el));
  document.querySelectorAll('.ov-view-btn').forEach((el) => add(`view ${el.textContent.trim()}`, el));
  add('source link', document.getElementById('source-legal-link'));
  return found;
}
"""

FIRST_DATA = """
() => {
  const cell = [...document.querySelectorAll('#pipelines .mx-cell')].find((el) => el.offsetParent !== null);
  const bottom = (el) => (el && el.offsetParent !== null ? el.getBoundingClientRect().bottom : null);
  return { cell: bottom(cell), cellText: cell ? cell.textContent.trim().slice(0, 30) : null, height: window.innerHeight };
}
"""


def overview_ready(page: Page) -> None:
    """The Overview once its first reading and its matrix are drawn."""
    expect(page.locator("#pipelines .mx-cell").first).to_be_visible(timeout=10000)


# Two attention items drawn over the matrix the live reading filled, as the bar reads on a real stack with
# two things wrong; the reading itself is left as it is.
ATTENTION_OVER_DATA = """
() => window.dashboard._renderAttention([
  { id: 'a', severity: 'crit', kind: 'service', text: 'catalog-api: no answer within 3s', target: { type: 'grafana', url: 'https://grafana.invalid/a' } },
  { id: 'b', severity: 'warn', kind: 'service', text: 'exporter-03: no answer within 3s', target: { type: 'grafana', url: 'https://grafana.invalid/b' } },
])
"""


def show_items_over_data(page: Page, viewport: dict[str, int]) -> None:
    """Sign in, let the matrix draw from the live reading, then show the attention bar over it."""
    page.set_viewport_size(viewport)
    sign_in(page)
    overview_ready(page)
    freeze_live_feed(page)
    page.evaluate(ATTENTION_OVER_DATA)
    expect(page.locator("#attention-toggle")).to_be_visible()


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestPhoneReadability:
    @pytest.mark.parametrize("viewport", READABLE_PHONES, ids=READABLE_IDS)
    def test_no_overview_text_is_smaller_than_12px(self, page: Page, viewport: dict[str, int]) -> None:
        """Status words, card labels and ages are read at arm's length: 12 px at the least."""
        show_items_over_data(page, viewport)
        # The datastore cards' notes under their figures are hidden until a datastore is stale or unreadable.
        page.evaluate(
            "() => ['neo4j', 'postgresql'].forEach((db) => { const note = document.getElementById(`${db}-figures-note`); note.hidden = false; note.textContent = 'Figures from 10:30 AM, not live.'; })"
        )
        assert page.evaluate(SMALL_TEXT, MIN_TEXT_PX) == []

    @pytest.mark.parametrize("viewport", READABLE_PHONES, ids=READABLE_IDS)
    def test_touch_targets_are_44px_and_apart(self, page: Page, viewport: dict[str, int]) -> None:
        """Logout, theme, the attention toggle, every tab, the view switch and the footer link are whole 44 px targets."""
        show_items_over_data(page, viewport)
        targets = page.evaluate(PHONE_TARGETS)
        assert {"theme", "logout", "attention-toggle", "view Matrix", "view Run progress", "source link", "tab overview", "tab ledger"} <= set(
            targets
        )
        small = {
            name: (round(t["width"], 1), round(t["height"], 1))
            for name, t in targets.items()
            if t["width"] < MIN_TARGET_PX - TOUCH_TARGET_ROUNDING or t["height"] < MIN_TARGET_PX - TOUCH_TARGET_ROUNDING
        }
        assert small == {}
        names = list(targets)
        touching = [(a, b) for i, a in enumerate(names) for b in names[i + 1 :] if overlaps(targets[a], targets[b])]
        assert touching == []
        for name in ("theme", "logout", "attention-toggle"):
            assert targets[name]["x"] >= 0
            assert targets[name]["x"] + targets[name]["width"] <= viewport["width"], name

    @pytest.mark.parametrize("viewport", READABLE_PHONES, ids=READABLE_IDS)
    def test_the_first_screen_holds_real_data(self, page: Page, viewport: dict[str, int]) -> None:
        """A matrix cell, with its queue depth, is wholly on the first screen."""
        show_items_over_data(page, viewport)
        first = page.evaluate(FIRST_DATA)
        assert first["cell"] is not None and first["cell"] <= first["height"], first

    def test_the_legend_folds_behind_a_button_on_a_phone_and_stays_open_on_a_desktop(self, page: Page) -> None:
        page.set_viewport_size(SMALL_PHONE)
        sign_in(page)
        overview_ready(page)
        legend = page.locator("#pipelines [data-matrix-legend]")
        toggle = page.locator("#ov-legend-btn")
        expect(toggle).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(legend).to_be_hidden()
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(legend).to_be_visible()
        toggle.click()
        expect(legend).to_be_hidden()

        page.set_viewport_size(DESKTOP)
        expect(toggle).to_be_hidden()
        expect(legend).to_be_visible()


LEDGER_WORK_FIELDS = ["Work", "Providers", "Editions", "Evented", "Repaired", "Disagreements", "First event", "Last event"]


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestPhoneLedger:
    @pytest.mark.parametrize("viewport", [SMALL_PHONE, PHONE_375, PHONE], ids=READABLE_IDS)
    def test_each_work_is_a_card_showing_every_field(self, page: Page, viewport: dict[str, int]) -> None:
        """No column is clipped or scrolled to: the id wraps, and each figure sits beside its label."""
        page.set_viewport_size(viewport)
        sign_in(page)
        open_tab(page, "ledger")
        row = page.locator("#ledger-works-body tr[data-work]").first
        expect(row).to_be_visible(timeout=10000)
        cells = row.locator("td")
        assert cells.count() == len(LEDGER_WORK_FIELDS)
        table = page.locator(".ledger-table")
        assert table.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        for i, field in enumerate(LEDGER_WORK_FIELDS):
            cell = cells.nth(i)
            expect(cell).to_be_visible()
            assert cell.get_attribute("data-label") == field
            shown = cell.bounding_box()
            assert shown is not None and shown["x"] >= 0 and shown["x"] + shown["width"] <= viewport["width"], field
            assert cell.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), field
        # The whole id is readable: wrapped, not cut at the card's edge.
        link = row.locator("button.ledger-work-link")
        assert link.evaluate("el => el.scrollWidth <= el.clientWidth + 1 && getComputedStyle(el).whiteSpace !== 'nowrap'")
        assert page.evaluate(OVERFLOW) == {"overflow": 0, "past": []}

    def test_the_works_table_stays_a_table_on_a_desktop(self, page: Page) -> None:
        page.set_viewport_size(DESKTOP)
        sign_in(page)
        open_tab(page, "ledger")
        expect(page.locator("#ledger-works-body tr[data-work]").first).to_be_visible(timeout=10000)
        expect(page.locator(".ledger-table thead")).to_be_visible()
        assert page.locator("#ledger-works-body tr[data-work]").first.evaluate("el => getComputedStyle(el).display") == "table-row"

    @pytest.mark.parametrize("failing", [False, True], ids=["with data", "reads failing"])
    def test_the_ledger_tab_fits_320_px(self, page: Page, failing: bool) -> None:
        """The density chart shrinks with its card, with data and with the ledger reads failing."""
        page.set_viewport_size(SMALL_PHONE)
        sign_in(page)
        if failing:
            fake_catalog("outage", {"enabled": True})
        try:
            page.click("#tab-btn-ledger")
            expect(page.locator("#tab-ledger")).to_be_visible(timeout=10000)
            page.wait_for_timeout(1500)
            measured = page.evaluate(
                "() => ({ tab: document.getElementById('tab-ledger').getBoundingClientRect().right,"
                " chart: document.getElementById('ledger-density-chart').getBoundingClientRect().right,"
                " page: document.documentElement.scrollWidth, width: document.documentElement.clientWidth })"
            )
            assert measured["page"] <= measured["width"], measured
            assert measured["tab"] <= measured["width"], measured
            assert measured["chart"] <= measured["width"], measured
            assert page.evaluate(OVERFLOW) == {"overflow": 0, "past": []}
        finally:
            fake_catalog("outage", {"enabled": False})
