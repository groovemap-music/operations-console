import { describe, it, expect, vi, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * The version comparison and the template prompt used to say only "Comparison error" or
 * "Error generating prompt." for a failed answer. They now say what failed and why, as every other
 * Extraction Analysis path does: the toast names the action and its cause, and the prompt box
 * carries the same cause.
 */
const ADMIN_JS_PATH = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'static', 'admin.js');

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8').replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
    vm.runInThisContext(`(function() {\n${code}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

const reply = (status, body = {}) => ({ ok: status < 400, status, json: async () => body });
const toast = () => document.getElementById('toast');
const detail = () => toast().querySelector('.toast-detail')?.textContent;
const prompt = () => document.getElementById('ea-prompt-textarea').value;

function makeAdmin(outcome) {
    document.body.textContent = '';
    for (const id of ['login-view', 'console-view', 'toast']) {
        const el = document.createElement('div');
        el.id = id;
        document.body.appendChild(el);
    }
    const box = document.createElement('textarea');
    box.id = 'ea-prompt-textarea';
    document.body.appendChild(box);
    const picks = { 'ea-cmp-version-a': '1', 'ea-cmp-version-b': '2', 'ea-version-select': '2' };
    for (const [id, value] of Object.entries(picks)) {
        const input = document.createElement('input');
        input.id = id;
        input.value = value;
        document.body.appendChild(input);
    }
    const app = new (loadAdminDashboardClass())();
    app._eaSelectedRecords.set('r::release', { rule: 'r', entity_type: 'release' });
    app.authFetch = vi.fn(async () => {
        if (outcome instanceof Error) throw outcome;
        return outcome;
    });
    return app;
}

describe('Extraction Analysis: the cause of a failed comparison or prompt', () => {
    beforeEach(() => { document.body.textContent = ''; });

    it('names the status when the comparison answer is not OK', async () => {
        const app = makeAdmin(reply(502, { detail: 'upstream closed' }));
        await app._eaCompare();
        expect(toast().textContent).toContain('Comparison failed');
        expect(detail()).toBe('upstream closed');
    });

    it('falls back to the status when the comparison error has no detail', async () => {
        const app = makeAdmin({ ok: false, status: 503, json: async () => { throw new Error('x'); } });
        await app._eaCompare();
        expect(detail()).toBe('catalog-api answered 503');
    });

    it('says the console server could not be reached when the comparison fetch fails', async () => {
        const app = makeAdmin(Object.assign(new Error('network'), { unreachable: true }));
        await app._eaCompare();
        expect(toast().textContent).toContain('Comparison failed');
        expect(detail()).toBe('could not reach the console server');
    });

    it('says the answer could not be read when the comparison body is unreadable', async () => {
        const app = makeAdmin({ ok: true, status: 200, json: async () => { throw new SyntaxError('bad'); } });
        await app._eaCompare();
        expect(detail()).toBe('the answer could not be read');
    });

    it('shows nothing extra when the session expired during the comparison', async () => {
        const app = makeAdmin(Object.assign(new Error('expired'), { sessionExpired: true }));
        await app._eaCompare();
        expect(toast().textContent).toBe('');
    });

    it('names the cause in the prompt box and the toast when the template prompt answer is not OK', async () => {
        const app = makeAdmin(reply(404, { detail: 'Not Found' }));
        await app._eaGeneratePrompt();
        expect(prompt()).toBe('Prompt generation failed: catalog-api answered 404');
        expect(toast().textContent).toContain('Prompt generation failed');
        expect(detail()).toBe('catalog-api answered 404');
    });

    it('names the cause when the template prompt fetch fails or cannot be read', async () => {
        const down = makeAdmin(Object.assign(new Error('network'), { unreachable: true }));
        await down._eaGeneratePrompt();
        expect(prompt()).toBe('Prompt generation failed: could not reach the console server');
        expect(detail()).toBe('could not reach the console server');

        const unreadable = makeAdmin({ ok: true, status: 200, json: async () => { throw new SyntaxError('bad'); } });
        await unreadable._eaGeneratePrompt();
        expect(prompt()).toBe('Prompt generation failed: the answer could not be read');
    });

    it('clears the prompt box without a toast when the session expired', async () => {
        const app = makeAdmin(Object.assign(new Error('expired'), { sessionExpired: true }));
        await app._eaGeneratePrompt();
        expect(prompt()).toBe('');
        expect(toast().textContent).toBe('');
    });
});
