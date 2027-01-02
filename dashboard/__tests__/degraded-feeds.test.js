import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { DATASTORES, discogs, makeDashboard } from './overview-helpers.js';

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

describe('polling never makes a frozen or empty source look live', () => {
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
        dashboard.session = 's1';
    });
    afterEach(() => {
        dashboard.stopMetricsFallback();
        vi.useRealTimers();
    });

    it('counts a polled body as a new reading only when its timestamp differs', async () => {
        globalThis.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => reading() }));
        dashboard.startAgeTicker();
        await dashboard.fetchMetricsFallback();
        const firstAt = dashboard.readingAt;
        await vi.advanceTimersByTimeAsync(21000);
        await dashboard.fetchMetricsFallback();
        expect(dashboard.readingAt).toBe(firstAt);
        expect(dashboard.stale).toBe(true);
        expect(document.getElementById('reading-age').textContent).toMatch(/^no new reading for/);
        dashboard.stopAgeTicker();
    });

    it('adds no history sample for a repeated snapshot', () => {
        const snapshot = { ...reading(), pipelines: { discogs: { services: [], queues: [], queues_available: true } } };
        dashboard.renderTopology({ pipelines: [], datastores: [] });
        const spy = vi.spyOn(dashboard, 'updateQueues');
        dashboard.updateDashboard(snapshot, { polled: true });
        dashboard.updateDashboard({ ...snapshot }, { polled: true });
        expect(spy).toHaveBeenCalledTimes(1);
    });

    it('draws a reading held while the layout loaded, even though its timestamp is already shown', async () => {
        dashboard.topology = null;
        globalThis.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ pipelines: [discogs()], datastores: DATASTORES }) }));
        const spy = vi.spyOn(dashboard, 'updateServices');
        const snapshot = { ...reading(), pipelines: { discogs: { services: [], queues: [], queues_available: true } } };
        dashboard.updateDashboard(snapshot);
        await vi.advanceTimersByTimeAsync(10);
        expect(dashboard.topology).not.toBeNull();
        expect(spy).toHaveBeenCalledTimes(1);
    });

    it('allows one poll in flight, with a timeout, and aborts it on sign-out', async () => {
        const signals = [];
        globalThis.fetch = vi.fn((url, init) => {
            signals.push(init.signal);
            return new Promise((_, reject) => init.signal.addEventListener('abort', () => reject(new Error('aborted'))));
        });
        dashboard.startMetricsFallback();
        await vi.advanceTimersByTimeAsync(5100);
        expect(globalThis.fetch).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(20000);
        // The hung request times out, and only then is the next one sent.
        expect(signals[0].aborted).toBe(true);
        const open = signals.filter((s) => !s.aborted).length;
        expect(open).toBeLessThanOrEqual(1);
        dashboard.stop();
        expect(signals.every((s) => s.aborted)).toBe(true);
    });

    it('does not take an empty body, from a poll or the first load, for a reading', async () => {
        globalThis.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }));
        await dashboard.fetchMetricsFallback();
        await dashboard.fetchInitialData();
        expect(dashboard.lastReading).toBeNull();
        dashboard.updateAttention();
        expect(document.getElementById('attention-summary').textContent).toBe('No reading yet');
    });
});
