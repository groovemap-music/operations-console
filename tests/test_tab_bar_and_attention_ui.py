"""The tab bar says where it is clipped, and the attention bar no longer pushes every tab a screen down.

The 2026-12-14 ship-readiness review (F16, gm-operations-console-rvn5): at 1440 px the last tab
showed as "Le" with no cue that the bar scrolls, and at 390 px two and a half tabs showed. With 17
items the attention bar filled a phone's first screen on every tab, cut its list after the eighth
item with nothing to say nine more were below, and re-opened whenever an item appeared. These tests
drive the rendered page at the review's viewports.
"""
# mypy: disable-error-code="no-untyped-def"

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e_console import freeze_live_feed, sign_in


DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 844}
LANDSCAPE = {"width": 844, "height": 390}

# One reading with `count` platform services unreachable: three applications (critical), the rest
# observability (warnings). Drawn over a frozen live feed, so nothing else adds or clears an item.
ITEMS = """
(count) => {
  const platform = Array.from({ length: count }, (_, i) => ({
    name: i < 3 ? ['catalog-api', 'explore', 'insights'][i] : `exporter-${String(i).padStart(2, '0')}`,
    group: i < 3 ? 'applications' : 'observability', status: 'unreachable', last_seen: null,
    error: 'no answer within 3s', source: 'probe',
  }));
  window.dashboard.updateDashboard({ timestamp: new Date().toISOString(), pipelines: {}, databases: [], platform, jobs: [] });
}
"""

# Which tab-bar cues show, and whether the chosen tab is wholly inside the bar and clear of them.
CUES = """
() => {
  const bar = document.getElementById('tab-bar');
  const shown = (sel) => !document.querySelector(sel).hidden && document.querySelector(sel).offsetParent !== null;
  const b = bar.getBoundingClientRect();
  const t = bar.querySelector('[aria-selected="true"]').getBoundingClientRect();
  const cue = 48;
  return {
    prev: shown('[data-tab-scroll="prev"]'), next: shown('[data-tab-scroll="next"]'),
    selectedClear: t.left >= b.left + (bar.scrollLeft > 1 ? cue : 0) - 1
      && t.right <= b.right - (bar.scrollWidth - bar.clientWidth - bar.scrollLeft > 1 ? cue : 0) + 1,
  };
}
"""

# How many attention items end below the list's visible bottom, and whether the list scrolls inside.
CUT = """
() => {
  const list = document.getElementById('attention-list');
  const bottom = list.getBoundingClientRect().bottom;
  return {
    below: [...list.children].filter((li) => li.getBoundingClientRect().bottom > bottom + 1).length,
    scrolls: list.scrollHeight > list.clientHeight + 1,
  };
}
"""


def scroll_tabs(page: Page, where: str) -> None:
    """Scroll the tab bar to its start, middle, or end, and let its scroll handler run."""
    page.evaluate(
        """(where) => {
          const bar = document.getElementById('tab-bar');
          const max = bar.scrollWidth - bar.clientWidth;
          bar.scrollLeft = where === 'start' ? 0 : where === 'end' ? max : max / 2;
        }""",
        where,
    )


def show_items(page: Page, viewport: dict[str, int], count: int = 17) -> None:
    """Sign in at ``viewport``, freeze the live feed, and draw ``count`` attention items."""
    page.set_viewport_size(viewport)
    sign_in(page)
    freeze_live_feed(page)
    page.evaluate(ITEMS, count)
    expect(page.locator("#attention-list li")).to_have_count(count)


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestTabBarCues:
    @pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
    def test_a_cue_marks_each_clipped_edge_and_only_that_edge(self, page: Page, viewport: dict[str, int]) -> None:
        """At the start only the end is cued, in the middle both, at the end only the start."""
        page.set_viewport_size(viewport)
        sign_in(page)
        prev, nxt = page.locator('[data-tab-scroll="prev"]'), page.locator('[data-tab-scroll="next"]')
        expect(nxt).to_be_visible()
        expect(prev).to_be_hidden()
        if viewport is PHONE:
            scroll_tabs(page, "middle")
            expect(prev).to_be_visible()
            expect(nxt).to_be_visible()
        scroll_tabs(page, "end")
        expect(prev).to_be_visible()
        expect(nxt).to_be_hidden()
        scroll_tabs(page, "start")
        expect(prev).to_be_hidden()
        expect(nxt).to_be_visible()

    def test_no_cue_shows_when_every_tab_fits(self, page: Page) -> None:
        """Tabs narrow enough to fit leave both edges plain; widened again, the end cue returns."""
        page.set_viewport_size(DESKTOP)
        sign_in(page)
        expect(page.locator('[data-tab-scroll="next"]')).to_be_visible()
        narrow = page.add_style_tag(content=".tab-btn { padding: 0.25rem; font-size: 9px; }")
        expect(page.locator('[data-tab-scroll="next"]')).to_be_hidden()
        expect(page.locator('[data-tab-scroll="prev"]')).to_be_hidden()
        narrow.evaluate("(el) => el.remove()")
        expect(page.locator('[data-tab-scroll="next"]')).to_be_visible()

    def test_the_end_arrow_pages_the_bar_and_the_start_arrow_brings_it_back(self, page: Page) -> None:
        page.set_viewport_size(PHONE)
        sign_in(page)
        page.locator('[data-tab-scroll="next"]').click()
        page.wait_for_function("() => document.getElementById('tab-bar').scrollLeft > 100")
        expect(page.locator('[data-tab-scroll="prev"]')).to_be_visible()
        page.locator('[data-tab-scroll="prev"]').click()
        page.wait_for_function("() => document.getElementById('tab-bar').scrollLeft === 0")
        expect(page.locator('[data-tab-scroll="prev"]')).to_be_hidden()

    @pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
    def test_the_keyboard_moves_along_the_tablist_and_the_chosen_tab_scrolls_into_view(self, page: Page, viewport: dict[str, int]) -> None:
        """End selects Ledger, wholly visible and clear of the cue; Home and the arrow keys come back."""
        page.set_viewport_size(viewport)
        sign_in(page)
        expect(page.get_by_role("tablist", name="Console sections")).to_be_visible()
        overview = page.get_by_role("tab", name="Overview")
        expect(overview).to_have_attribute("aria-selected", "true")
        overview.focus()
        page.keyboard.press("End")
        ledger = page.get_by_role("tab", name="Ledger")
        expect(ledger).to_be_focused()
        expect(ledger).to_have_attribute("aria-selected", "true")
        expect(ledger).to_have_attribute("tabindex", "0")
        expect(overview).to_have_attribute("tabindex", "-1")
        expect(page.locator("#tab-ledger")).to_be_visible()
        assert page.evaluate(CUES) == {"prev": True, "next": False, "selectedClear": True}
        page.keyboard.press("ArrowLeft")
        expect(page.get_by_role("tab", name="Extraction Analysis")).to_be_focused()
        expect(page.locator("#tab-extraction-analysis")).to_be_visible()
        assert page.evaluate(CUES)["selectedClear"] is True
        page.keyboard.press("Home")
        expect(overview).to_be_focused()
        expect(page.locator("#tab-overview")).to_be_visible()
        assert page.evaluate(CUES) == {"prev": False, "next": True, "selectedClear": True}
        page.keyboard.press("ArrowLeft")
        expect(ledger).to_be_focused()
        # One tab stop: Tab leaves the tablist instead of walking every tab.
        page.keyboard.press("Tab")
        expect(page.get_by_role("tab")).to_have_count(10)
        assert page.evaluate("() => document.activeElement.getAttribute('role')") != "tab"

    def test_a_tab_half_under_the_end_cue_is_scrolled_clear_when_chosen(self, page: Page) -> None:
        """At 1440 px Ledger showed as "Le"; clicking it brings the whole tab into the bar."""
        page.set_viewport_size(DESKTOP)
        sign_in(page)
        ledger = page.locator("#tab-btn-ledger")
        bar = page.locator("#tab-bar").bounding_box()
        assert ledger.bounding_box()["x"] + ledger.bounding_box()["width"] > bar["x"] + bar["width"]
        page.evaluate("() => document.getElementById('tab-btn-ledger').click()")
        expect(page.locator("#tab-ledger")).to_be_visible()
        assert page.evaluate(CUES) == {"prev": True, "next": False, "selectedClear": True}


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestAttentionBarOnAPhone:
    @pytest.mark.parametrize("viewport", [PHONE, LANDSCAPE], ids=["phone", "landscape"])
    def test_seventeen_items_start_as_a_one_line_summary_above_the_tabs(self, page: Page, viewport: dict[str, int]) -> None:
        """Collapsed by default: the counts on one line, Show to open, the tabs on the first screen."""
        show_items(page, viewport)
        summary = page.locator("#attention-summary")
        expect(summary).to_have_text("17 items need attention · 3 critical · 14 warning")
        expect(summary).to_have_js_property("innerText", "17 items need attention · 3 critical")
        expect(page.locator("#attention-list")).to_be_hidden()
        toggle = page.locator("#attention-toggle")
        expect(toggle).to_have_text("Show")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(page.locator("#attention-more")).to_be_hidden()
        # One line: the summary's own height is a single line of 13 px text.
        assert summary.bounding_box()["height"] < 24
        assert page.locator("#attention-bar").bounding_box()["height"] < 60
        nav = page.locator("#tab-bar").bounding_box()
        assert nav["y"] + nav["height"] <= viewport["height"]
        toggle.click()
        expect(page.locator("#attention-list")).to_be_visible()
        expect(toggle).to_have_text("Hide")

    def test_a_new_item_does_not_reopen_a_bar_the_operator_collapsed(self, page: Page) -> None:
        """Opened then collapsed by hand: an 18th item updates the count and is announced, the list stays shut."""
        show_items(page, PHONE)
        toggle = page.locator("#attention-toggle")
        toggle.click()
        expect(page.locator("#attention-list")).to_be_visible()
        toggle.click()
        expect(page.locator("#attention-list")).to_be_hidden()
        page.evaluate(ITEMS, 18)
        expect(page.locator("#attention-summary")).to_have_text("18 items need attention · 3 critical · 15 warning")
        expect(page.locator("#attention-list")).to_be_hidden()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        announce = page.locator("#attention-announce")
        expect(announce).to_have_attribute("role", "status")
        expect(announce).to_have_text("New warning: exporter-17 is unreachable. 18 items need attention · 3 critical · 15 warning")
        # Remembered for the session: another tab, and a reload, keep it collapsed.
        page.click("#tab-btn-audit-log")
        expect(page.locator("#attention-list")).to_be_hidden()
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#console-view")).to_be_visible(timeout=10000)
        freeze_live_feed(page)
        page.evaluate(ITEMS, 17)
        expect(page.locator("#attention-summary")).to_contain_text("17 items need attention")
        expect(page.locator("#attention-list")).to_be_hidden()

    def test_a_new_item_does_not_open_the_collapsed_default_either(self, page: Page) -> None:
        show_items(page, PHONE)
        page.evaluate(ITEMS, 18)
        expect(page.locator("#attention-summary")).to_contain_text("18 items need attention")
        expect(page.locator("#attention-list")).to_be_hidden()


@pytest.mark.e2e
@pytest.mark.usefixtures("test_server")
class TestAttentionBarMore:
    @pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
    def test_a_cut_list_says_how_many_more_and_shows_them_on_request(self, page: Page, viewport: dict[str, int]) -> None:
        """17 items in a capped list: "N more" names exactly the ones cut off, and opens to all 17."""
        show_items(page, viewport)
        if viewport is PHONE:
            page.locator("#attention-toggle").click()
        expect(page.locator("#attention-toggle")).to_have_text("Hide")
        cut = page.evaluate(CUT)
        assert cut["scrolls"] is True
        assert cut["below"] > 0
        more = page.locator("#attention-more")
        expect(more).to_be_visible()
        expect(more).to_have_text(f"{cut['below']} more")
        expect(more).to_have_attribute("aria-label", f"{cut['below']} more: show all 17 items")
        more.click()
        expect(more).to_have_text("Show fewer")
        expect(more).to_have_attribute("aria-expanded", "true")
        assert page.evaluate(CUT) == {"below": 0, "scrolls": False}
        more.click()
        expect(more).to_have_text(re.compile(r"^\d+ more$"))
        assert page.evaluate(CUT)["scrolls"] is True

    def test_the_count_follows_the_list_as_it_scrolls(self, page: Page) -> None:
        show_items(page, DESKTOP)
        first = page.evaluate(CUT)["below"]
        page.evaluate("() => { const l = document.getElementById('attention-list'); l.scrollTop = l.scrollHeight; }")
        expect(page.locator("#attention-more")).to_be_hidden()
        page.evaluate("() => { document.getElementById('attention-list').scrollTop = 0; }")
        expect(page.locator("#attention-more")).to_have_text(f"{first} more")

    def test_a_short_list_has_no_more(self, page: Page) -> None:
        show_items(page, DESKTOP, count=3)
        expect(page.locator("#attention-list")).to_be_visible()
        expect(page.locator("#attention-more")).to_be_hidden()

    def test_a_desktop_still_opens_from_its_summary_and_reopens_for_a_new_item(self, page: Page) -> None:
        """Desktop keeps its behaviour: open by default, and a new item re-opens a list the operator hid."""
        show_items(page, DESKTOP)
        expect(page.locator("#attention-list")).to_be_visible()
        expect(page.locator("#attention-summary")).to_have_js_property("innerText", "17 items need attention · 3 critical · 14 warning")
        page.locator("#attention-toggle").click()
        expect(page.locator("#attention-list")).to_be_hidden()
        page.evaluate(ITEMS, 18)
        expect(page.locator("#attention-list")).to_be_visible()
