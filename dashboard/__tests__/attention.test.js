import { describe, it, expect, beforeEach, vi } from 'vitest';
import { DATASTORES, discogs, loadAttention, makeDashboard, queue as queueOf } from './overview-helpers.js';

/**
 * The attention bar lists what needs an operator: a non-empty DLQ, a backlog with no consumer, a
 * queue stalled for a minute, an unhealthy or unknown service, an unavailable datastore, a
 * pipeline whose queue metrics are unavailable, and the Grafana alerts the console serves. Queue
 * conditions are the matrix cells' own assessments, so the bar cannot disagree with the matrix.
 */
const WORK = 'groovemap-discogs-graphinator-artists';
const DLQ = `${WORK}.dlq`;
// The server's verdicts, which the matrix and the bar render as given.
const STALLED = { kind: 'stalled', label: 'STALLED · no acks 1m' };
const NO_CONSUMER = { kind: 'no-consumer', label: 'NO CONSUMER' };
const SERVICE = (name, status) => ({ name, status });

describe('Attention.derive and Attention.overall', () => {
    const Attention = loadAttention();
    const cell = (health, dlq) => ({
        consumer: 'graphinator', consumerLabel: 'Graphinator', entity: 'artists', entityLabel: 'Artists', queue: WORK,
        health: { state: 'ok', kind: 'flowing', label: 'flowing', ...health },
        dlq: { state: 'ok', kind: 'dlq-empty', label: 'DLQ empty', ...dlq },
    });
    const pipeline = (extra = {}) => ({ id: 'discogs', label: 'Discogs', queuesUnavailable: false, services: [], cells: [], ...extra });
    const derive = (inputs) => Attention.derive({ pipelines: [], databases: [], alerts: [], ...inputs });

    it('is empty when nothing is wrong', () => {
        const items = derive({
            pipelines: [pipeline({ services: [SERVICE('graphinator', 'healthy'), SERVICE('extractor-discogs', 'extracting')], cells: [cell({}, {})] })],
            databases: [{ name: 'Neo4j', status: 'healthy' }],
        });
        expect(items).toEqual([]);
    });

    it('flags a backlog with no consumer as critical, linking to its cell', () => {
        const [item] = derive({ pipelines: [pipeline({ cells: [cell({ state: 'crit', kind: 'no-consumer', label: 'NO CONSUMER' })] })] });
        expect(item).toMatchObject({ severity: 'crit', kind: 'no-consumer', text: 'Discogs Artists → Graphinator: NO CONSUMER' });
        expect(item.target).toEqual({ type: 'cell', pipeline: 'discogs', consumer: 'graphinator', entity: 'artists' });
    });

    it('flags a stalled queue as critical', () => {
        const [item] = derive({ pipelines: [pipeline({ cells: [cell({ state: 'crit', kind: 'stalled', label: 'STALLED · no acks 1m' })] })] });
        expect(item).toMatchObject({ severity: 'crit', kind: 'stalled' });
    });

    it('flags a growing DLQ as critical and a static non-empty DLQ as a warning', () => {
        const growing = derive({ pipelines: [pipeline({ cells: [cell({}, { state: 'crit', kind: 'dlq-growing', label: 'DLQ +40 / 5m' })] })] });
        const flat = derive({ pipelines: [pipeline({ cells: [cell({}, { state: 'warn', kind: 'dlq-static', label: 'DLQ 12' })] })] });
        expect(growing[0]).toMatchObject({ severity: 'crit', kind: 'dlq-growing', target: { type: 'cell' } });
        expect(flat[0]).toMatchObject({ severity: 'warn', kind: 'dlq-static' });
    });

    it('ignores queues that are drained, flowing, or not yet reported', () => {
        const items = derive({ pipelines: [pipeline({ cells: [cell({ kind: 'drained' }), cell({ state: 'unknown', kind: 'missing' }, { state: 'unknown', kind: 'dlq-missing' })] })] });
        expect(items).toEqual([]);
    });

    it('flags an unhealthy service as critical and an unknown or starting one as a warning', () => {
        const items = derive({ pipelines: [pipeline({ services: [SERVICE('graphinator', 'unhealthy'), SERVICE('tableinator', 'unknown'), SERVICE('x', 'starting')] })] });
        expect(items.map(i => [i.severity, i.kind, i.text])).toEqual([
            ['crit', 'service-unhealthy', 'Discogs: graphinator is unhealthy'],
            ['warn', 'service-unknown', 'Discogs: tableinator is unknown'],
            ['warn', 'service-unknown', 'Discogs: x is starting'],
        ]);
        expect(items[0].target).toEqual({ type: 'service', service: 'graphinator' });
    });

    it('flags an unavailable datastore as critical, linking to the Storage tab', () => {
        const [item] = derive({ databases: [{ name: 'PostgreSQL', status: 'unhealthy' }, { name: 'Neo4j', status: 'healthy' }] });
        expect(item).toMatchObject({ severity: 'crit', kind: 'datastore-unavailable', text: 'PostgreSQL is unavailable', target: { type: 'tab', tab: 'storage' } });
    });

    it('flags unavailable queue metrics once per pipeline and skips that pipeline\'s cells', () => {
        const items = derive({ pipelines: [pipeline({ queuesUnavailable: true, cells: [cell({ state: 'crit', kind: 'stalled', label: 'x' })] })] });
        expect(items.map(i => [i.severity, i.kind])).toEqual([['warn', 'queues-unavailable']]);
    });

    it('lists Grafana alerts with their severity and link, and sorts critical items first', () => {
        const items = derive({
            pipelines: [pipeline({ cells: [cell({}, { state: 'warn', kind: 'dlq-static', label: 'DLQ 3' })] })],
            alerts: [{ name: 'HighLag', severity: 'crit', summary: 'lag > 10m', url: 'https://grafana.test/a' }, { name: 'Disk', severity: 'warn', summary: '', url: 'https://grafana.test/b' }],
        });
        expect(items.map(i => [i.severity, i.kind])).toEqual([['crit', 'grafana-alert'], ['warn', 'dlq-static'], ['warn', 'grafana-alert']]);
        expect(items[0]).toMatchObject({ text: 'HighLag: lag > 10m', target: { type: 'grafana', url: 'https://grafana.test/a' } });
        expect(items[2].text).toBe('Disk');
    });

    describe('overall', () => {
        const crit = { severity: 'crit' };
        const warn = { severity: 'warn' };
        it('is unknown only when nothing was reported', () => {
            expect(Attention.overall({ reported: false, items: [], services: [] }).key).toBe('unknown');
        });
        it('is operational when something was reported and nothing is wrong, even with no services listed', () => {
            expect(Attention.overall({ reported: true, items: [], services: [] })).toEqual({ key: 'operational', label: 'Operational' });
        });
        it('is critical, warning, or offline from the items and services', () => {
            expect(Attention.overall({ reported: true, items: [warn, crit], services: [SERVICE('a', 'healthy')] }).key).toBe('critical');
            expect(Attention.overall({ reported: true, items: [warn], services: [] }).key).toBe('warning');
            expect(Attention.overall({ reported: true, items: [crit], services: [SERVICE('a', 'unhealthy'), SERVICE('b', 'unhealthy')] }).key).toBe('offline');
        });
    });
});

describe('the attention bar and the header status', () => {
    let dashboard;
    const bar = () => document.getElementById('attention-bar');
    const items = () => [...document.querySelectorAll('#attention-list li')];
    const header = () => document.getElementById('operational-status-text');
    // 40 readings 2 s apart (78 s) of the artists queue and its DLQ.
    const run = (work, dlq, { services = [], databases = [] } = {}) => {
        for (let i = 0; i < 40; i++) {
            const queues = [queueOf(WORK, { messages: 5000, consumers: 1, message_rate: 3, ack_rate: 3, ...work }), queueOf(DLQ, { messages: 0, consumers: 0, ...dlq(i) })];
            dashboard.updateDashboard({ timestamp: new Date(1e12 + i * 2000).toISOString(), pipelines: { discogs: { services, queues, queues_available: true } }, databases });
        }
    };

    beforeEach(() => {
        dashboard = makeDashboard();
        dashboard.renderTopology({ pipelines: [discogs()], datastores: DATASTORES });
    });

    it('stays hidden and says Operational for a healthy reading with no services listed', () => {
        run({}, () => ({}));
        expect(bar().hidden).toBe(true);
        expect(items()).toHaveLength(0);
        expect(header().textContent).toBe('Operational');
    });

    it('says Operational for healthy services and datastores', () => {
        run({}, () => ({}), { services: [SERVICE('graphinator', 'healthy'), SERVICE('extractor-discogs', 'extracting')], databases: [{ name: 'Neo4j', status: 'healthy' }] });
        expect(header().textContent).toBe('Operational');
        expect(bar().hidden).toBe(true);
    });

    it('lists a stalled queue from the server\'s condition, with a count, and Critical in the header', () => {
        run({ ack_rate: 0, message_rate: 3, condition: STALLED }, () => ({}));
        expect(bar().hidden).toBe(false);
        expect(document.getElementById('attention-summary').textContent).toBe('1 item needs attention · 1 critical · 0 warning');
        expect(items()[0].textContent).toContain('Discogs Artists → Graphinator: STALLED · no acks 1m');
        expect(header().textContent).toBe('Critical');
    });

    it('computes no stall itself: zero acks and no consumer without a server condition raise nothing', () => {
        run({ ack_rate: 0, message_rate: 3, consumers: 0 }, () => ({}));
        expect(bar().hidden).toBe(true);
    });

    it('lists a growing DLQ as critical and a static one as a warning', () => {
        run({}, (i) => ({ messages: 100 + i * 10 }));
        expect(items()[0].dataset).toMatchObject({ severity: 'crit' });
        expect(items()[0].textContent).toContain('DLQ +390 / 5m');
        run({}, () => ({ messages: 100 }));
        expect(items()[0].dataset).toMatchObject({ severity: 'warn' });
        expect(header().textContent).toBe('Warning');
    });

    it('lists a backlog with no consumer', () => {
        run({ consumers: 0, condition: NO_CONSUMER }, () => ({}));
        expect(items()[0].textContent).toContain('NO CONSUMER');
    });

    it('lists unhealthy services and unavailable datastores, and clears when they recover', () => {
        run({}, () => ({}), { services: [SERVICE('graphinator', 'unhealthy'), SERVICE('tableinator', 'healthy')], databases: [{ name: 'Neo4j', status: 'unhealthy' }] });
        expect(items().map(li => li.dataset.attentionId)).toEqual(['service:discogs:graphinator', 'datastore:neo4j']);
        expect(header().textContent).toBe('Critical');
        run({}, () => ({}), { services: [SERVICE('graphinator', 'healthy')], databases: [{ name: 'Neo4j', status: 'healthy' }] });
        expect(bar().hidden).toBe(true);
        expect(header().textContent).toBe('Operational');
    });

    it('lists unavailable queue metrics', () => {
        dashboard.updateDashboard({ timestamp: new Date(1e12).toISOString(), pipelines: { discogs: { services: [], queues: [], queues_available: false } }, databases: [] });
        expect(items()[0].querySelector('button').dataset.attentionKind).toBe('queues-unavailable');
    });

    it('opens a cell\'s drawer from its item, and switches to the Overview first', () => {
        run({ ack_rate: 0, message_rate: 3, condition: STALLED }, () => ({}));
        const switchTab = vi.fn();
        window.adminDashboard = { switchTab };
        items()[0].querySelector('button').click();
        expect(switchTab).toHaveBeenCalledWith('overview');
        expect(dashboard.drawerQueue).toEqual({ pipeline: 'discogs', consumer: 'graphinator', entity: 'artists' });
        delete window.adminDashboard;
    });

    it('switches to the Storage tab from a datastore item', () => {
        run({}, () => ({}), { databases: [{ name: 'Neo4j', status: 'unhealthy' }] });
        const switchTab = vi.fn();
        window.adminDashboard = { switchTab };
        items()[0].querySelector('button').click();
        expect(switchTab).toHaveBeenCalledWith('storage');
        delete window.adminDashboard;
    });

    it('collapses on request and, on a desktop, re-opens when a new item appears', () => {
        run({ consumers: 0, condition: NO_CONSUMER }, () => ({}));
        expect(document.getElementById('attention-list').hidden).toBe(false);
        dashboard.toggleAttention();
        expect(document.getElementById('attention-list').hidden).toBe(true);
        expect(document.getElementById('attention-toggle').getAttribute('aria-expanded')).toBe('false');
        expect(document.getElementById('attention-toggle').textContent).toBe('Show');
        run({ consumers: 0, condition: NO_CONSUMER }, () => ({ messages: 5 }));
        expect(document.getElementById('attention-list').hidden).toBe(false);
        expect(document.getElementById('attention-toggle').textContent).toBe('Hide');
    });

    it('splits the summary so a phone can drop the warning count, and says so politely outside the bar', () => {
        run({}, () => ({}), { services: [SERVICE('graphinator', 'unhealthy'), SERVICE('tableinator', 'unknown')] });
        const summary = document.getElementById('attention-summary');
        expect(summary.textContent).toBe('2 items need attention · 1 critical · 1 warning');
        expect(summary.querySelector('.attention-summary-warn').textContent).toBe(' · 1 warning');
        expect(summary.getAttribute('role')).toBeNull();
        const announce = document.getElementById('attention-announce');
        expect(announce.getAttribute('role')).toBe('status');
        expect(announce.textContent).toBe('2 items need attention · 1 critical · 1 warning');
        run({}, () => ({}), { services: [SERVICE('graphinator', 'unhealthy'), SERVICE('tableinator', 'unknown'), SERVICE('extractor-discogs', 'unhealthy')] });
        expect(announce.textContent).toBe('New critical: Discogs: extractor-discogs is unhealthy. 3 items need attention · 2 critical · 1 warning');
    });

    describe('on a phone', () => {
        const list = () => document.getElementById('attention-list');
        const toggle = () => document.getElementById('attention-toggle');
        const summary = () => document.getElementById('attention-summary').textContent;
        const announce = () => document.getElementById('attention-announce').textContent;
        const unhealthy = (...names) => ({ services: names.map(name => SERVICE(name, 'unhealthy')) });

        beforeEach(() => {
            sessionStorage.clear();
            dashboard = makeDashboard({ compact: true });
            dashboard.renderTopology({ pipelines: [discogs()], datastores: DATASTORES });
        });

        it('starts collapsed to its summary, and opens on request', () => {
            run({}, () => ({}), unhealthy('graphinator'));
            expect(bar().hidden).toBe(false);
            expect(list().hidden).toBe(true);
            expect(toggle().hidden).toBe(false);
            expect(toggle().getAttribute('aria-expanded')).toBe('false');
            expect(summary()).toBe('1 item needs attention · 1 critical · 0 warning');
            dashboard.toggleAttention();
            expect(list().hidden).toBe(false);
            expect(toggle().getAttribute('aria-expanded')).toBe('true');
        });

        it('does not re-open for a new item, but updates the count and announces it', () => {
            run({}, () => ({}), unhealthy('graphinator'));
            run({}, () => ({}), unhealthy('graphinator', 'tableinator'));
            expect(list().hidden).toBe(true);
            expect(summary()).toBe('2 items need attention · 2 critical · 0 warning');
            expect(announce()).toBe('New critical: Discogs: tableinator is unhealthy. 2 items need attention · 2 critical · 0 warning');
        });

        it('keeps a bar the operator collapsed collapsed when a new item appears, and remembers it for the session', () => {
            run({}, () => ({}), unhealthy('graphinator'));
            dashboard.toggleAttention();
            expect(list().hidden).toBe(false);
            dashboard.toggleAttention();
            expect(sessionStorage.getItem('console_attention_choice')).toBe('collapsed');
            run({}, () => ({}), unhealthy('graphinator', 'tableinator', 'extractor-discogs'));
            expect(list().hidden).toBe(true);
            expect(announce()).toBe('2 new items. 3 items need attention · 3 critical · 0 warning');
            // A reload in the same browser session starts from the same choice.
            expect(dashboard._loadAttentionChoice()).toBe('collapsed');
        });

        it('keeps a bar the operator opened open after a reload in the same session', () => {
            sessionStorage.setItem('console_attention_choice', 'expanded');
            dashboard.attentionChoice = dashboard._loadAttentionChoice();
            run({}, () => ({}), unhealthy('graphinator'));
            expect(list().hidden).toBe(false);
        });

        it('ignores a stored choice it does not know', () => {
            sessionStorage.setItem('console_attention_choice', 'sideways');
            expect(dashboard._loadAttentionChoice()).toBeNull();
        });
    });

    describe('"N more" under a capped list', () => {
        const more = () => document.getElementById('attention-more');
        const box = (top, bottom) => ({ top, bottom, height: bottom - top });

        it('counts the items that end below the list\'s visible bottom', () => {
            const Attention = loadAttention();
            const rows = Array.from({ length: 17 }, (_, i) => box(100 + i * 30, 128 + i * 30));
            expect(Attention.countPast(box(100, 370), rows)).toBe(8);
            expect(Attention.countPast(box(100, 700), rows)).toBe(0);
            // Not laid out (a hidden list, or jsdom): nothing to count.
            expect(Attention.countPast(box(0, 0), rows)).toBe(0);
        });

        it('says how many are cut off, lifts the cap on request, and puts it back', () => {
            run({}, () => ({}), { services: Array.from({ length: 17 }, (_, i) => SERVICE(`svc-${i}`, 'unhealthy')) });
            const list = document.getElementById('attention-list');
            // jsdom lays nothing out: give the list a 270 px window over 30 px rows.
            list.getBoundingClientRect = () => box(100, 370);
            [...list.children].forEach((li, i) => { li.getBoundingClientRect = () => box(100 + i * 30, 128 + i * 30); });
            dashboard._updateAttentionMore();
            expect(more().hidden).toBe(false);
            expect(more().textContent).toBe('8 more');
            expect(more().getAttribute('aria-label')).toBe('8 more: show all 17 items');
            dashboard.toggleAttentionAll();
            expect(list.hasAttribute('data-show-all')).toBe(true);
            expect(more().textContent).toBe('Show fewer');
            expect(more().getAttribute('aria-expanded')).toBe('true');
            dashboard.toggleAttentionAll();
            expect(list.hasAttribute('data-show-all')).toBe(false);
            // Collapsing the bar hides the cue and drops the lifted cap.
            dashboard.toggleAttentionAll();
            dashboard.toggleAttention();
            expect(more().hidden).toBe(true);
            expect(dashboard.attentionShowAll).toBe(false);
        });

        it('stays hidden when every item shows', () => {
            run({}, () => ({}), { services: [SERVICE('graphinator', 'unhealthy')] });
            expect(more().hidden).toBe(true);
        });
    });

    describe('Grafana alerts', () => {
        const respond = (status, body) => vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: status === 200, status, json: async () => body }));
        beforeEach(() => Object.assign(dashboard, { active: true, session: 1, requestSessionCheck: vi.fn() }));

        it('adds firing alerts as links to Grafana', async () => {
            respond(200, { configured: true, available: true, note: null, alerts: [{ name: 'HighLag', severity: 'crit', summary: 'lag', url: 'https://grafana.test/a' }] });
            await dashboard.fetchAlerts();
            const link = items()[0].querySelector('a');
            expect(link.getAttribute('href')).toBe('https://grafana.test/a');
            expect(link.rel).toContain('noopener');
        });

        it('is silent when Grafana is not configured', async () => {
            respond(200, { configured: false, available: false, alerts: [], note: null });
            await dashboard.fetchAlerts();
            expect(bar().hidden).toBe(true);
        });

        it('keeps the derived items and shows a note when Grafana is unavailable', async () => {
            run({ consumers: 0, condition: NO_CONSUMER }, () => ({}));
            respond(200, { configured: true, available: false, alerts: [], note: 'Grafana alerts unavailable: showing the problems derived from the live feed only' });
            await dashboard.fetchAlerts();
            expect(items()).toHaveLength(1);
            expect(document.getElementById('attention-note').hidden).toBe(false);
            expect(document.getElementById('attention-note').textContent).toContain('Grafana alerts unavailable');
        });

        it('treats a failed request like an unavailable Grafana', async () => {
            vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
            await dashboard.fetchAlerts();
            expect(bar().hidden).toBe(false);
            expect(document.getElementById('attention-note').textContent).toContain('Grafana alerts unavailable');
        });

        it('hands a refused session back to admin.js', async () => {
            respond(401, {});
            await dashboard.fetchAlerts();
            expect(dashboard.requestSessionCheck).toHaveBeenCalled();
        });
    });
});
