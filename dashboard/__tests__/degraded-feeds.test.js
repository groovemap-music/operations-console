import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { makeDashboard } from './overview-helpers.js';

/**
 * Re-judge F5, F7, F14 (gm-operations-console-gxwn): the bar never says "Nothing needs attention"
 * without a reading; a board whose WebSocket cannot deliver keeps reading /api/metrics and names
 * the cause; an empty event log does not claim the stack has had no events.
 */
const AGE_MARKUP = `
<span id="reading-age" data-stale="false"></span>
<div id="tab-overview" data-stale="false"><p id="stale-banner" hidden></p></div>
<span class="feed-age"></span>`;
const T0 = Date.parse('2026-12-14T06:02:04Z');
const reading = () => ({ pipelines: {}, databases: [], platform: [{ name: 'redis', group: 'data', status: 'healthy' }], jobs: [], timestamp: new Date(T0).toISOString() });

describe('F5: the layout route fails', () => {
    let dashboard;
    const summary = () => document.getElementById('attention-summary').textContent;
    const banner = () => document.getElementById('stale-banner');

    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(T0);
        dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', AGE_MARKUP);
        dashboard._consoleHeaders = () => ({});
        dashboard.requestSessionCheck = vi.fn();
        globalThis.fetch = vi.fn(async () => ({ ok: false, status: 502 }));
    });
    afterEach(() => vi.useRealTimers());

    it('never says nothing needs attention while no reading is drawn', () => {
        dashboard.updateAttention();
        expect(summary()).toBe('No reading yet');
    });

    it('draws the platform cards without the layout, and keeps the reading', async () => {
        dashboard.updateDashboard(reading());
        await vi.advanceTimersByTimeAsync(10);
        expect(document.getElementById('platform-redis')).not.toBeNull();
        expect(dashboard.lastReading).not.toBeNull();
    });

    it('names the missing layout, and logs it once across repeated readings', async () => {
        for (let i = 0; i < 3; i++) {
            dashboard.updateDashboard(reading());
            await vi.advanceTimersByTimeAsync(10);
        }
        const failures = dashboard.activityLog.filter((e) => e.message.startsWith('Failed to fetch the pipeline topology'));
        expect(failures).toHaveLength(1);
        dashboard.readingAt = null;
        dashboard.lastReading = null;
        dashboard.renderReadingAge(15);
        dashboard.stale = true;
        dashboard.renderReadingAge(15);
        expect(banner().textContent).toMatch(/^The pipeline layout could not be loaded: .+\.$/);
    });
});

describe('F7: the WebSocket cannot deliver', () => {
    let dashboard;
    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(T0);
        dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', AGE_MARKUP);
        dashboard._consoleHeaders = () => ({});
        dashboard.requestSessionCheck = vi.fn();
        dashboard.renderTopology({ pipelines: [], datastores: [] });
        dashboard.active = true;
        globalThis.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => reading() }));
    });
    afterEach(() => {
        dashboard.stopMetricsFallback();
        vi.useRealTimers();
    });

    it('reads /api/metrics every few seconds while no message arrives', async () => {
        dashboard.startMetricsFallback();
        await vi.advanceTimersByTimeAsync(16000);
        const reads = globalThis.fetch.mock.calls.filter(([url]) => url === '/api/metrics');
        expect(reads.length).toBeGreaterThanOrEqual(3);
        expect(dashboard.lastReading).not.toBeNull();
        expect(dashboard.stale).toBe(false);
    });

    it('leaves the socket to deliver when it does', async () => {
        dashboard.startMetricsFallback();
        dashboard.lastMessageAt = Date.now();
        await vi.advanceTimersByTimeAsync(4000);
        expect(globalThis.fetch).not.toHaveBeenCalled();
    });

    it('stops reading when the fallback stops', async () => {
        dashboard.startMetricsFallback();
        dashboard.stopMetricsFallback();
        await vi.advanceTimersByTimeAsync(20000);
        expect(globalThis.fetch).not.toHaveBeenCalled();
    });

    it('names the proxy after the second failed connection, and not before', () => {
        dashboard.lastReading = reading();
        dashboard.stale = true;
        dashboard.socketFailures = 1;
        dashboard.renderReadingAge(20);
        expect(document.getElementById('stale-banner').textContent).not.toMatch(/\/ws/);
        dashboard.socketFailures = 2;
        dashboard.renderReadingAge(20);
        expect(document.getElementById('stale-banner').textContent).toMatch(/live feed cannot connect; check that the proxy forwards \/ws/);
        dashboard.feedState = 'disconnected';
        dashboard.renderFeedStatus();
        expect(document.querySelector('.feed-age').title).toMatch(/proxy forwards \/ws/);
    });
});

describe('F5/F7/F14 states the operator can read', () => {
    let dashboard;
    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(T0);
        dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', `${AGE_MARKUP}<div id="activityLog"></div>`);
        dashboard._consoleHeaders = () => ({});
        dashboard.requestSessionCheck = vi.fn();
    });
    afterEach(() => vi.useRealTimers());

    it('shows the cause and a retry when the layout fails, logs a changed cause and the recovery', async () => {
        globalThis.fetch = vi.fn(async () => ({ ok: false, status: 502 }));
        await dashboard.ensureTopology();
        expect(document.querySelector('[data-topology-failure]').textContent).toMatch(/could not be read.*502.*Retry/s);
        await dashboard.ensureTopology();
        expect(dashboard.activityLog).toHaveLength(1);
        globalThis.fetch = vi.fn(async () => ({ ok: false, status: 503 }));
        await dashboard.ensureTopology();
        expect(dashboard.activityLog.filter((e) => e.type === 'error')).toHaveLength(1);
        globalThis.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ pipelines: [], datastores: [] }) }));
        document.querySelector('.mx-retry');
        await dashboard.ensureTopology();
        expect(document.querySelector('[data-topology-failure]')).toBeNull();
        expect(dashboard.activityLog.map((e) => e.message)).toContain('The pipeline layout loaded again');
    });

    it('does not say all is well with a reading but no layout', () => {
        dashboard.lastReading = reading();
        dashboard.updateAttention();
        expect(document.getElementById('attention-summary').textContent).toBe('The pipelines could not be read');
    });

    it('says when it is polling, and stops saying so once the socket delivers', async () => {
        dashboard.renderTopology({ pipelines: [], datastores: [] });
        dashboard.active = true;
        globalThis.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => reading() }));
        await dashboard.fetchMetricsFallback();
        expect(document.getElementById('reading-age').textContent).toMatch(/· polling$/);
        dashboard.polling = false;
        dashboard.renderReadingAge(1);
        expect(document.getElementById('reading-age').textContent).not.toMatch(/polling/);
    });

    it('does not read the empty log as all well while items are down', () => {
        dashboard.attentionItems = [{}, {}];
        dashboard.renderActivityLog();
        expect(document.querySelector('.log-empty').textContent).toBe('No changes since this page opened. 2 items need attention: see the bar above.');
    });
});
