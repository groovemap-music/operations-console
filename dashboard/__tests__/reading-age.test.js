import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { DATASTORES, discogs, loadAttention, makeDashboard } from './overview-helpers.js';

/**
 * Regression (gm-operations-console-n81h): the page drew the last reading with no age check, so a
 * board whose feed had stopped kept a failing service green, with only a 10px "Last updated" footer
 * as a cue. The reading's age now sits beside the header status, and after READING_STALE_SECONDS
 * without a new one the Overview is marked stale.
 */
const AGE_MARKUP = `
<span id="reading-age" data-stale="false"></span>
<div id="tab-overview" data-stale="false"><p id="stale-banner" hidden></p></div>
<span id="neo4j-status-badge"></span><span id="neo4j-nodes"></span><span id="neo4j-relationships"></span>
<span id="postgresql-status-badge"></span><span id="postgresql-connections"></span><span id="postgresql-size"></span>`;

const T0 = Date.parse('2026-12-14T06:02:04Z');
const HEALTHY = [{ name: 'PostgreSQL', status: 'healthy', connection_count: 7, size: '2.00 GB', error: null }];
const reading = (databases = HEALTHY) => ({ pipelines: {}, databases, platform: [], jobs: [], timestamp: new Date(T0).toISOString() });

describe('the age of the reading on the board', () => {
    let dashboard;
    const header = () => document.getElementById('operational-status-text');
    const age = () => document.getElementById('reading-age');
    const board = () => document.getElementById('tab-overview');
    const banner = () => document.getElementById('stale-banner');

    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(T0);
        dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', AGE_MARKUP);
        dashboard.renderTopology({ pipelines: [discogs()], datastores: DATASTORES });
    });

    afterEach(() => {
        dashboard.stopAgeTicker();
        vi.useRealTimers();
    });

    it('shows how old the reading is beside the header status', () => {
        dashboard.updateDashboard(reading());
        vi.setSystemTime(T0 + 4000);
        dashboard.tickReadingAge();
        expect(age().textContent).toBe('updated 4s ago');
        expect(header().dataset.status).toBe('operational');
        expect(board().dataset.stale).toBe('false');
        expect(banner().hidden).toBe(true);
    });

    it('marks the board stale after ten seconds without a new reading, and live again when one arrives', () => {
        dashboard.updateDashboard(reading());
        vi.setSystemTime(T0 + 9000);
        dashboard.tickReadingAge();
        expect(header().dataset.status).toBe('operational');

        vi.setSystemTime(T0 + 50000);
        dashboard.tickReadingAge();
        expect(header().dataset.status).toBe('stale');
        expect(header().textContent).toBe('Stale');
        expect(age().textContent).toBe('no new reading for 50s');
        expect(age().dataset.stale).toBe('true');
        expect(board().dataset.stale).toBe('true');
        expect(banner().hidden).toBe(false);
        expect(banner().textContent).toMatch(/^No new reading for 50s\. The figures below are the reading from .+, not live\.$/);

        dashboard.updateDashboard(reading());
        expect(header().dataset.status).toBe('operational');
        expect(age().textContent).toBe('updated 1s ago');
        expect(board().dataset.stale).toBe('false');
        expect(banner().hidden).toBe(true);
    });

    it('says when no reading has arrived at all', () => {
        dashboard.startAgeTicker();
        dashboard.updateAttention();
        expect(header().dataset.status).toBe('connecting');
        vi.advanceTimersByTime(12000);
        expect(header().dataset.status).toBe('stale');
        expect(header().textContent).toBe('No reading');
        expect(age().textContent).toBe('no reading for 12s');
        expect(banner().textContent).toBe('No reading has arrived for 12s.');
    });

    it('ticks on its own once started, and stops with the session', () => {
        dashboard.updateDashboard(reading());
        dashboard.startAgeTicker();
        dashboard.readingAt = T0;
        vi.advanceTimersByTime(11000);
        expect(board().dataset.stale).toBe('true');
        dashboard.stopAgeTicker();
        vi.advanceTimersByTime(60000);
        expect(age().textContent).toBe('no new reading for 11s');
    });
});

describe('a datastore that stopped answering', () => {
    const silent = {
        name: 'PostgreSQL', status: 'unhealthy', connection_count: 7, size: '2.00 GB', error: 'no answer for 14 s',
        answered_at: '2026-12-14T06:01:50Z', no_answer_seconds: 14.2,
    };

    it('raises an attention item that says for how long', () => {
        const Attention = loadAttention();
        const [item] = Attention.derive({ pipelines: [], databases: [silent], platform: [], alerts: [] });
        expect(item).toMatchObject({ severity: 'crit', kind: 'datastore-unavailable', text: 'PostgreSQL: no answer for 14s' });
    });

    it('keeps its last figures on the card, under a badge that says it is not answering', () => {
        const dashboard = makeDashboard();
        document.body.insertAdjacentHTML('beforeend', AGE_MARKUP);
        dashboard.updateDatabases = Object.getPrototypeOf(dashboard).updateDatabases;
        dashboard.updateDatabases([silent, { ...silent, name: 'Neo4j', size: '3 nodes, 2 relationships' }]);
        const badge = document.getElementById('postgresql-status-badge');
        expect(badge.textContent).toBe('No answer 14s');
        expect(badge.className).toContain('st-err');
        expect(badge.title).toMatch(/^Figures from /);
        expect(document.getElementById('postgresql-size').textContent).toBe('2.00 GB');
        expect(document.getElementById('neo4j-status-badge').textContent).toBe('No answer 14s');
        expect(document.getElementById('neo4j-nodes').textContent).toBe('3');
    });
});
