import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { makeDashboard } from './overview-helpers.js';

/**
 * Regression (gm-operations-console-4y1g): a value the console did not measure is "—", never a
 * number or a calm state. With PostgreSQL down its card read CONNECTIONS 0, Neo4j's read TOTAL
 * NODES Error, and the Extraction Control badge read Idle before any run history had arrived.
 */
const __dirname = dirname(fileURLToPath(import.meta.url));
const INDEX_HTML = readFileSync(resolve(__dirname, '..', 'static', 'index.html'), 'utf-8');
const ADMIN_JS_PATH = resolve(__dirname, '..', 'static', 'admin.js');

const CARDS = `
<span id="neo4j-status-badge"></span><span id="neo4j-nodes"></span><span id="neo4j-relationships"></span>
<span id="postgresql-status-badge"></span><span id="postgresql-connections"></span><span id="postgresql-size"></span>`;
const text = (id) => document.getElementById(id).textContent;

describe('the datastore cards', () => {
    let dashboard;

    beforeEach(() => {
        dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', CARDS);
        dashboard.updateDatabases = Object.getPrototypeOf(dashboard).updateDatabases;
    });

    it('show "—" for every figure of a datastore that failed its read, and the error on the badge', () => {
        dashboard.updateDatabases([
            { name: 'PostgreSQL', status: 'unhealthy', connection_count: null, size: null, error: 'connection refused' },
            { name: 'Neo4j', status: 'unhealthy', connection_count: null, size: null, error: 'ServiceUnavailable' },
        ]);
        expect([text('postgresql-connections'), text('postgresql-size')]).toEqual(['—', '—']);
        expect([text('neo4j-nodes'), text('neo4j-relationships')]).toEqual(['—', '—']);
        expect(text('postgresql-status-badge')).toBe('Unavailable');
        expect(document.getElementById('postgresql-status-badge').title).toBe('connection refused');
        expect(document.getElementById('neo4j-status-badge').title).toBe('ServiceUnavailable');
    });

    it('keep a measured zero as 0', () => {
        dashboard.updateDatabases([{ name: 'PostgreSQL', status: 'healthy', connection_count: 0, size: '0 MB', error: null }]);
        expect([text('postgresql-connections'), text('postgresql-size')]).toEqual(['0', '0 MB']);
        expect(document.getElementById('postgresql-status-badge').hasAttribute('title')).toBe(false);
    });
});

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8');
    const withoutAutoInit = code.replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    const wrapped = `(function() {\n${withoutAutoInit}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`;
    vm.runInThisContext(wrapped, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

describe('the Extraction Control badge', () => {
    let app;
    const badge = () => document.getElementById('extraction-status');

    beforeEach(() => {
        // The badge as the page ships it.
        const shipped = INDEX_HTML.match(/<span id="extraction-status"[^>]*>[^<]*<\/span>/)[0];
        document.body.innerHTML = `<div id="login-view"></div><div id="console-view"></div>${shipped}
            <p id="history-empty"></p><table><tbody id="history-body"></tbody></table>`;
        const AdminDashboard = loadAdminDashboardClass();
        app = new AdminDashboard();
    });

    it('reads Unknown until a reading arrives', () => {
        expect(badge().textContent).toBe('Unknown');
    });

    it('stays Unknown when the run history cannot be read', async () => {
        app.authFetch = vi.fn(async () => ({ ok: false }));
        await app.loadExtractions();
        expect(badge().textContent).toBe('Unknown');
        app.authFetch = vi.fn(async () => { throw new Error('catalog-api down'); });
        await app.loadExtractions();
        expect(badge().textContent).toBe('Unknown');
    });

    it('says there are no runs when the history is empty', async () => {
        app.authFetch = vi.fn(async () => ({ ok: true, json: async () => ({ extractions: [] }) }));
        await app.loadExtractions();
        expect(badge().textContent).toBe('No runs');
    });

    it('shows the latest run once the history answers', async () => {
        app.authFetch = vi.fn(async () => ({
            ok: true,
            json: async () => ({ extractions: [{ id: 'run-2', source: 'discogs', status: 'running', started_at: '2026-10-24T08:00:00Z' }] }),
        }));
        await app.loadExtractions();
        expect(badge().textContent).toBe('running');
        expect(badge().className).toContain('badge-running');
    });
});
