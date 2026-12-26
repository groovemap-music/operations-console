import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * The ten tabs are wider than a phone, and at 1440 px the last one was cut to "Le" with nothing to
 * say more were past the edge. Each clipped edge now carries a fade and an arrow, the chosen tab
 * scrolls clear of them, and the bar is an ARIA tablist: one tab stop, arrow keys, Home and End.
 */
const __dirname = dirname(fileURLToPath(import.meta.url));
const ADMIN_JS_PATH = resolve(__dirname, '..', 'static', 'admin.js');

function loadAdmin() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8');
    const withoutAutoInit = code.replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    const wrapped = `(function() {\n${withoutAutoInit}\nglobalThis.__AdminDashboard = AdminDashboard;\nglobalThis.__TabStrip = TabStrip;\n})();`;
    vm.runInThisContext(wrapped, { filename: ADMIN_JS_PATH });
    return { AdminDashboard: globalThis.__AdminDashboard, TabStrip: globalThis.__TabStrip };
}

const TABS = ['overview', 'extractions', 'dlq', 'users', 'storage', 'queue-trends', 'system-health', 'audit-log', 'extraction-analysis', 'ledger'];

function setupDOM() {
    const tabs = TABS.map((name, i) => `<button type="button" class="tab-btn${i ? '' : ' active'}" data-tab="${name}" id="tab-btn-${name}" role="tab" aria-selected="${i === 0}" aria-controls="tab-${name}" tabindex="${i ? -1 : 0}">${name}</button>`).join('');
    const panels = TABS.map((name, i) => `<div id="tab-${name}" role="tabpanel" aria-labelledby="tab-btn-${name}"${i ? ' style="display:none"' : ''}></div>`).join('');
    document.body.innerHTML = `<div id="login-view"></div><div id="console-view">
      <div id="tab-strip">
        <button type="button" data-tab-scroll="prev" tabindex="-1" aria-hidden="true" hidden></button>
        <nav id="tab-bar" role="tablist" aria-label="Console sections">${tabs}</nav>
        <button type="button" data-tab-scroll="next" tabindex="-1" aria-hidden="true" hidden></button>
      </div><div id="console-range-bar"></div>${panels}</div>`;
}

// jsdom lays nothing out: give the bar a 390 px window over 1200 px of tabs, each 120 px wide.
function layOut(bar, { clientWidth = 390, scrollWidth = 1200 } = {}) {
    let scrollLeft = 0;
    Object.defineProperty(bar, 'clientWidth', { configurable: true, get: () => clientWidth });
    Object.defineProperty(bar, 'scrollWidth', { configurable: true, get: () => scrollWidth });
    Object.defineProperty(bar, 'scrollLeft', {
        configurable: true,
        get: () => scrollLeft,
        set: (value) => { scrollLeft = Math.max(0, Math.min(value, scrollWidth - clientWidth)); },
    });
    bar.scrollBy = ({ left }) => { bar.scrollLeft = bar.scrollLeft + left; };
    bar.getBoundingClientRect = () => ({ left: 0, right: clientWidth, top: 0, bottom: 40, width: clientWidth, height: 40 });
    [...bar.children].forEach((tab, i) => {
        tab.getBoundingClientRect = () => {
            const left = i * 120 - scrollLeft;
            return { left, right: left + 120, top: 0, bottom: 40, width: 120, height: 40 };
        };
    });
}

describe('TabStrip.clipping and TabStrip.revealOffset', () => {
    const { TabStrip } = loadAdmin();

    it('marks no edge when everything fits', () => {
        expect(TabStrip.clipping({ scrollLeft: 0, scrollWidth: 1200, clientWidth: 1200 })).toEqual({ start: false, end: false });
    });

    it('marks the end at the start, both edges in the middle, and the start at the end', () => {
        expect(TabStrip.clipping({ scrollLeft: 0, scrollWidth: 1200, clientWidth: 390 })).toEqual({ start: false, end: true });
        expect(TabStrip.clipping({ scrollLeft: 400, scrollWidth: 1200, clientWidth: 390 })).toEqual({ start: true, end: true });
        expect(TabStrip.clipping({ scrollLeft: 810, scrollWidth: 1200, clientWidth: 390 })).toEqual({ start: true, end: false });
    });

    it('ignores a sub-pixel remainder at either edge', () => {
        expect(TabStrip.clipping({ scrollLeft: 0.5, scrollWidth: 1200.6, clientWidth: 1200 })).toEqual({ start: false, end: false });
    });

    it('scrolls a tab clear of the cue on whichever side it is cut, and leaves a visible one alone', () => {
        const bar = { left: 0, right: 390 };
        expect(TabStrip.revealOffset({ scrollLeft: 0, bar, item: { left: 360, right: 480 } })).toBe(480 - (390 - TabStrip.CUE_PX));
        expect(TabStrip.revealOffset({ scrollLeft: 500, bar, item: { left: -20, right: 100 } })).toBe(500 - (TabStrip.CUE_PX + 20));
        expect(TabStrip.revealOffset({ scrollLeft: 100, bar, item: { left: 120, right: 240 } })).toBe(100);
    });
});

describe('the console tab bar', () => {
    let app;
    let bar;
    const prev = () => document.querySelector('[data-tab-scroll="prev"]');
    const next = () => document.querySelector('[data-tab-scroll="next"]');
    const tab = (name) => document.getElementById(`tab-btn-${name}`);
    const key = (target, k) => target.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));

    beforeEach(async () => {
        setupDOM();
        vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
        bar = document.getElementById('tab-bar');
        layOut(bar);
        const { AdminDashboard } = loadAdmin();
        app = new AdminDashboard();
        // The refused session check shows the login form; then show the console so its tabs can take focus.
        await new Promise((done) => setTimeout(done, 0));
        document.getElementById('console-view').style.display = 'block';
        vi.spyOn(app, 'switchTab');
    });

    it('shows the cue at the clipped end only, both in the middle, and the start only at the end', () => {
        expect(prev().hidden).toBe(true);
        expect(next().hidden).toBe(false);
        bar.scrollLeft = 400;
        bar.dispatchEvent(new Event('scroll'));
        expect([prev().hidden, next().hidden]).toEqual([false, false]);
        bar.scrollLeft = 10000;
        bar.dispatchEvent(new Event('scroll'));
        expect([prev().hidden, next().hidden]).toEqual([false, true]);
    });

    it('hides both cues once the window is wide enough for every tab', () => {
        layOut(bar, { clientWidth: 1300, scrollWidth: 1300 });
        window.dispatchEvent(new Event('resize'));
        expect([prev().hidden, next().hidden]).toEqual([true, true]);
    });

    it('pages the bar from its arrows', () => {
        next().click();
        expect(bar.scrollLeft).toBeGreaterThan(0);
        expect(prev().hidden).toBe(false);
        prev().click();
        expect(bar.scrollLeft).toBe(0);
        expect(prev().hidden).toBe(true);
    });

    it('scrolls a chosen tab into view and makes it the one selected tab stop', () => {
        app.switchTab('ledger');
        expect(bar.scrollLeft).toBe(1200 - 390);
        expect(tab('ledger').getAttribute('aria-selected')).toBe('true');
        expect(tab('ledger').tabIndex).toBe(0);
        expect(tab('overview').getAttribute('aria-selected')).toBe('false');
        expect(tab('overview').tabIndex).toBe(-1);
        expect(document.querySelectorAll('[role="tab"][aria-selected="true"]')).toHaveLength(1);
        expect(next().hidden).toBe(true);
        app.switchTab('overview');
        expect(bar.scrollLeft).toBe(0);
        expect(prev().hidden).toBe(true);
    });

    const narrow = () => {
        // The page's scrollbar appears and takes 6 px from the bar; its end moves 6 px further on.
        const at = bar.scrollLeft;
        layOut(bar, { clientWidth: 384, scrollWidth: 1200 });
        bar.scrollLeft = at;
    };

    it('keeps the chosen tab in view when the bar narrows after it was revealed', () => {
        app.switchTab('ledger');
        expect(bar.scrollLeft).toBe(1200 - 390);
        narrow();
        app.tabStrip.resized();
        expect(bar.scrollLeft).toBe(1200 - 384);
        expect(next().hidden).toBe(true);
    });

    it('does not pull the bar back when the user had scrolled away from the chosen tab', () => {
        app.switchTab('ledger');
        bar.scrollLeft = 0;
        bar.dispatchEvent(new Event('scroll'));
        narrow();
        app.tabStrip.resized();
        expect(bar.scrollLeft).toBe(0);
        expect(prev().hidden).toBe(true);
        expect(next().hidden).toBe(false);
    });

    it('keeps a focused tab other than the chosen one in view', () => {
        app.switchTab('overview');
        tab('extraction-analysis').focus();
        // Scrolled to the end, away from the chosen Overview, with the focused tab in view.
        bar.scrollLeft = 1200 - 390;
        bar.dispatchEvent(new Event('scroll'));
        expect(app.tabStrip.following).toBe(true);
        narrow();
        app.tabStrip.resized();
        expect(bar.scrollLeft).toBeGreaterThan(0);
        expect(app.tabStrip.isClear(tab('extraction-analysis'))).toBe(true);
    });

    it('does not re-enter when revealing causes a resize', () => {
        app.switchTab('ledger');
        const strip = app.tabStrip;
        const reveal = vi.spyOn(strip, 'reveal').mockImplementation(() => strip.resized());
        narrow();
        strip.resized();
        expect(reveal).toHaveBeenCalledTimes(1);
    });

    it('moves along the tablist with the arrow keys, wrapping, and jumps with Home and End', () => {
        key(tab('overview'), 'ArrowRight');
        expect(app.switchTab).toHaveBeenLastCalledWith('extractions');
        expect(document.activeElement).toBe(tab('extractions'));
        key(tab('extractions'), 'ArrowLeft');
        expect(app.switchTab).toHaveBeenLastCalledWith('overview');
        key(tab('overview'), 'ArrowLeft');
        expect(app.switchTab).toHaveBeenLastCalledWith('ledger');
        key(tab('ledger'), 'ArrowRight');
        expect(app.switchTab).toHaveBeenLastCalledWith('overview');
        key(tab('overview'), 'End');
        expect(app.switchTab).toHaveBeenLastCalledWith('ledger');
        key(tab('ledger'), 'Home');
        expect(app.switchTab).toHaveBeenLastCalledWith('overview');
    });

    it('leaves other keys to the browser', () => {
        const event = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
        tab('overview').dispatchEvent(event);
        expect(event.defaultPrevented).toBe(false);
        expect(app.switchTab).not.toHaveBeenCalled();
    });
});
