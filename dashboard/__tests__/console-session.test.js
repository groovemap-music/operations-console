import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * The console shell's session boundary in the browser: admin.js owns the session and shows
 * either the login form or the console; dashboard.js reads nothing until it is told a session
 * is live, trades the cookie session for a single-use WebSocket ticket, and hands any refusal
 * back to admin.js instead of retrying blind. The bearer itself is an HttpOnly cookie neither
 * script can see, so nothing here ever stores or sends it.
 */
const here = dirname(fileURLToPath(import.meta.url));
const stripAutoInit = (code) => code.replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
const adminSource = stripAutoInit(readFileSync(resolve(here, '../static/admin.js'), 'utf8'));
const dashboardSource = stripAutoInit(readFileSync(resolve(here, '../static/dashboard.js'), 'utf8'));
const shellBody = readFileSync(resolve(here, '../static/index.html'), 'utf8').match(/<body[^>]*>([\s\S]*)<\/body>/)[1];

function loadClasses() {
    vm.runInThisContext(`(function() { ${adminSource}; globalThis.__ConsoleAdmin = AdminDashboard; })();`);
    vm.runInThisContext(`(function() { ${dashboardSource}; globalThis.__ConsoleDashboard = Dashboard; })();`);
    return { AdminDashboard: globalThis.__ConsoleAdmin, Dashboard: globalThis.__ConsoleDashboard };
}

function jsonResponse(status, body) {
    return { ok: status >= 200 && status < 300, status, json: async () => body };
}

const LIVE_SESSION = { admin_id: 'admin-1', email: 'ops@example.com', expires_at: new Date(Date.now() + 3600_000).toISOString() };

// Route fetches by URL; the session answer can change mid-test.
function installFetch(routes) {
    const fetchMock = vi.fn(async (url) => {
        const path = new URL(url, 'http://console.test').pathname;
        const handler = routes[path];
        if (!handler) return jsonResponse(404, {});
        return handler();
    });
    globalThis.fetch = fetchMock;
    return fetchMock;
}

const visible = (id) => document.getElementById(id).style.display !== 'none';
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
const CONSOLE_HEADER = { 'X-GrooveMap-Console': '1' };
const NO_SESSION = () => jsonResponse(401, { reason: 'missing' });

class FakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static instances = [];
    constructor(url) {
        this.url = url;
        this.readyState = FakeWebSocket.CONNECTING;
        this.closedWith = null;
        FakeWebSocket.instances.push(this);
    }
    close(code) {
        this.closedWith = code ?? 1005;
        this.readyState = 3;
    }
    serverClose(code) {
        this.readyState = 3;
        this.onclose?.({ code });
    }
    serverOpen() {
        this.readyState = FakeWebSocket.OPEN;
        this.onopen?.();
    }
    serverMessage(data) {
        this.onmessage?.({ data: JSON.stringify(data) });
    }
}

// Each test builds fresh instances that listen on the one jsdom document; remove every listener
// a test added so an earlier test's instances cannot answer a later test's events.
const addedListeners = [];
const addListener = document.addEventListener.bind(document);
document.addEventListener = (type, listener, options) => {
    addedListeners.push([type, listener, options]);
    addListener(type, listener, options);
};

let classes;
let events;
// A dashboard a test leaves running keeps its timers after the test: on the real clock one could
// fire during a later test and open a socket that test counts. afterEach stops every one.
const startedDashboards = [];

beforeEach(() => {
    document.body.innerHTML = shellBody;
    localStorage.clear();
    FakeWebSocket.instances = [];
    globalThis.WebSocket = FakeWebSocket;
    events = [];
    for (const name of ['console:authenticated', 'console:signed-out', 'console:session-check']) {
        document.addEventListener(name, (event) => events.push({ name, detail: event.detail }));
    }
    classes = loadClasses();
});

afterEach(() => {
    for (const dashboard of startedDashboards.splice(0)) dashboard.stop();
    vi.useRealTimers();
    for (const [type, listener, options] of addedListeners.splice(0)) {
        document.removeEventListener(type, listener, options);
    }
});

describe('admin.js owns the session', () => {
    it('asks the console once and shows only the login form, without a reason, when there is no session', async () => {
        const fetchMock = installFetch({ '/api/session': NO_SESSION });
        new classes.AdminDashboard();
        await flush();
        expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/session']);
        expect(visible('login-view')).toBe(true);
        expect(visible('console-view')).toBe(false);
        expect(document.getElementById('login-reason').style.display).toBe('none');
    });

    it('opens the console on the Overview tab once catalog-api confirms the session', async () => {
        const fetchMock = installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/api/queue-prefixes': () => jsonResponse(200, { discogs: 'groovemap-discogs', musicbrainz: 'groovemap-musicbrainz' }),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        });
        new classes.AdminDashboard();
        await flush();

        expect(fetchMock.mock.calls[0][0]).toBe('/api/session');
        expect(fetchMock.mock.calls[0][1].headers).toEqual(CONSOLE_HEADER);
        expect(visible('console-view')).toBe(true);
        expect(visible('login-view')).toBe(false);
        expect(visible('tab-overview')).toBe(true);
        expect(visible('tab-extractions')).toBe(false);
        const tabs = [...document.querySelectorAll('.tab-btn')].map((btn) => btn.dataset.tab);
        expect(tabs[0]).toBe('overview');
        expect(tabs.slice(1)).toEqual(['extractions', 'dlq', 'users', 'storage', 'queue-trends', 'system-health', 'audit-log', 'extraction-analysis', 'ledger']);
        expect(document.querySelector('.tab-btn.active').dataset.tab).toBe('overview');
        expect(document.getElementById('admin-email').textContent).toBe('ops@example.com');
        expect(events).toContainEqual({ name: 'console:authenticated', detail: { session: 1 } });
        expect(localStorage.length).toBe(0);
    });

    it.each([
        [401, { reason: 'invalid' }, 'Your session expired or was revoked. Sign in again.'],
        [503, { reason: 'unavailable' }, 'catalog-api is unreachable, so your session could not be verified. The console resumes by itself once it is back.'],
    ])('returns a cookie session answered %i to the login form with its reason', async (status, body, message) => {
        installFetch({ '/api/session': () => jsonResponse(status, body) });
        new classes.AdminDashboard();
        await flush();

        expect(visible('login-view')).toBe(true);
        expect(visible('console-view')).toBe(false);
        expect(document.getElementById('login-reason').textContent).toBe(message);
        expect(document.getElementById('login-reason').style.display).toBe('block');
    });

    it('reports an unreachable console as its own reason', async () => {
        globalThis.fetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
        new classes.AdminDashboard();
        await flush();
        expect(document.getElementById('login-reason').dataset.reason).toBe('console-unreachable');
    });

    it('returns to the login form with a reason when the session expires mid-use', async () => {
        vi.useFakeTimers();
        let sessionStatus = 200;
        installFetch({
            '/api/session': () => (sessionStatus === 200 ? jsonResponse(200, LIVE_SESSION) : jsonResponse(401, { reason: 'invalid' })),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        });
        new classes.AdminDashboard();
        await flush();
        expect(visible('console-view')).toBe(true);

        sessionStatus = 401;
        await vi.advanceTimersByTimeAsync(15000);

        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe('invalid');
        expect(events.map((event) => event.name)).toContain('console:signed-out');
    });

    it('re-checks the session just after its own expiry', async () => {
        vi.useFakeTimers();
        const expiresAt = new Date(Date.now() + 5000).toISOString();
        let expired = false;
        installFetch({
            '/api/session': () => (expired ? jsonResponse(401, { reason: 'invalid' }) : jsonResponse(200, { ...LIVE_SESSION, expires_at: expiresAt })),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        });
        new classes.AdminDashboard();
        await flush();
        expired = true;

        await vi.advanceTimersByTimeAsync(6100);

        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe('invalid');
    });

    it.each([
        [200, 'You signed out.'],
        [204, 'You signed out.'],
        [401, 'You signed out.'],
        [502, 'You are signed out of this browser, but catalog-api did not confirm the sign-out, so the session may still be valid until it expires.'],
        [503, 'You are signed out of this browser, but catalog-api did not confirm the sign-out, so the session may still be valid until it expires.'],
        [null, 'You are signed out of this browser, but catalog-api did not confirm the sign-out, so the session may still be valid until it expires.'],
    ])('reports a logout answered %s honestly and ends the session either way', async (status, message) => {
        const fetchMock = installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
            '/admin/api/logout': () => {
                if (status === null) throw new TypeError('Failed to fetch');
                return jsonResponse(status, {});
            },
        });
        const app = new classes.AdminDashboard();
        await flush();

        await app.logout();

        const logoutCall = fetchMock.mock.calls.find(([url]) => url === '/admin/api/logout');
        expect(logoutCall[1]).toEqual({ method: 'POST', headers: CONSOLE_HEADER });
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').textContent).toBe(message);
        expect(events.map((event) => event.name)).toContain('console:signed-out');
        // Any answer means the console cleared the cookie; with none, the next load signs out again.
        expect(localStorage.getItem('console_signout_pending')).toBe(status === null ? '1' : null);
    });

    it('finishes a sign-out that never reached the console before resuming anything', async () => {
        localStorage.setItem('console_signout_pending', '1');
        const fetchMock = installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/admin/api/logout': () => jsonResponse(200, {}),
        });
        new classes.AdminDashboard();
        await flush();

        expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/admin/api/logout']);
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').textContent).toBe('You signed out.');
        expect(localStorage.getItem('console_signout_pending')).toBeNull();
    });

    it('signs out and removes a bearer an older console left in localStorage', async () => {
        localStorage.setItem('admin_token', 'legacy-token');
        localStorage.setItem('admin_email', 'ops@example.com');
        const fetchMock = installFetch({ '/api/session': NO_SESSION, '/admin/api/logout': () => jsonResponse(200, {}) });
        new classes.AdminDashboard();
        expect(localStorage.getItem('admin_token')).toBeNull();
        await flush();

        expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/admin/api/logout', '/api/session']);
        expect(fetchMock.mock.calls[0][1].headers).toEqual({ Authorization: 'Bearer legacy-token' });
        expect(localStorage.length).toBe(0);
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').style.display).toBe('none');
    });

    it('signs in without keeping anything in script-readable storage', async () => {
        let signedIn = false;
        const fetchMock = installFetch({
            '/api/session': () => (signedIn ? jsonResponse(200, LIVE_SESSION) : NO_SESSION()),
            '/admin/api/login': () => { signedIn = true; return jsonResponse(200, { expires_in: 3600 }); },
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        });
        const app = new classes.AdminDashboard();
        await flush();
        document.getElementById('login-email').value = 'ops@example.com';
        document.getElementById('login-password').value = 'secret';

        await app.login();
        await flush();

        const loginCall = fetchMock.mock.calls.find(([url]) => url === '/admin/api/login');
        expect(loginCall[1].headers).toEqual({ ...CONSOLE_HEADER, 'Content-Type': 'application/json' });
        expect(visible('console-view')).toBe(true);
        expect(localStorage.length).toBe(0);
        expect(events).toContainEqual({ name: 'console:authenticated', detail: { session: 2 } });
    });

    it.each([
        ['http:', ['plain HTTP', 'SESSION_COOKIE_SECURE=false', 'Use HTTPS', 'trust', 'password and the session can be read']],
        ['https:', ['allows cookies for this site']],
    ])('says the browser did not keep the session cookie after a login over %s', async (protocol, expected) => {
        const fetchMock = installFetch({
            '/api/session': () => NO_SESSION(),
            '/admin/api/login': () => jsonResponse(200, { expires_in: 3600 }),
        });
        const app = new classes.AdminDashboard();
        app.pageProtocol = () => protocol;
        await flush();
        document.getElementById('login-email').value = 'ops@example.com';
        document.getElementById('login-password').value = 'secret';

        await app.login();
        await flush();

        expect(fetchMock.mock.calls.filter(([url]) => url === '/admin/api/login')).toHaveLength(1);
        expect(visible('login-view')).toBe(true);
        const reason = document.getElementById('login-reason');
        expect(reason.dataset.reason).toBe('cookie-dropped');
        expect(reason.textContent).toContain('did not keep the session cookie');
        for (const text of expected) expect(reason.textContent).toContain(text);
        expect(reason.textContent).not.toContain('expired');
        if (protocol === 'https:') {
            expect(reason.textContent).not.toContain('SESSION_COOKIE_SECURE');
            expect(reason.textContent).not.toContain('plain HTTP');
        }
    });

    it('reports a mid-use check that finds no cookie at all as an ended session', async () => {
        vi.useFakeTimers();
        let sessionStatus = 200;
        installFetch({
            '/api/session': () => (sessionStatus === 200 ? jsonResponse(200, LIVE_SESSION) : NO_SESSION()),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        });
        new classes.AdminDashboard();
        await flush();

        sessionStatus = 401;  // the browser dropped the cookie at its Max-Age, or the console cleared it
        await vi.advanceTimersByTimeAsync(15000);

        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe('invalid');
    });

    it('keeps the sign-out reason when an admin call answers 401 after it', async () => {
        let answerStorage;
        installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
            '/admin/api/logout': () => jsonResponse(200, {}),
            '/admin/api/storage': () => new Promise((resolve) => { answerStorage = resolve; }),
        });
        const app = new classes.AdminDashboard();
        await flush();

        const inFlight = app.authFetch('/admin/api/storage');
        await app.logout();
        answerStorage(jsonResponse(401, { detail: 'Invalid or expired token' }));

        await expect(inFlight).rejects.toThrow('Session expired');
        expect(document.getElementById('login-reason').textContent).toBe('You signed out.');
    });

    // The revocation makes catalog-api refuse a read still in flight; whichever answer lands
    // first, the user asked to sign out and must never be told the session expired.
    it.each([
        ['before', 'authFetch'],
        ['before', 'verifySession'],
        ['after', 'authFetch'],
        ['after', 'verifySession'],
    ])('reports a sign-out as "You signed out." when the refused read lands %s the logout answer (%s)', async (order, read) => {
        let answerRead;
        let answerLogout;
        let sessionCalls = 0;
        installFetch({
            '/api/session': () => {
                sessionCalls += 1;
                if (read === 'verifySession' && sessionCalls > 1) return new Promise((resolve) => { answerRead = resolve; });
                return jsonResponse(200, LIVE_SESSION);
            },
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
            '/admin/api/logout': () => new Promise((resolve) => { answerLogout = resolve; }),
            '/admin/api/storage': () => new Promise((resolve) => { answerRead = resolve; }),
        });
        const app = new classes.AdminDashboard();
        await flush();
        const reasons = [];
        const showLogin = app.showLogin.bind(app);
        app.showLogin = (reason) => { reasons.push(reason); showLogin(reason); };
        events.length = 0;

        const inFlight = read === 'authFetch' ? app.authFetch('/admin/api/storage') : app.verifySession();
        const settled = inFlight.then(() => null, (error) => error);
        const loggingOut = app.logout();
        await flush();
        const refuse = () => answerRead(read === 'authFetch'
            ? jsonResponse(401, { detail: 'Invalid or expired token' })
            : NO_SESSION());
        const confirm = () => answerLogout(jsonResponse(200, {}));
        if (order === 'before') { refuse(); await flush(); confirm(); } else { confirm(); await flush(); refuse(); }
        await loggingOut;
        await settled;

        expect(reasons).toEqual(['signed-out']);
        expect(document.getElementById('login-reason').textContent).toBe('You signed out.');
        expect(document.getElementById('login-reason').dataset.reason).toBe('signed-out');
        expect(events.filter((event) => event.name === 'console:signed-out')).toHaveLength(1);
    });

    it('still reports an unconfirmed sign-out when a read is refused during it', async () => {
        let answerStorage;
        installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
            '/admin/api/logout': () => { throw new TypeError('Failed to fetch'); },
            '/admin/api/storage': () => new Promise((resolve) => { answerStorage = resolve; }),
        });
        const app = new classes.AdminDashboard();
        await flush();

        const settled = app.authFetch('/admin/api/storage').catch((error) => error);
        const loggingOut = app.logout();
        answerStorage(jsonResponse(401, { detail: 'Invalid or expired token' }));
        await loggingOut;
        await settled;

        expect(document.getElementById('login-reason').dataset.reason).toBe('signed-out-unconfirmed');
    });

    it('treats a 401 from any admin call as an ended session', async () => {
        installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
            '/admin/api/storage': () => jsonResponse(401, { detail: 'Invalid or expired token' }),
        });
        const app = new classes.AdminDashboard();
        await flush();

        await expect(app.authFetch('/admin/api/storage')).rejects.toThrow('Session expired');
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe('invalid');
    });

    it('answers a session check from the live view by re-announcing a live session', async () => {
        installFetch({
            '/api/session': () => jsonResponse(200, LIVE_SESSION),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        });
        new classes.AdminDashboard();
        await flush();
        events.length = 0;

        document.dispatchEvent(new CustomEvent('console:session-check'));
        await flush();

        expect(events.map((event) => event.name)).toEqual(['console:session-check', 'console:authenticated']);
    });
});

// A catalog-api outage is not an ending. While the console holds a session catalog-api confirmed
// moments ago, it answers `verified: false` with a `grace_until`: the console stays open, read-only.
// Once that grace is over (or the console never confirmed the session), the login form shows the
// outage and keeps asking by itself, so the console comes back without a reload.
describe('a catalog-api outage keeps the console readable and comes back by itself', () => {
    const GRACE_SESSION = () => ({ ...LIVE_SESSION, verified: false, grace_until: new Date(Date.now() + 300_000).toISOString() });
    const VERIFIED_SESSION = () => ({ ...LIVE_SESSION, verified: true, grace_until: null });
    const actionButtons = () => [...document.querySelectorAll('[data-console-action]')];
    const posts = (fetchMock) => fetchMock.mock.calls.filter(([, options]) => options?.method === 'POST').map(([url]) => url);

    function consoleRoutes(session) {
        return {
            '/api/session': () => session(),
            '/api/queue-prefixes': () => jsonResponse(200, { discogs: 'groovemap-discogs', musicbrainz: 'groovemap-musicbrainz' }),
            '/admin/api/extractions': () => jsonResponse(200, { extractions: [] }),
        };
    }

    // A reading in which every DLQ holds messages, so only the read-only state can disable them.
    function announceParkedMessages() {
        document.dispatchEvent(new CustomEvent('console:reading', {
            detail: { reading: { pipelines: { discogs: { queues_available: true, queues: [] }, musicbrainz: { queues_available: true, queues: [] } } }, stale: false },
        }));
    }

    it('keeps the console open mid-use, with a banner and every action disabled, then lifts it once verified', async () => {
        vi.useFakeTimers();
        let answer = () => jsonResponse(200, VERIFIED_SESSION());
        const fetchMock = installFetch(consoleRoutes(() => answer()));
        const app = new classes.AdminDashboard();
        await flush();
        expect(visible('console-view')).toBe(true);
        expect(document.getElementById('session-read-only-banner').hidden).toBe(true);
        expect(actionButtons().filter((button) => !button.dataset.dlqAction).every((button) => !button.disabled)).toBe(true);

        answer = () => jsonResponse(200, GRACE_SESSION());
        await vi.advanceTimersByTimeAsync(15000);

        expect(visible('console-view')).toBe(true);
        expect(visible('login-view')).toBe(false);
        expect(events.map((event) => event.name)).not.toContain('console:signed-out');
        const banner = document.getElementById('session-read-only-banner');
        expect(banner.hidden).toBe(false);
        expect(banner.getAttribute('role')).toBe('status');
        expect(document.getElementById('session-read-only-detail').textContent).toMatch(/read-only until .+: every action is disabled/);
        expect(document.getElementById('console-view').hasAttribute('data-read-only')).toBe(true);
        expect(actionButtons().length).toBeGreaterThanOrEqual(4);
        for (const button of actionButtons()) expect(button.disabled, button.id || button.dataset.dlqAction).toBe(true);

        // Even a caller that skips the disabled button sends nothing that changes state.
        vi.spyOn(globalThis, 'confirm').mockReturnValue(true);
        await app.triggerExtraction('discogs');
        await app.purgeDlq('groovemap-discogs-artists-dlq');
        await app.replayDlq('groovemap-discogs-artists-dlq');
        expect(posts(fetchMock)).toEqual([]);
        expect(document.getElementById('trigger-discogs-btn').disabled).toBe(true);

        answer = () => jsonResponse(200, VERIFIED_SESSION());
        await vi.advanceTimersByTimeAsync(15000);

        expect(document.getElementById('session-read-only-banner').hidden).toBe(true);
        expect(document.getElementById('console-view').hasAttribute('data-read-only')).toBe(false);
        expect(document.getElementById('trigger-discogs-btn').disabled).toBe(false);
        expect(document.getElementById('ea-ai-generate-btn').disabled).toBe(false);
    });

    it('opens read-only straight away when the first answer is already a grace', async () => {
        installFetch(consoleRoutes(() => jsonResponse(200, GRACE_SESSION())));
        new classes.AdminDashboard();
        await flush();
        announceParkedMessages();

        expect(visible('console-view')).toBe(true);
        expect(document.getElementById('session-read-only-banner').hidden).toBe(false);
        for (const button of actionButtons()) expect(button.disabled).toBe(true);
    });

    it.each(['unavailable', 'console-unreachable'])('retries a login form shown for %s by itself and resumes without a reload', async (reason) => {
        vi.useFakeTimers();
        let up = false;
        const fetchMock = installFetch(consoleRoutes(() => {
            if (up) return jsonResponse(200, VERIFIED_SESSION());
            if (reason === 'console-unreachable') throw new TypeError('Failed to fetch');
            return jsonResponse(503, { reason });
        }));
        new classes.AdminDashboard();
        await flush();
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe(reason);

        await vi.advanceTimersByTimeAsync(10000);
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe(reason);
        const sessionChecks = () => fetchMock.mock.calls.filter(([url]) => url === '/api/session').length;
        expect(sessionChecks()).toBe(2);

        up = true;
        await vi.advanceTimersByTimeAsync(10000);

        expect(visible('console-view')).toBe(true);
        expect(visible('login-view')).toBe(false);
        expect(events.map((event) => event.name)).toContain('console:authenticated');
    });

    it('returns to the login form mid-use once the grace is over, and resumes by itself after the outage', async () => {
        vi.useFakeTimers();
        let answer = () => jsonResponse(200, VERIFIED_SESSION());
        installFetch(consoleRoutes(() => answer()));
        new classes.AdminDashboard();
        await flush();

        answer = () => jsonResponse(503, { reason: 'unavailable' });
        await vi.advanceTimersByTimeAsync(15000);
        expect(visible('login-view')).toBe(true);
        expect(document.getElementById('login-reason').dataset.reason).toBe('unavailable');

        answer = () => jsonResponse(200, VERIFIED_SESSION());
        await vi.advanceTimersByTimeAsync(10000);
        expect(visible('console-view')).toBe(true);
        expect(document.getElementById('session-read-only-banner').hidden).toBe(true);
    });

    it('stops retrying once the session turns out to have ended', async () => {
        vi.useFakeTimers();
        let answer = () => jsonResponse(503, { reason: 'unavailable' });
        const fetchMock = installFetch(consoleRoutes(() => answer()));
        new classes.AdminDashboard();
        await flush();

        answer = () => jsonResponse(401, { reason: 'invalid' });
        await vi.advanceTimersByTimeAsync(10000);
        expect(document.getElementById('login-reason').dataset.reason).toBe('invalid');

        const checks = fetchMock.mock.calls.length;
        await vi.advanceTimersByTimeAsync(60000);
        expect(fetchMock.mock.calls.length).toBe(checks);
        expect(visible('login-view')).toBe(true);
    });

    it('never retries a login form shown for an ended session', async () => {
        vi.useFakeTimers();
        const fetchMock = installFetch(consoleRoutes(() => jsonResponse(401, { reason: 'invalid' })));
        new classes.AdminDashboard();
        await flush();
        const checks = fetchMock.mock.calls.length;

        await vi.advanceTimersByTimeAsync(60000);
        expect(fetchMock.mock.calls.length).toBe(checks);
    });

    it('lets a sign-in during the outage win over a retry still in flight', async () => {
        vi.useFakeTimers();
        let release;
        let held = false;
        const fetchMock = installFetch({
            ...consoleRoutes(() => {
                if (!held) return jsonResponse(503, { reason: 'unavailable' });
                return new Promise((resolve) => { release = () => resolve(jsonResponse(401, { reason: 'invalid' })); });
            }),
            '/admin/api/login': () => jsonResponse(200, {}),
        });
        const app = new classes.AdminDashboard();
        await flush();

        held = true;
        await vi.advanceTimersByTimeAsync(10000);  // the retry's check is now in flight
        held = false;
        fetchMock.mockClear();
        installFetch({ ...consoleRoutes(() => jsonResponse(200, VERIFIED_SESSION())), '/admin/api/login': () => jsonResponse(200, {}) });
        document.getElementById('login-email').value = 'ops@example.com';
        document.getElementById('login-password').value = 'secret';
        await app.login();
        expect(visible('console-view')).toBe(true);

        release();  // the stale retry answers "invalid" for the earlier generation
        await flush();
        expect(visible('console-view')).toBe(true);
    });
});

describe('dashboard.js reads only inside a session', () => {
    function startedDashboard(routes) {
        const fetchMock = installFetch(routes);
        const dashboard = new classes.Dashboard();
        startedDashboards.push(dashboard);
        return { dashboard, fetchMock };
    }

    it('reads nothing until a session is announced', () => {
        const { fetchMock } = startedDashboard({});
        expect(fetchMock).not.toHaveBeenCalled();
        expect(FakeWebSocket.instances).toHaveLength(0);
    });

    it('trades the cookie session for a ticket and opens the socket with it', async () => {
        const { fetchMock } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [], timestamp: new Date().toISOString() }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: 'single-use', expires_in: 30 }),
        });
        document.dispatchEvent(new CustomEvent('console:authenticated', { detail: { session: 1 } }));
        await flush();

        const ticketCall = fetchMock.mock.calls.find(([url]) => url === '/api/ws-ticket');
        expect(ticketCall[1]).toMatchObject({ method: 'POST', headers: CONSOLE_HEADER });
        const metricsCall = fetchMock.mock.calls.find(([url]) => url === '/api/metrics');
        expect(metricsCall[1].headers).toEqual(CONSOLE_HEADER);
        expect(FakeWebSocket.instances).toHaveLength(1);
        expect(FakeWebSocket.instances[0].url).toMatch(/\/ws\?ticket=single-use$/);
    });

    it('hands a 4401 close back to admin.js instead of reconnecting', async () => {
        vi.useFakeTimers();
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: 't1' }),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);

        FakeWebSocket.instances[0].serverClose(4401);
        await vi.advanceTimersByTimeAsync(10000);

        expect(events.map((event) => event.name)).toContain('console:session-check');
        expect(FakeWebSocket.instances).toHaveLength(1);
        expect(dashboard.reconnectTimer).toBeNull();
    });

    it('reconnects with a fresh ticket after an ordinary drop', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: `t${++issued}` }),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);

        FakeWebSocket.instances[0].serverClose(1006);
        await vi.advanceTimersByTimeAsync(5000);

        expect(FakeWebSocket.instances).toHaveLength(2);
        expect(FakeWebSocket.instances[1].url).toMatch(/ticket=t2$/);
        expect(events.map((event) => event.name)).not.toContain('console:session-check');
    });

    it('asks for a session check when the ticket request is refused with 401', async () => {
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(401, { reason: 'invalid' }),
        });
        dashboard.start(1);
        await flush();

        expect(FakeWebSocket.instances).toHaveLength(0);
        expect(events.map((event) => event.name)).toContain('console:session-check');
    });

    it('backs off instead of asking for a session check when the ticket request gets 503', async () => {
        vi.useFakeTimers();
        let ticketStatus = 503;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => (ticketStatus === 503 ? jsonResponse(503, { reason: 'unavailable' }) : jsonResponse(200, { ticket: 't1' })),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);
        expect(events.map((event) => event.name)).not.toContain('console:session-check');

        ticketStatus = 200;
        await vi.advanceTimersByTimeAsync(4999);
        expect(FakeWebSocket.instances).toHaveLength(0);
        await vi.advanceTimersByTimeAsync(1);
        expect(FakeWebSocket.instances).toHaveLength(1);
    });

    it('retries a 4503 close on an exponential backoff capped at 60 s, without a session check', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: `t${++issued}` }),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);

        // Two jumps per close, not a second-by-second walk: just short of the delay nothing has
        // happened, and the last millisecond brings exactly one new socket. Few steps keep the test
        // quick on a starved machine, and each failure names the close and the delay it broke.
        for (const [attempt, delay] of [5000, 10000, 20000, 40000, 60000, 60000].entries()) {
            const socket = FakeWebSocket.instances.at(-1);
            socket.serverOpen();
            socket.serverClose(4503);
            const before = FakeWebSocket.instances.length;
            await vi.advanceTimersByTimeAsync(delay - 1);
            expect(FakeWebSocket.instances.length, `close ${attempt + 1}: reconnected before ${delay} ms`).toBe(before);
            await vi.advanceTimersByTimeAsync(1);
            expect(FakeWebSocket.instances.length, `close ${attempt + 1}: no reconnect ${delay} ms after the close`).toBe(before + 1);
        }

        expect(events.map((event) => event.name)).not.toContain('console:session-check');
    });

    it('reconnects on the backoff when the ticket answer carries no ticket', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => (issued++ === 0 ? jsonResponse(200, {}) : jsonResponse(200, { ticket: 't2' })),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);
        expect(FakeWebSocket.instances).toHaveLength(0);
        await vi.advanceTimersByTimeAsync(5000);
        expect(FakeWebSocket.instances).toHaveLength(1);
    });

    it('asks again for the new session when it was signed out and in while a ticket was pending', async () => {
        vi.useFakeTimers();
        const pending = [];
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => new Promise((resolve) => pending.push(resolve)),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);
        dashboard.stop();
        dashboard.start(2);
        await vi.advanceTimersByTimeAsync(0);
        pending[0](jsonResponse(401, { reason: 'expired' }));
        await vi.advanceTimersByTimeAsync(0);
        expect(pending).toHaveLength(2);
        pending[1](jsonResponse(200, { ticket: 't2' }));
        await vi.advanceTimersByTimeAsync(0);
        expect(FakeWebSocket.instances).toHaveLength(1);
        expect(FakeWebSocket.instances[0].url).toContain('ticket=t2');
    });

    it('reconnects on the backoff, with one socket, when a ticket request is never answered', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => (issued++ === 0 ? new Promise(() => {}) : jsonResponse(200, { ticket: 't2' })),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(9999);
        expect(FakeWebSocket.instances).toHaveLength(0);
        await vi.advanceTimersByTimeAsync(1);  // the request times out at 10 s
        expect(FakeWebSocket.instances).toHaveLength(0);
        await vi.advanceTimersByTimeAsync(5000);  // then the backoff
        expect(FakeWebSocket.instances).toHaveLength(1);
        expect(FakeWebSocket.instances[0].url).toContain('ticket=t2');
        await vi.advanceTimersByTimeAsync(60000);
        expect(FakeWebSocket.instances).toHaveLength(1);
    });

    it('times out a ticket answer whose body never arrives', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => (issued++ === 0
                ? { ok: true, status: 200, json: () => new Promise(() => {}) }
                : jsonResponse(200, { ticket: 't2' })),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(15000);
        expect(FakeWebSocket.instances).toHaveLength(1);
    });

    it('gives a new session its own ticket at once when the old request never answered', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => (issued++ === 0 ? new Promise(() => {}) : jsonResponse(200, { ticket: 't2' })),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(3000);
        dashboard.stop();
        dashboard.start(2);
        await vi.advanceTimersByTimeAsync(0);
        expect(FakeWebSocket.instances).toHaveLength(1);
        await vi.advanceTimersByTimeAsync(120000);  // the abandoned request's timer must add nothing
        expect(FakeWebSocket.instances).toHaveLength(1);
    });

    it('opens no second socket when an abandoned ticket answers late', async () => {
        vi.useFakeTimers();
        const pending = [];
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => new Promise((resolve) => pending.push(resolve)),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);
        dashboard.stop();
        dashboard.start(2);
        await vi.advanceTimersByTimeAsync(0);
        pending[0](jsonResponse(200, { ticket: 'old' }));
        pending[1](jsonResponse(200, { ticket: 'new' }));
        await vi.advanceTimersByTimeAsync(0);
        expect(FakeWebSocket.instances.map((socket) => socket.url)).toEqual([expect.stringContaining('ticket=new')]);
    });

    it('resets the backoff once a socket delivers data', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: `t${++issued}` }),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);
        FakeWebSocket.instances[0].serverClose(4503);
        await vi.advanceTimersByTimeAsync(5000);
        FakeWebSocket.instances[1].serverClose(4503);
        await vi.advanceTimersByTimeAsync(10000);
        expect(FakeWebSocket.instances).toHaveLength(3);

        FakeWebSocket.instances[2].serverMessage({ type: 'metrics_update', data: { pipelines: {}, databases: [] } });
        FakeWebSocket.instances[2].serverClose(1006);
        await vi.advanceTimersByTimeAsync(5000);
        expect(FakeWebSocket.instances).toHaveLength(4);
    });

    it('reconnects on the backoff, not at once, when a 4401 is followed by a confirmed session', async () => {
        vi.useFakeTimers();
        let issued = 0;
        const { dashboard } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: `t${++issued}` }),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);

        // The cache still vouches for the session, so admin.js re-announces it straight away.
        for (let round = 0; round < 3; round++) {
            FakeWebSocket.instances.at(-1).serverClose(4401);
            document.dispatchEvent(new CustomEvent('console:authenticated', { detail: { session: 1 } }));
            await vi.advanceTimersByTimeAsync(0);
        }
        expect(FakeWebSocket.instances).toHaveLength(1);
        await vi.advanceTimersByTimeAsync(5000);
        expect(FakeWebSocket.instances).toHaveLength(2);
    });

    it('closes the socket and stays quiet once signed out', async () => {
        vi.useFakeTimers();
        const { dashboard, fetchMock } = startedDashboard({
            '/api/metrics': () => jsonResponse(200, { pipelines: {}, databases: [] }),
            '/api/ws-ticket': () => jsonResponse(200, { ticket: 't1' }),
        });
        dashboard.start(1);
        await vi.advanceTimersByTimeAsync(0);
        const socket = FakeWebSocket.instances[0];
        const callsBefore = fetchMock.mock.calls.length;

        document.dispatchEvent(new CustomEvent('console:signed-out'));
        socket.serverClose(1000);
        await vi.advanceTimersByTimeAsync(10000);

        expect(socket.closedWith).toBe(1000);
        expect(FakeWebSocket.instances).toHaveLength(1);
        expect(fetchMock.mock.calls.length).toBe(callsBefore);
        expect(document.querySelector('.status-text').dataset.feed).toBe('disconnected');
    });
});
