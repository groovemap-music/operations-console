import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * Regression (gm-operations-console-bc8t): a failed load on Extraction History, the sync-activity
 * tiles, the skipped-records and record-detail clicks, the Audit Log and the Ledger said nothing,
 * or left "Loading..." under an error. Every one now names what could not be loaded and the
 * service's status (never the upstream body), and the loads that fill a tab offer a retry.
 */
const ADMIN_JS_PATH = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'static', 'admin.js');

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8').replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    vm.runInThisContext(`(function() {\n${code}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

const reply = (status, body = {}) => ({ ok: status < 400, status, headers: { get: () => null }, json: async () => body });
const $ = (id) => document.getElementById(id);
const text = (id) => $(id).textContent;
const SECRET = 'do-not-show';

function add(tag, id, { hidden = false, html = '' } = {}) {
    const el = document.createElement(tag);
    el.id = id;
    if (hidden) el.style.display = 'none';
    if (html) el.innerHTML = html;
    document.body.appendChild(el);
    return el;
}

function makeAdmin(fetchImpl) {
    document.body.textContent = '';
    for (const id of ['login-view', 'console-view', 'toast', 'extraction-status']) add('div', id);
    add('table', 't').appendChild(Object.assign(document.createElement('tbody'), { id: 'history-body' }));
    add('p', 'history-empty', { hidden: true });
    add('span', 'history-error', { hidden: true });
    add('span', 'history-error-msg');
    add('span', 'sync-error', { hidden: true });
    add('span', 'sync-error-msg');
    for (const id of ['stat-syncs-per-day-7d', 'stat-avg-items-7d', 'stat-failure-rate-7d']) add('p', id).textContent = '—';
    add('div', 'ea-skipped-detail', { hidden: true });
    add('select', 'ea-version-select', { html: '<option value="v1" selected>v1</option>' });
    add('div', 'ea-modal');
    add('span', 'al-loading');
    add('span', 'al-error', { hidden: true });
    add('span', 'al-error-msg');
    add('tbody', 'al-table-body', { html: '<tr><td colspan="5">Loading...</td></tr>' });
    add('tbody', 'ledger-works-body', { html: '<tr><td colspan="8">Loading...</td></tr>' });
    add('span', 'ledger-works-error', { hidden: true });
    add('span', 'ledger-works-error-msg');
    add('span', 'ledger-density-error', { hidden: true });
    add('span', 'ledger-density-error-msg');
    const app = new (loadAdminDashboardClass())();
    app.authFetch = vi.fn(fetchImpl);
    app.showToast = vi.fn();
    return app;
}

const answers = (status) => async () => reply(status, { detail: SECRET });
const unreachable = async () => { throw Object.assign(new TypeError('Failed to fetch'), { unreachable: true }); };
const expired = async () => { throw Object.assign(new Error('Session expired'), { sessionExpired: true }); };
const unreadable = async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => { throw new SyntaxError('Unexpected token <'); } });
const UNREADABLE = 'the answer could not be read';
const bodyText = () => document.body.textContent;

describe('Extraction History: a failed load', () => {
    it('shows the error and a row in the table instead of nothing', async () => {
        const app = makeAdmin(answers(502));
        await app.loadExtractions();
        const message = 'Extraction history could not be loaded: catalog-api answered 502';
        expect($('history-error').style.display).not.toBe('none');
        expect(text('history-error-msg')).toBe(message);
        expect(text('history-body')).toBe(message);
        expect(bodyText()).not.toContain(SECRET);
    });

    it('says the console server could not be reached when the fetch throws', async () => {
        const app = makeAdmin(unreachable);
        await app.loadExtractions();
        expect(text('history-error-msg')).toBe('Extraction history could not be loaded: could not reach the console server');
        expect(text('history-body')).toContain('could not reach the console server');
    });

    it('keeps the rows it already has and still says the refresh failed', async () => {
        const app = makeAdmin(async () => reply(200, { extractions: [{ id: 'r1', status: 'completed', started_at: '2026-10-23T08:00:00Z' }] }));
        await app.loadExtractions();
        app.authFetch = vi.fn(answers(503));
        await app.loadExtractions();
        expect(document.querySelectorAll('#history-body tr').length).toBe(1);
        expect(text('history-error-msg')).toContain('answered 503');
    });

    it('clears the error and the message row once a load succeeds', async () => {
        const app = makeAdmin(answers(502));
        await app.loadExtractions();
        app.authFetch = vi.fn(async () => reply(200, { extractions: [{ id: 'r1', status: 'completed', started_at: '2026-10-23T08:00:00Z' }] }));
        await app.loadExtractions();
        expect($('history-error').style.display).toBe('none');
        expect(text('history-body')).not.toContain('could not be loaded');
        expect(document.querySelectorAll('#history-body tr').length).toBe(1);
    });
});

describe('sync-activity tiles: a failed load', () => {
    it.each([[502, 'catalog-api answered 502'], [404, 'catalog-api answered 404']])('says so on a %s', async (status, cause) => {
        const app = makeAdmin(answers(status));
        await app.fetchSyncActivity();
        expect($('sync-error').style.display).not.toBe('none');
        expect(text('sync-error-msg')).toBe(`Sync activity could not be loaded: ${cause}`);
        expect(bodyText()).not.toContain(SECRET);
    });

    it('says so when the console server is unreachable, and clears on success', async () => {
        const app = makeAdmin(unreachable);
        await app.fetchSyncActivity();
        expect(text('sync-error-msg')).toBe('Sync activity could not be loaded: could not reach the console server');
        app.authFetch = vi.fn(async () => reply(200, { '7d': { syncs_per_day: 2 }, '30d': {} }));
        await app.fetchSyncActivity();
        expect($('sync-error').style.display).toBe('none');
        expect(text('stat-syncs-per-day-7d')).toBe('2.0');
    });
});

describe('clicks that open a detail: a failed load', () => {
    it('toasts what could not be loaded for skipped records', async () => {
        const app = makeAdmin(answers(502));
        await app._eaLoadSkippedDetail('artists');
        expect(app.showToast).toHaveBeenCalledWith('Skipped artists records could not be loaded: catalog-api answered 502', 'error');
    });

    it('toasts the unreachable cause for skipped records', async () => {
        const app = makeAdmin(unreachable);
        await app._eaLoadSkippedDetail('artists');
        expect(app.showToast).toHaveBeenCalledWith('Skipped artists records could not be loaded: could not reach the console server', 'error');
    });

    it('toasts what could not be loaded for a record detail, and does not open the modal', async () => {
        const app = makeAdmin(answers(500));
        await app._eaShowRecordDetail('v1', 'rec-1', 'artists');
        expect(app.showToast).toHaveBeenCalledWith('Record rec-1 could not be loaded: catalog-api answered 500', 'error');
        expect($('ea-modal').style.display).not.toBe('flex');
    });

    it('toasts the unreachable cause for a record detail', async () => {
        const app = makeAdmin(unreachable);
        await app._eaShowRecordDetail('v1', 'rec-1', 'artists');
        expect(app.showToast).toHaveBeenCalledWith('Record rec-1 could not be loaded: could not reach the console server', 'error');
    });
});

describe('Audit Log: a failed load', () => {
    it('replaces Loading... with the same wording as the error beside Refresh', async () => {
        const app = makeAdmin(answers(502));
        await app.fetchAuditLog();
        const message = 'Audit log could not be loaded: catalog-api answered 502';
        expect(text('al-error-msg')).toBe(message);
        expect(text('al-table-body')).toBe(message);
        expect(bodyText()).not.toContain('HTTP 502');
    });

    it('names an unreachable console server', async () => {
        const app = makeAdmin(unreachable);
        await app.fetchAuditLog();
        expect(text('al-error-msg')).toBe('Audit log could not be loaded: could not reach the console server');
        expect(text('al-table-body')).toContain('could not reach the console server');
    });
});

describe('Ledger: a failed load', () => {
    it('replaces Loading... in the works table and words both errors alike', async () => {
        const app = makeAdmin(async () => reply(502, { detail: 'API service unavailable' }));
        await Promise.all([app.fetchLedgerDensity(), app.fetchLedgerWorks()]);
        expect(text('ledger-works-error-msg')).toBe('Ledger works could not be loaded: catalog-api answered 502');
        expect(text('ledger-density-error-msg')).toBe('Ledger activity could not be loaded: catalog-api answered 502');
        expect(text('ledger-works-body')).toBe('Ledger works could not be loaded: catalog-api answered 502');
        expect(bodyText()).not.toContain('API service unavailable');
    });
});

describe('error wording shared by toasts and the Extraction Analysis tab', () => {
    it('does not print a bare upstream "not found" or a bare status as the cause', () => {
        const app = makeAdmin(answers(200));
        expect(app.explainFailure('Not Found', 404).cause).toBe('catalog-api answered 404');
        expect(app.explainFailure(undefined, 500).cause).toBe('catalog-api answered 500');
    });
});

describe('an answer that was reached but could not be read', () => {
    it.each([
        ['Extraction history', 'loadExtractions', 'history-error-msg'],
        ['Sync activity', 'fetchSyncActivity', 'sync-error-msg'],
        ['Audit log', 'fetchAuditLog', 'al-error-msg'],
    ])('%s says so, not that the server was unreachable', async (what, method, errId) => {
        const app = makeAdmin(unreadable);
        await app[method]();
        expect(text(errId)).toBe(`${what} could not be loaded: ${UNREADABLE}`);
    });

    it('the Ledger says so', async () => {
        const app = makeAdmin(unreadable);
        await app.fetchLedgerWorks();
        expect(text('ledger-works-error-msg')).toBe(`Ledger works could not be loaded: ${UNREADABLE}`);
    });

    it('the click toasts say so', async () => {
        const app = makeAdmin(unreadable);
        await app._eaShowRecordDetail('v1', 'rec-1', 'artists');
        expect(app.showToast).toHaveBeenCalledWith(`Record rec-1 could not be loaded: ${UNREADABLE}`, 'error');
    });

    it('User Activity and Storage say so', async () => {
        const app = makeAdmin(unreadable);
        for (const id of ['registrations-body', 'neo4j-nodes-body']) add('tbody', id, { html: '<tr><td>Loading...</td></tr>' });
        add('span', 'users-error', { hidden: true });
        add('span', 'users-error-msg');
        add('span', 'storage-error', { hidden: true });
        add('span', 'storage-error-msg');
        await app.fetchUserStats();
        await app.fetchStorage();
        expect(text('users-error-msg')).toBe(`User statistics could not be loaded: ${UNREADABLE}`);
        expect(text('storage-error-msg')).toBe(`Storage utilization could not be loaded: ${UNREADABLE}`);
    });
});

describe('an expired session', () => {
    it('shows no load error and no toast on any tab', async () => {
        const app = makeAdmin(expired);
        await app.loadExtractions();
        await app.fetchSyncActivity();
        await app.fetchAuditLog();
        await app.fetchLedgerWorks();
        await app._eaLoadSkippedDetail('artists');
        await app._eaShowRecordDetail('v1', 'rec-1', 'artists');
        for (const id of ['history-error', 'sync-error', 'al-error', 'ledger-works-error']) expect($(id).style.display).toBe('none');
        expect(app.showToast).not.toHaveBeenCalled();
        expect(bodyText()).not.toContain('could not be loaded');
    });

    it('authFetch marks the throw so callers can tell', async () => {
        const app = makeAdmin(async () => reply(200));
        app.authFetch = undefined;
        delete app.authFetch;
        globalThis.fetch = vi.fn(async () => ({ status: 401, ok: false }));
        await expect(app.authFetch('/x')).rejects.toMatchObject({ sessionExpired: true });
        globalThis.fetch = vi.fn(async () => { throw new TypeError('Failed to fetch'); });
        await expect(app.authFetch('/x')).rejects.toMatchObject({ unreachable: true });
    });
});

describe('Extraction Analysis: failed secondary reads', () => {
    async function load(routes) {
        const app = makeAdmin(async (url) => {
            const key = Object.keys(routes).find((k) => url.includes(k));
            return routes[key];
        });
        add('div', 'ea-error', { hidden: true });
        add('span', 'ea-error-msg');
        add('span', 'ea-refresh-label').textContent = 'Refresh';
        add('p', 'ea-media-mapping-unavailable', { hidden: true });
        add('div', 'ea-media-mapping-body');
        await app._eaLoadReport();
        return app;
    }
    const summary = reply(200, { source: 'discogs', by_rule: [], by_entity: {}, skipped: {}, pipeline_status: {} });

    it('says the parse-error badges are missing, keeps drawing, and offers Retry', async () => {
        const app = await load({ '/summary': summary, '/parsing-errors': reply(502, { detail: SECRET }), '/media-mapping-coverage': reply(200, { available: false, reason: 'n/a' }) });
        expect(text('ea-error-msg')).toBe('Parsing errors could not be loaded: catalog-api answered 502');
        expect($('ea-error').style.display).toBe('flex');
        expect(text('ea-refresh-label')).toBe('Retry');
        expect(text('ea-media-mapping-unavailable')).toBe('n/a');
        expect(app._eaParsingErrors).toBeFalsy();
        expect(bodyText()).not.toContain(SECRET);
    });

    it('gives media mapping coverage the status', async () => {
        await load({ '/summary': summary, '/parsing-errors': reply(200, {}), '/media-mapping-coverage': reply(503, { detail: SECRET }) });
        expect(text('ea-media-mapping-unavailable')).toBe('Media mapping coverage could not be loaded: catalog-api answered 503');
        expect(bodyText()).not.toContain(SECRET);
    });
});

describe('the AI prompt path', () => {
    function prep() {
        const app = makeAdmin(answers(500));
        add('textarea', 'ea-prompt-textarea');
        add('button', 'ea-ai-generate-btn');
        add('span', 'ea-ai-spinner');
        app._eaSelectedRecords = new Map([['r', { rule: 'r' }]]);
        app.refuseWhileReadOnly = () => false;
        app.showFailureToast = vi.fn();
        return app;
    }

    it('words a failed answer like trigger and purge, without the upstream body', async () => {
        const app = prep();
        await app._eaGenerateAiPrompt();
        expect(app.showFailureToast).toHaveBeenCalledWith('AI prompt generation', SECRET, 500);
        expect($('ea-prompt-textarea').value).not.toContain(SECRET);
        expect($('ea-prompt-textarea').value).toBe('AI prompt generation failed: catalog-api answered 500');
    });

    it('names the cause of a throw instead of "Connection error"', async () => {
        const app = prep();
        app.authFetch = vi.fn(unreachable);
        await app._eaGenerateAiPrompt();
        expect(app.showFailureToast).toHaveBeenCalledWith('AI prompt generation', 'could not reach the console server');
        expect(app.showToast).not.toHaveBeenCalledWith('Connection error', 'error');
    });
});
