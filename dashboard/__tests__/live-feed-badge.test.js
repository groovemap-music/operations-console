import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { makeDashboard } from './overview-helpers.js';

/**
 * gm-operations-console-eo5g (F17): the green "CONNECTED" badge described only the browser's socket
 * and stayed green with "No events yet" while the board was frozen. It now reads "Live feed", shows
 * when the last message arrived, and turns amber and says "stale" when none has within the expected
 * interval (READING_STALE_SECONDS, the same ten seconds the board uses).
 */
const MARKUP = `
<span class="status-indicator"></span>
<span class="status-text"></span>
<span class="feed-age"></span>`;
const T0 = Date.parse('2026-12-14T06:02:04Z');

describe('the Live feed badge', () => {
    let dashboard;
    const text = () => document.querySelector('.status-text');
    const age = () => document.querySelector('.feed-age');
    const dot = () => document.querySelector('.status-indicator');

    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(T0);
        dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', MARKUP);
    });

    afterEach(() => {
        dashboard.stopAgeTicker();
        vi.useRealTimers();
    });

    it('is called Live feed and is green with the time of the last message when fresh', () => {
        dashboard.updateConnectionStatus('connected');
        dashboard.lastMessageAt = Date.now();
        vi.setSystemTime(T0 + 12 * 1000 - 3000);
        dashboard.renderFeedStatus();
        expect(text().textContent).toBe('Live feed');
        expect(text().className).toContain('st-ok');
        expect(dot().className).toContain('bg-st-ok');
        expect(age().textContent).toBe('9s ago');
        expect(age().title).toMatch(/^Last message at .+/);
        expect(age().dataset.feed).toBe('fresh');
    });

    it('turns amber and says stale when no message has arrived within the interval', () => {
        dashboard.updateConnectionStatus('connected');
        dashboard.lastMessageAt = Date.now();
        vi.setSystemTime(T0 + 30000);
        dashboard.tickReadingAge();
        expect(text().textContent).toBe('Live feed');
        expect(text().className).toContain('st-warn');
        expect(dot().className).toContain('bg-st-warn');
        expect(age().textContent).toBe('stale · 30s ago');
        expect(text().dataset.feed).toBe('stale');
    });

    it('says no message yet when connected and nothing has arrived, and goes stale from the connect time', () => {
        dashboard.updateConnectionStatus('connected');
        expect(age().textContent).toBe('no message yet');
        expect(age().title).toBe('No message has arrived on this connection');
        expect(text().className).toContain('st-ok');

        vi.setSystemTime(T0 + 15000);
        dashboard.renderFeedStatus();
        expect(age().textContent).toBe('stale · no message yet');
        expect(text().className).toContain('st-warn');
    });

    it('goes red and says disconnected when the socket is down, never implying platform health', () => {
        dashboard.updateConnectionStatus('connected');
        dashboard.updateConnectionStatus('disconnected');
        expect(text().textContent).toBe('Live feed');
        expect(text().className).toContain('st-err');
        expect(dot().className).toContain('disconnected');
        expect(age().textContent).toBe('disconnected');
    });
});
