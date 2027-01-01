import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * Regression coverage: overlapping toasts must not
 * cancel each other early. AdminDashboard.showToast() lives in
 * dashboard/static/admin.js, so this suite
 * loads it directly via the same vm-based technique explore/__tests__/helpers.js
 * uses for explore/static/js/*.js.
 */
const __dirname = dirname(fileURLToPath(import.meta.url));
const ADMIN_JS_PATH = resolve(__dirname, '..', 'static', 'admin.js');

function loadAdminDashboardClass() {
    const code = readFileSync(ADMIN_JS_PATH, 'utf-8');
    // Strip the DOMContentLoaded auto-instantiation tail so loading the
    // script doesn't try to construct AdminDashboard before the test sets
    // up its own minimal DOM / mocks. The class declaration itself is kept.
    const withoutAutoInit = code.replace(
        /document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/,
        ''
    );
    const wrapped = `(function() {\n${withoutAutoInit}\nglobalThis.__AdminDashboard = AdminDashboard;\n})();`;
    vm.runInThisContext(wrapped, { filename: ADMIN_JS_PATH });
    return globalThis.__AdminDashboard;
}

function setupAdminDOM() {
    document.body.textContent = '';

    ['login-view', 'console-view', 'toast'].forEach((id) => {
        const el = document.createElement('div');
        el.id = id;
        document.body.appendChild(el);
    });
}

describe('AdminDashboard.showToast overlap regression', () => {
    let AdminDashboard;

    beforeEach(() => {
        vi.useFakeTimers();
        setupAdminDOM();
        localStorage.clear();
        AdminDashboard = loadAdminDashboardClass();
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it('keeps a second toast visible instead of being hidden by the first toast stale timer', () => {
        const app = new AdminDashboard();
        const toast = document.getElementById('toast');

        app.showToast('First message', 'success');
        // Advance partway through the first toast's 3000ms window.
        vi.advanceTimersByTime(1000);

        app.showToast('Second message', 'success');
        expect(toast.textContent).toBe('Second message');

        // Advance to when the FIRST toast's original timer would have fired
        // (2000ms after the second showToast call = 3000ms after the first).
        vi.advanceTimersByTime(2000);

        // The first toast's stale timer must not have hidden the second toast.
        expect(toast.style.display).toBe('block');
        expect(toast.style.opacity).not.toBe('0');
    });

    it('still hides the toast after its own full 3000ms + 300ms window elapses', () => {
        const app = new AdminDashboard();
        const toast = document.getElementById('toast');

        app.showToast('Only message', 'success');
        vi.advanceTimersByTime(3000);
        expect(toast.style.opacity).toBe('0');

        vi.advanceTimersByTime(300);
        expect(toast.style.display).toBe('none');
    });

    it('clears a pending inner (300ms) remove timer from a rapid overlapping toast', () => {
        const app = new AdminDashboard();
        const toast = document.getElementById('toast');

        app.showToast('First message', 'success');
        // Let the first toast fully fade (opacity 0) but not yet be removed.
        vi.advanceTimersByTime(3000);
        expect(toast.style.opacity).toBe('0');

        // A new toast arrives before the 300ms display:none timer fires.
        app.showToast('Second message', 'success');
        vi.advanceTimersByTime(300);

        // The stale inner timer must not have hidden the second toast.
        expect(toast.style.display).toBe('block');
        expect(toast.textContent).toBe('Second message');
    });
});

describe('AdminDashboard failure toasts', () => {
    let app;
    const toast = () => document.getElementById('toast');

    beforeEach(() => {
        vi.useFakeTimers();
        setupAdminDOM();
        localStorage.clear();
        const AdminDashboard = loadAdminDashboardClass();
        app = new AdminDashboard();
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it('leads with what failed and not just the upstream "Not Found" on a 404', () => {
        app.showFailureToast('Purge of q.dlq', 'Not Found', 404);
        expect(toast().firstChild.textContent).toBe('Purge of q.dlq failed');
        expect(toast().querySelector('.toast-detail').textContent).toBe('catalog-api answered 404');
        expect(toast().title).toBe('Not Found');
    });

    it('names a resolver failure in plain words and keeps the raw text as the tooltip', () => {
        const raw = '[Errno 8] nodename nor servname provided, or not known';
        app.showFailureToast('Trigger of discogs extraction', raw, 502);
        expect(toast().firstChild.textContent).toBe('Trigger of discogs extraction failed');
        expect(toast().querySelector('.toast-detail').textContent).toBe('host name not found');
        expect(toast().title).toBe(raw);
    });

    it('names a refused connection in plain words', () => {
        app.showFailureToast('Purge of q.dlq', '[Errno 61] Connection refused', 502);
        expect(toast().querySelector('.toast-detail').textContent).toBe('connection refused');
        expect(toast().title).toBe('[Errno 61] Connection refused');
    });

    it('names a timeout in plain words, and a missing body by its status', () => {
        expect(app.explainFailure('upstream timed out', 504).cause).toBe('timed out');
        expect(app.explainFailure(undefined, 500)).toEqual({ cause: 'catalog-api answered 500', raw: '' });
    });

    it('a plain toast has no detail line or tooltip', () => {
        app.showToast('Saved', 'success');
        expect(toast().textContent).toBe('Saved');
        expect(toast().title).toBe('');
    });
});
