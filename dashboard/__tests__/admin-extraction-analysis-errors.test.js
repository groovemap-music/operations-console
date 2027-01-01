import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * Regression (gm-operations-console-u856): a failed versions or report load on the Extraction Analysis
 * tab left an empty picker and "No data yet." with no error. It now shows the inline error the User
 * Activity and Storage tabs use, and the Refresh button becomes Retry and asks again.
 */
const ADMIN_JS_PATH = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'static', 'admin.js');

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8').replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    vm.runInThisContext(`(function() {\n${code}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

const reply = (status, body = {}) => ({ ok: status < 400, status, json: async () => body });
const err = () => document.getElementById('ea-error');
const msg = () => document.getElementById('ea-error-msg').textContent;
const label = () => document.getElementById('ea-refresh-label').textContent;

function makeAdmin(routes) {
    document.body.textContent = '';
    for (const id of ['login-view', 'console-view', 'toast', 'ea-error-msg', 'ea-refresh-label', 'ea-pipeline-cards', 'ea-entity-cards']) {
        const el = document.createElement('div');
        el.id = id;
        document.body.appendChild(el);
    }
    const e = document.createElement('div');
    e.id = 'ea-error';
    e.style.display = 'none';
    document.body.appendChild(e);
    document.getElementById('ea-refresh-label').textContent = 'Refresh';
    const sel = document.createElement('select');
    sel.id = 'ea-version-select';
    document.body.appendChild(sel);
    const app = new (loadAdminDashboardClass())();
    app.authFetch = vi.fn(async (url) => {
        const r = routes[Object.keys(routes).find((k) => url.includes(k))];
        if (r instanceof Error) throw r;
        return r;
    });
    return app;
}

describe('Extraction Analysis: failed loads', () => {
    beforeEach(() => { document.body.textContent = ''; });

    it('shows the error when the versions answer is not OK, and Retry asks again', async () => {
        const routes = { '/versions': reply(404, { detail: 'Not Found' }) };
        const app = makeAdmin(routes);
        await app.fetchExtractionAnalysisVersions();
        expect(err().style.display).toBe('flex');
        expect(msg()).toBe('Extraction versions could not be loaded: catalog-api answered 404');
        expect(label()).toBe('Retry');

        routes['/versions'] = reply(200, { versions: [] });
        await app._eaRefresh();
        expect(app.authFetch).toHaveBeenCalledTimes(2);
        expect(err().style.display).toBe('none');
        expect(label()).toBe('Refresh');
    });

    it('falls back to the status when the error body has no detail', async () => {
        const app = makeAdmin({ '/versions': { ok: false, status: 502, json: async () => { throw new Error('x'); } } });
        await app.fetchExtractionAnalysisVersions();
        expect(msg()).toContain('502');
    });

    it('shows the error when the versions fetch throws', async () => {
        const app = makeAdmin({ '/versions': Object.assign(new Error('network'), { unreachable: true }) });
        await app.fetchExtractionAnalysisVersions();
        expect(err().style.display).toBe('flex');
        expect(msg()).toBe('Extraction versions could not be loaded: could not reach the console server');
    });

    it('shows the error when the report summary is not OK or the fetch throws', async () => {
        const app = makeAdmin({ '/summary': reply(502, { detail: 'catalog-api unreachable' }), '/parsing-errors': reply(200), '/media-mapping-coverage': reply(200, {}) });
        const sel = document.getElementById('ea-version-select');
        sel.append(new Option('v1', 'v1'));
        sel.value = 'v1';
        await app._eaLoadReport();
        expect(err().style.display).toBe('flex');
        expect(msg()).toBe('Extraction analysis report could not be loaded: catalog-api answered 502');

        const app2 = makeAdmin({ '/summary': Object.assign(new Error('network'), { unreachable: true }) });
        const sel2 = document.getElementById('ea-version-select');
        sel2.append(new Option('v1', 'v1'));
        sel2.value = 'v1';
        await app2._eaLoadReport();
        expect(msg()).toBe('Extraction analysis report could not be loaded: could not reach the console server');
    });
});
