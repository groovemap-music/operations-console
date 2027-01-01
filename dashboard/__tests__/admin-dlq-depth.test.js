import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { DATASTORES, discogs, makeDashboard } from './overview-helpers.js';

/**
 * Regression (gm-operations-console-km2q): the DLQ Management tab listed every dead-letter queue with
 * Replay and Purge but no depth anywhere, and both confirm dialogs left out how many messages they
 * would touch, though the live reading the Overview shows carries every queue's depth. Each row now
 * shows that depth ("unavailable" when the broker scrape failed), both confirms carry it, and both
 * buttons are disabled while a live reading says the queue is empty.
 */
const ADMIN_JS_PATH = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'static', 'admin.js');

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8').replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    vm.runInThisContext(`(function() {\n${code}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

const ARTISTS = 'groovemap-discogs-graphinator-artists.dlq';
const LABELS = 'groovemap-discogs-graphinator-labels.dlq';
const MB_ARTISTS = 'groovemap-musicbrainz-brainzgraphinator-artists.dlq';
const AT = '2026-12-15T10:20:30Z';

const dlq = (name, messages) => ({ name, messages, messages_ready: messages, messages_unacknowledged: 0, consumers: 0, message_rate: 0, ack_rate: 0 });

// Discogs answered with two of its DLQs (one holding 12, one empty); MusicBrainz's broker scrape failed.
const reading = ({ artists = 12, labels = 0, musicbrainz = 'failed' } = {}) => ({
    timestamp: AT,
    pipelines: {
        discogs: { services: [], queues: [dlq('groovemap-discogs-graphinator-artists', 3), dlq(ARTISTS, artists), dlq(LABELS, labels)], queues_available: true },
        musicbrainz: musicbrainz === 'failed'
            ? { services: [], queues: [], queues_available: false }
            : { services: [], queues: [dlq(MB_ARTISTS, musicbrainz)], queues_available: true },
    },
    databases: [],
});

const announce = (detail) => document.dispatchEvent(new CustomEvent('console:reading', { detail }));

function makeAdmin() {
    for (const id of ['login-view', 'console-view', 'toast', 'dlq-list']) {
        const el = document.createElement('div');
        el.id = id;
        document.body.appendChild(el);
    }
    const app = new (loadAdminDashboardClass())();
    app.showToast = vi.fn();
    app.renderDlqList();
    return app;
}

const row = (queue) => document.querySelector(`#dlq-list [data-dlq-queue="${queue}"]`);
const depthText = (queue) => row(queue).querySelector('[data-dlq-depth]').textContent;
const button = (queue, action) => row(queue).querySelector(`[data-dlq-action="${action}"]`);

describe('DLQ Management: each queue\'s depth', () => {
    let app;
    let refresh;
    let listeners;

    beforeEach(() => {
        document.body.textContent = '';
        localStorage.clear();
        // Each test builds a fresh app; drop the document listeners earlier ones left behind.
        listeners = [];
        const add = document.addEventListener.bind(document);
        vi.spyOn(document, 'addEventListener').mockImplementation((type, fn, opts) => {
            listeners.push([type, fn, opts]);
            add(type, fn, opts);
        });
        app = makeAdmin();
        refresh = vi.fn();
        globalThis.window.dashboard = { fetchInitialData: refresh };
        globalThis.confirm = vi.fn(() => true);
    });

    afterEach(() => {
        vi.restoreAllMocks();
        for (const [type, fn, opts] of listeners) document.removeEventListener(type, fn, opts);
        delete globalThis.window.dashboard;
    });

    it('says no reading has arrived before the first one, and leaves both buttons usable', () => {
        expect(depthText(ARTISTS)).toBe('no reading yet');
        expect(button(ARTISTS, 'purge').disabled).toBe(false);
        expect(button(ARTISTS, 'replay').disabled).toBe(false);
    });

    it('shows every row\'s depth from the live reading', () => {
        announce({ reading: reading(), stale: false });
        expect(depthText(ARTISTS)).toBe('12 messages');
        expect(row(ARTISTS).querySelector('[data-dlq-depth]').dataset.dlqDepth).toBe('12');
        expect(depthText(LABELS)).toBe('0 messages');
        expect(button(ARTISTS, 'purge').getAttribute('aria-label')).toBe(`Purge ${ARTISTS} (12 messages)`);
    });

    it('says "unavailable" when that pipeline\'s broker scrape failed, not 0', () => {
        announce({ reading: reading(), stale: false });
        expect(depthText(MB_ARTISTS)).toBe('unavailable');
        expect(button(MB_ARTISTS, 'purge').disabled).toBe(false);
        expect(button(MB_ARTISTS, 'replay').disabled).toBe(false);
    });

    it('says "not reported" for a queue the broker did not list, not 0', () => {
        announce({ reading: reading(), stale: false });
        const masters = 'groovemap-discogs-graphinator-masters.dlq';
        expect(depthText(masters)).toBe('not reported');
        expect(button(masters, 'purge').disabled).toBe(false);
    });

    it('disables Purge and Replay while a live reading says the queue is empty, and enables them when it fills', () => {
        announce({ reading: reading(), stale: false });
        expect(button(LABELS, 'purge').disabled).toBe(true);
        expect(button(LABELS, 'replay').disabled).toBe(true);
        expect(button(LABELS, 'purge').title).toContain('empty');
        expect(button(ARTISTS, 'purge').disabled).toBe(false);
        expect(button(ARTISTS, 'replay').disabled).toBe(false);

        announce({ reading: reading({ labels: 1 }), stale: false });
        expect(depthText(LABELS)).toBe('1 message');
        expect(button(LABELS, 'purge').disabled).toBe(false);
        expect(button(LABELS, 'replay').disabled).toBe(false);
    });

    it('does not disable on a stale zero, and marks the figure as not live', () => {
        announce({ reading: reading(), stale: true });
        expect(depthText(LABELS)).toBe('0 messages (not live)');
        expect(button(LABELS, 'purge').disabled).toBe(false);
        expect(button(LABELS, 'replay').disabled).toBe(false);
    });

    it('forgets the depths when the session ends', () => {
        announce({ reading: reading(), stale: false });
        announce({ reading: null, stale: false });
        expect(depthText(ARTISTS)).toBe('no reading yet');
        expect(button(LABELS, 'purge').disabled).toBe(false);
    });

    it('re-rendering the list (the queue prefixes landing) keeps the depths', () => {
        announce({ reading: reading(), stale: false });
        app.renderDlqList();
        expect(depthText(ARTISTS)).toBe('12 messages');
        expect(button(LABELS, 'purge').disabled).toBe(true);
    });

    it('puts the message count and the reading\'s time in the Purge confirm', async () => {
        announce({ reading: reading(), stale: false });
        app.authFetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ queue: ARTISTS, messages_purged: 12 }) }));
        await app.purgeDlq(ARTISTS);
        const text = globalThis.confirm.mock.calls[0][0];
        expect(text).toContain(`Purge ${ARTISTS}?`);
        expect(text).toContain('It held 12 messages at the last reading');
        expect(text).toContain(new Date(AT).toLocaleTimeString());
        expect(text).toContain('permanently deletes');
        expect(app.authFetch).toHaveBeenCalledWith(`/admin/api/dlq/purge/${ARTISTS}`, { method: 'POST' });
        expect(refresh).toHaveBeenCalledOnce();
    });

    it('reports the count catalog-api answers in messages_purged', async () => {
        announce({ reading: reading(), stale: false });
        app.showToast = vi.fn();
        app.authFetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ queue: ARTISTS, messages_purged: 12 }) }));
        await app.purgeDlq(ARTISTS);
        expect(app.showToast).toHaveBeenCalledWith(`Purged 12 message(s) from ${ARTISTS}`, 'success');
    });

    it('says a purge ran without a count rather than claiming 0', async () => {
        announce({ reading: reading(), stale: false });
        app.showToast = vi.fn();
        app.authFetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ queue: ARTISTS }) }));
        await app.purgeDlq(ARTISTS);
        expect(app.showToast).toHaveBeenCalledWith(`${ARTISTS} was purged; catalog-api did not say how many messages it held`, 'success');
    });

    it('puts the message count in the Replay confirm', async () => {
        announce({ reading: reading(), stale: false });
        app.authFetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ replayed: 12, remaining: 0 }) }));
        await app.replayDlq(ARTISTS);
        const text = globalThis.confirm.mock.calls[0][0];
        expect(text).toContain(`Replay ${ARTISTS}?`);
        expect(text).toContain('It held 12 messages at the last reading');
        expect(text).toContain('back to their work queue');
    });

    it('says why the count is unknown in the confirm when the scrape failed', async () => {
        announce({ reading: reading(), stale: false });
        globalThis.confirm = vi.fn(() => false);
        app.authFetch = vi.fn();
        await app.purgeDlq(MB_ARTISTS);
        await app.replayDlq(MB_ARTISTS);
        for (const [text] of globalThis.confirm.mock.calls) {
            expect(text).toContain('Its message count is unavailable: the last broker scrape failed.');
        }
        expect(app.authFetch).not.toHaveBeenCalled();
    });

    it('says a stale count may have changed', async () => {
        announce({ reading: reading(), stale: true });
        globalThis.confirm = vi.fn(() => false);
        await app.purgeDlq(ARTISTS);
        expect(globalThis.confirm.mock.calls[0][0]).toContain('which is not live');
    });

    it('sends nothing for an empty queue, even if the click gets through', async () => {
        announce({ reading: reading(), stale: false });
        app.authFetch = vi.fn();
        await app.purgeDlq(LABELS);
        await app.replayDlq(LABELS);
        expect(globalThis.confirm).not.toHaveBeenCalled();
        expect(app.authFetch).not.toHaveBeenCalled();
    });

    it('follows the Overview: a reading the dashboard applies reaches the rows', () => {
        const dashboard = makeDashboard();
        const host = document.createElement('div');
        host.id = 'dlq-list';
        document.body.appendChild(host);
        dashboard.renderTopology({ pipelines: [discogs()], datastores: DATASTORES });
        app.renderDlqList();

        dashboard.updateDashboard(reading({ artists: 7 }));
        expect(depthText(ARTISTS)).toBe('7 messages');
        expect(button(LABELS, 'replay').disabled).toBe(true);

        dashboard.updateDashboard({ ...reading(), pipelines: { discogs: { services: [], queues: [], queues_available: false } } });
        expect(depthText(ARTISTS)).toBe('unavailable');
        expect(button(LABELS, 'replay').disabled).toBe(false);
        dashboard.stopAgeTicker?.();
    });
});
