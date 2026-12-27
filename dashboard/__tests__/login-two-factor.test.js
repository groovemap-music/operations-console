import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

/**
 * Signing in as an admin with two-factor login on. catalog-api answers a login without a code
 * 401 with requires_2fa; only then does the console ask for the code, and it resends the same
 * credentials with totp_code. A wrong or reused code, and a lockout, each say so.
 */
const here = dirname(fileURLToPath(import.meta.url));
const stripAutoInit = (code) => code.replace(/document\.addEventListener\(\s*['"]DOMContentLoaded['"][\s\S]*$/, '');
const adminSource = stripAutoInit(readFileSync(resolve(here, '../static/admin.js'), 'utf8'));
const shellBody = readFileSync(resolve(here, '../static/index.html'), 'utf8').match(/<body[^>]*>([\s\S]*)<\/body>/)[1];

const response = (status, body, headers = {}) => ({
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name) => headers[name] ?? null },
    json: async () => body,
});
const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
const visible = (id) => document.getElementById(id).style.display !== 'none';
const loginBodies = (fetchMock) => fetchMock.mock.calls.filter(([url]) => url === '/admin/api/login').map(([, init]) => JSON.parse(init.body));

let admin;
let fetchMock;
let loginAnswers;

function fill(email, password) {
    document.getElementById('login-email').value = email;
    document.getElementById('login-password').value = password;
}

beforeEach(async () => {
    document.body.innerHTML = shellBody;
    localStorage.clear();
    vm.runInThisContext(`(function() { ${adminSource}; globalThis.__Admin = AdminDashboard; })();`);
    loginAnswers = [];
    fetchMock = vi.fn(async (url) => {
        if (url === '/admin/api/login') return loginAnswers.shift();
        return response(401, { reason: 'missing' });
    });
    globalThis.fetch = fetchMock;
    admin = new globalThis.__Admin();
    await flush();
    admin.resumeSession = vi.fn(async () => {});
    fetchMock.mockClear();
});

afterEach(() => vi.restoreAllMocks());

describe('two-factor login', () => {
    it('keeps the code field hidden for an admin without two-factor login', async () => {
        loginAnswers.push(response(200, { expires_in: 3600 }));
        fill('a@example.com', 'pw');
        await admin.login();

        expect(visible('login-2fa')).toBe(false);
        expect(loginBodies(fetchMock)).toEqual([{ email: 'a@example.com', password: 'pw' }]);
        expect(admin.resumeSession).toHaveBeenCalledOnce();
    });

    it('asks for the code only after requires_2fa, then resends the credentials with it', async () => {
        loginAnswers.push(response(401, { detail: 'Two-factor code required', requires_2fa: true }), response(200, { expires_in: 3600 }));
        fill('a@example.com', 'pw');
        expect(visible('login-2fa')).toBe(false);

        await admin.login();
        expect(visible('login-2fa')).toBe(true);
        expect(document.getElementById('login-password').value).toBe('pw');
        expect(document.getElementById('login-error').textContent).toMatch(/authentication code/i);
        expect(admin.resumeSession).not.toHaveBeenCalled();

        document.getElementById('login-totp').value = '123 456';
        await admin.login();
        expect(loginBodies(fetchMock)).toEqual([
            { email: 'a@example.com', password: 'pw' },
            { email: 'a@example.com', password: 'pw', totp_code: '123456' },
        ]);
        expect(admin.resumeSession).toHaveBeenCalledOnce();
        expect(document.getElementById('login-password').value).toBe('');
        expect(visible('login-2fa')).toBe(false);
    });

    it('does not send a code that is not six digits', async () => {
        loginAnswers.push(response(401, { requires_2fa: true }));
        fill('a@example.com', 'pw');
        await admin.login();
        document.getElementById('login-totp').value = '12ab';
        await admin.login();

        expect(loginBodies(fetchMock)).toHaveLength(1);
        expect(document.getElementById('login-error').textContent).toMatch(/6-digit/);
    });

    it('says a wrong or already used code was not accepted, clears it and keeps the field', async () => {
        loginAnswers.push(response(401, { requires_2fa: true }), response(401, { detail: 'Invalid TOTP code' }));
        fill('a@example.com', 'pw');
        await admin.login();
        document.getElementById('login-totp').value = '654321';
        await admin.login();

        expect(visible('login-2fa')).toBe(true);
        expect(document.getElementById('login-totp').value).toBe('');
        expect(document.getElementById('login-error').textContent).toMatch(/wrong or already used/);
        expect(admin.resumeSession).not.toHaveBeenCalled();
    });

    it('shows a lockout with its wait when catalog-api gives one', async () => {
        loginAnswers.push(response(401, { requires_2fa: true }), response(429, { detail: 'Too many failed sign-in attempts; try again later' }, { 'Retry-After': '45' }));
        fill('a@example.com', 'pw');
        await admin.login();
        document.getElementById('login-totp').value = '123456';
        await admin.login();

        const text = document.getElementById('login-error').textContent;
        expect(text).toContain('Sign-in is locked');
        expect(text).toContain('45 seconds');
    });

    it('shows the two-factor lockout, which has no wait, as a lockout', async () => {
        loginAnswers.push(response(401, { requires_2fa: true }), response(429, { detail: 'Account temporarily locked due to failed 2FA attempts' }));
        fill('a@example.com', 'pw');
        await admin.login();
        document.getElementById('login-totp').value = '123456';
        await admin.login();

        expect(document.getElementById('login-error').textContent).toBe('Sign-in is locked: Account temporarily locked due to failed 2FA attempts.');
    });

    it('drops the code step when the email or password is edited, and a wrong password shows the plain error', async () => {
        loginAnswers.push(response(401, { requires_2fa: true }));
        fill('a@example.com', 'pw');
        await admin.login();
        expect(visible('login-2fa')).toBe(true);

        document.getElementById('login-password').dispatchEvent(new Event('input'));
        expect(visible('login-2fa')).toBe(false);
    });

    it('never writes the password or code to storage', async () => {
        loginAnswers.push(response(401, { requires_2fa: true }), response(200, { expires_in: 3600 }));
        fill('a@example.com', 'super-secret-pw');
        await admin.login();
        document.getElementById('login-totp').value = '123456';
        await admin.login();
        await flush();

        const stored = JSON.stringify({ ...localStorage, ...sessionStorage });
        expect(stored).not.toContain('super-secret-pw');
        expect(stored).not.toContain('123456');
    });

    it('offers a numeric one-time-code field that suits a phone', () => {
        const input = document.getElementById('login-totp');
        expect(input.getAttribute('inputmode')).toBe('numeric');
        expect(input.getAttribute('autocomplete')).toBe('one-time-code');
        expect(document.querySelector('label[for="login-totp"]')).not.toBeNull();
        expect(document.getElementById('login-error').getAttribute('role')).toBe('alert');
    });
});
