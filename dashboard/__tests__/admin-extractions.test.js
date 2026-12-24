import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * The Extractions tab's history rows read catalog-api's ExtractionHistoryResponse (duration_seconds,
 * record_counts, error_message), and each row carries the run's id, so the Overview's Run progress
 * view can open a run at its own row.
 */
const __dirname = dirname(fileURLToPath(import.meta.url));
const ADMIN_JS_PATH = resolve(__dirname, '..', 'static', 'admin.js');

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8');
    const withoutAutoInit = code.replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    const wrapped = `(function() {\n${withoutAutoInit}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`;
    vm.runInThisContext(wrapped, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

describe('extraction history rows', () => {
    let app;

    beforeEach(() => {
        document.body.textContent = '';
        for (const [tag, id] of [['div', 'login-view'], ['div', 'console-view'], ['span', 'extraction-status'], ['p', 'history-empty']]) {
            const el = document.createElement(tag);
            el.id = id;
            document.body.appendChild(el);
        }
        const table = document.createElement('table');
        const body = document.createElement('tbody');
        body.id = 'history-body';
        table.appendChild(body);
        document.body.appendChild(table);
        const AdminDashboard = loadAdminDashboardClass();
        app = new AdminDashboard();
    });

    it('renders each run with its id, duration, record total, and error', async () => {
        app.authFetch = vi.fn(async () => ({
            ok: true,
            json: async () => ({
                extractions: [
                    { id: 'run-2', source: 'discogs', status: 'running', started_at: '2026-10-24T08:00:00Z', completed_at: null, duration_seconds: null, record_counts: null, error_message: null },
                    {
                        id: 'run-1', source: 'musicbrainz', status: 'completed', started_at: '2026-10-23T08:00:00Z', completed_at: '2026-10-23T11:12:00Z', duration_seconds: 11520,
                        record_counts: { releases: 2_000_000, artists: 1_000_000, total: 3_000_000 }, error_message: null,
                    },
                    { id: 'run-0', source: null, status: 'failed', started_at: '2026-10-22T08:00:00Z', duration_seconds: 42, record_counts: { releases: 5, artists: 7 }, error_message: 'Extractor unreachable' },
                ],
            }),
        }));
        await app.loadExtractions();
        const rows = [...document.querySelectorAll('#history-body tr')];
        expect(rows.map(r => r.id)).toEqual(['extraction-run-run-2', 'extraction-run-run-1', 'extraction-run-run-0']);
        expect(rows.every(r => r.tabIndex === -1)).toBe(true);
        const cells = rows.map(r => [...r.children].slice(1).map(c => c.textContent));
        expect(cells).toEqual([
            ['discogs', 'running', '—', '—', '—'],
            ['musicbrainz', 'completed', '3h12m', '3,000,000', '—'],
            ['not recorded', 'failed', '42s', '12', 'Extractor unreachable'],
        ]);
        expect(rows[1].children[4].title).toBe('releases: 2,000,000, artists: 1,000,000');
    });

    it.each([['discogs', '/admin/api/extractions/trigger'], ['musicbrainz', '/admin/api/extractions/trigger-musicbrainz']])(
        'sends source=%s in the trigger body',
        async (source, endpoint) => {
            for (const id of ['trigger-discogs-btn', 'trigger-musicbrainz-btn']) {
                const btn = document.createElement('button');
                btn.id = id;
                document.body.appendChild(btn);
            }
            const spinner = document.createElement('span');
            spinner.id = 'trigger-spinner';
            document.body.appendChild(spinner);
            app.showToast = vi.fn();
            app.loadExtractions = vi.fn(async () => {});
            app.authFetch = vi.fn(async () => ({ ok: true }));
            vi.stubGlobal('confirm', vi.fn(() => true));
            await app.triggerExtraction(source);
            const [url, init] = app.authFetch.mock.calls[0];
            expect(url).toBe(endpoint);
            expect(init.method).toBe('POST');
            expect(JSON.parse(init.body)).toEqual({ source });
        },
    );

    describe('trigger confirmation', () => {
        beforeEach(() => {
            for (const id of ['trigger-discogs-btn', 'trigger-musicbrainz-btn']) {
                const btn = document.createElement('button');
                btn.id = id;
                document.body.appendChild(btn);
            }
            const spinner = document.createElement('span');
            spinner.id = 'trigger-spinner';
            document.body.appendChild(spinner);
            app.showToast = vi.fn();
            app.loadExtractions = vi.fn(async () => {});
            app.authFetch = vi.fn(async () => ({ ok: true }));
        });

        it.each([['discogs', 'Discogs', 'MusicBrainz'], ['musicbrainz', 'MusicBrainz', 'Discogs']])(
            'asks before triggering %s, names it, and sends nothing until confirmed',
            async (source, name, other) => {
                let sentWhenAsked = null;
                const confirmFn = vi.fn(() => {
                    sentWhenAsked = app.authFetch.mock.calls.length;
                    return true;
                });
                vi.stubGlobal('confirm', confirmFn);
                await app.triggerExtraction(source);
                expect(confirmFn).toHaveBeenCalledTimes(1);
                expect(confirmFn.mock.calls[0][0]).toContain(name);
                expect(confirmFn.mock.calls[0][0]).not.toContain(other);
                expect(sentWhenAsked).toBe(0);
                expect(app.authFetch).toHaveBeenCalledTimes(1);
            },
        );

        it.each(['discogs', 'musicbrainz'])('cancelling the %s confirm sends nothing', async (source) => {
            vi.stubGlobal('confirm', vi.fn(() => false));
            await app.triggerExtraction(source);
            expect(app.authFetch).not.toHaveBeenCalled();
            expect(document.getElementById(`trigger-${source}-btn`).disabled).toBe(false);
        });
    });
});
