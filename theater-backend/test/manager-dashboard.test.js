'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const express = require('express');

const queries = [];
let scheduleRows = [];
let closureRows = [];
let failQueries = false;
const db = {
  query: async (sql, params) => {
    queries.push({ sql, params });
    if (failQueries) throw new Error('Database unavailable');
    return { rows: sql.includes('theater_closures') ? closureRows : scheduleRows };
  },
};
require.cache[require.resolve('../db/db')] = { exports: db };
const {
  addCalendarDays, getDashboardDay, isValidDate, localDate,
  localTimeToInstant, validateDateRange,
} = require('../services/manager-dashboard');
const getScheduledMovieStatus = require('../admin-ui/manager-status');
const admin = require('../routes/admin');

function row(date, start_time, overrides = {}) {
  return {
    id: `${date}-${start_time}`,
    date,
    start_time,
    title: 'Scheduled title',
    type: 'movie',
    runtime_min: 90,
    ...overrides,
  };
}

function appFor(authenticated = true) {
  const app = express();
  app.use((req, _res, next) => {
    req.session = authenticated ? { authed: true } : {};
    next();
  });
  app.use('/admin', admin);
  return app;
}

async function withServer(app, run) {
  const server = app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  try {
    await run(`http://127.0.0.1:${server.address().port}`);
  } finally {
    await new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  }
}

test('calendar validation uses theater-local today and an inclusive seven-day window', () => {
  const now = new Date('2026-03-08T06:59:00Z');
  assert.equal(localDate(now), '2026-03-08');
  assert.deepEqual(validateDateRange('2026-03-01', now), {
    today: '2026-03-08', minDate: '2026-03-01', maxDate: '2026-03-15',
  });
  assert.deepEqual(validateDateRange('2026-03-15', now), {
    today: '2026-03-08', minDate: '2026-03-01', maxDate: '2026-03-15',
  });
  assert.match(validateDateRange('2026-02-28', now).error, /outside/);
  assert.match(validateDateRange('2026-03-16', now).error, /outside/);
  for (const invalid of ['2026-02-29', '2026-13-01', '2026-3-01', '0000-01-01']) {
    assert.equal(isValidDate(invalid), false, invalid);
  }
  assert.equal(addCalendarDays('2026-12-31', 1), '2027-01-01');
});

test('DST conversion chooses the earlier repeated instant and rejects nonexistent local times', () => {
  assert.equal(localTimeToInstant('2026-11-01', '01:30:00'), '2026-11-01T05:30:00.000Z');
  assert.throws(() => localTimeToInstant('2026-03-08', '02:30:00'), /does not exist/);
});

test('scheduled-now status includes its start, excludes its end, keeps overlaps, and carries over overnight', () => {
  const date = '2026-03-08';
  const entry = (id, startAt, endAt, startDate = date) => ({
    id, startAt, endAt, startDate, type: 'movie', closureStatus: false,
    title: id, runtimeMin: endAt ? 90 : null,
  });
  const prior = entry('overnight', '2026-03-08T04:30:00.000Z', '2026-03-08T06:30:00.000Z', '2026-03-07');
  const movieA = entry('movie-a', '2026-03-08T06:30:00.000Z', '2026-03-08T08:00:00.000Z');
  const movieB = entry('movie-b', '2026-03-08T07:00:00.000Z', '2026-03-08T08:30:00.000Z');
  const upcoming = entry('unknown-runtime', '2026-03-08T09:00:00.000Z', null);
  const snapshot = { date, closure: null, previousDayEntries: [prior], entries: [movieA, movieB, upcoming] };

  assert.deepEqual(getScheduledMovieStatus(snapshot, Date.parse('2026-03-08T04:29:59Z'), date), {
    label: 'Next scheduled', entries: [movieA],
  });
  assert.deepEqual(getScheduledMovieStatus(snapshot, Date.parse('2026-03-08T04:30:00Z'), date), {
    label: 'Scheduled now', entries: [prior],
  });
  assert.deepEqual(getScheduledMovieStatus(snapshot, Date.parse('2026-03-08T08:00:00Z'), date), {
    label: 'Scheduled now', entries: [movieB],
  });
  assert.deepEqual(getScheduledMovieStatus(snapshot, Date.parse('2026-03-08T08:30:00Z'), date), {
    label: 'Next scheduled', entries: [upcoming],
  });
  assert.deepEqual(getScheduledMovieStatus(snapshot, Date.parse('2026-03-08T09:00:00Z'), date), {
    label: 'No current or upcoming movie scheduled today', entries: [],
  });
});

test('overlapping current movies are all returned; closed and non-today dates make no status claim', () => {
  const now = Date.parse('2026-03-08T12:00:00Z');
  const movies = ['a', 'b'].map(id => ({
    id, type: 'movie', closureStatus: false,
    startAt: '2026-03-08T11:00:00.000Z', endAt: '2026-03-08T13:00:00.000Z',
  }));
  const snapshot = { date: '2026-03-08', closure: null, previousDayEntries: [], entries: movies };
  assert.deepEqual(getScheduledMovieStatus(snapshot, now, snapshot.date), {
    label: 'Scheduled now', entries: movies,
  });
  assert.deepEqual(getScheduledMovieStatus({ ...snapshot, closure: { type: 'maintenance' } }, now, snapshot.date), {
    label: null, entries: [],
  });
  assert.deepEqual(getScheduledMovieStatus(snapshot, now, '2026-03-09'), { label: null, entries: [] });
});

test('manager data includes all content types, previous-day entries, closures, and explicit unknown ends', async () => {
  const date = '2026-03-08';
  const previous = '2026-03-07';
  scheduleRows = [
    row(previous, '23:30:00', { title: 'Carryover feature', runtime_min: 180 }),
    row(date, '01:30:00', { title: 'DST feature', runtime_min: 120 }),
    row(date, '10:00:00', { title: 'Unknown runtime', runtime_min: 0 }),
    row(date, '11:00:00', { title: 'Live event', type: 'live_event', runtime_min: -10 }),
    row(date, '12:00:00', { title: 'Video item', type: 'video', runtime_min: 45 }),
  ];
  closureRows = [{ date, type: 'maintenance', expected_reopen: '2026-03-09T09:00' }];
  const result = await getDashboardDay(date, new Date('2026-03-08T12:00:00Z'));
  assert.equal(result.date, date);
  assert.equal(result.timezone, 'America/New_York');
  assert.ok(result.generatedAt);
  assert.equal(result.closure.type, 'maintenance');
  assert.equal(result.closure.expectedReopen, '2026-03-09T09:00');
  assert.equal(result.previousDayEntries.length, 1);
  assert.equal(result.previousDayEntries[0].id, `${previous}-23:30:00`);
  assert.equal(result.previousDayEntries[0].closureStatus, false);
  assert.equal(result.previousDayEntries[0].estimatedEndDate, date);
  assert.equal(result.previousDayEntries[0].estimatedEndTime, '03:30:00');
  assert.equal(result.entries.length, 4);
  const dst = result.entries.find(entry => entry.title === 'DST feature');
  assert.equal(dst.startAt, '2026-03-08T06:30:00.000Z');
  assert.equal(dst.endAt, '2026-03-08T08:30:00.000Z');
  assert.equal(dst.estimatedEndDate, date);
  assert.equal(dst.estimatedEndTime, '04:30:00');
  assert.equal(dst.closureStatus, true);
  assert.equal(result.entries.find(entry => entry.title === 'Unknown runtime').endAt, null);
  assert.equal(result.entries.find(entry => entry.title === 'Unknown runtime').estimatedEndDate, null);
  assert.deepEqual(result.entries.map(entry => entry.type), ['movie', 'movie', 'live_event', 'video']);
  assert.deepEqual(queries.at(-2).params, [previous, date]);
  assert.deepEqual(queries.at(-1).params, [previous, date]);
});

test('empty dates are returned as structured days and nonexistent scheduled times are explicit errors', async () => {
  scheduleRows = [];
  closureRows = [];
  const empty = await getDashboardDay('2026-03-08', new Date('2026-03-08T12:00:00Z'));
  assert.deepEqual(empty.entries, []);
  assert.deepEqual(empty.previousDayEntries, []);
  assert.equal(empty.closure, null);
  scheduleRows = [row('2026-03-08', '02:30:00')];
  await assert.rejects(getDashboardDay('2026-03-08', new Date('2026-03-08T12:00:00Z')), /does not exist/);
});

test('authenticated endpoint is no-store, validates bounds, and returns 401 on expired sessions', async () => {
  const today = localDate(new Date());
  const beyond = addCalendarDays(today, 8);
  await withServer(appFor(false), async base => {
    const response = await fetch(`${base}/admin/manager-dashboard`);
    assert.equal(response.status, 401);
    assert.equal(response.headers.get('cache-control'), 'no-store');
  });
  await withServer(appFor(true), async base => {
    queries.length = 0;
    for (const date of ['2026-02-29', beyond]) {
      const response = await fetch(`${base}/admin/manager-dashboard?date=${date}`);
      assert.equal(response.status, 400);
      assert.equal(response.headers.get('cache-control'), 'no-store');
    }
    assert.equal(queries.length, 0);
    scheduleRows = [];
    closureRows = [];
    const response = await fetch(`${base}/admin/manager-dashboard`);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('cache-control'), 'no-store');
    const result = await response.json();
    assert.equal(result.date, today);
    assert.deepEqual(result.entries, []);
  });
});

test('database and invalid persisted wall-clock failures return explicit errors without caching', async () => {
  const today = localDate(new Date());
  await withServer(appFor(true), async base => {
    failQueries = true;
    const failed = await fetch(`${base}/admin/manager-dashboard?date=${today}`);
    assert.equal(failed.status, 500);
    assert.equal(failed.headers.get('cache-control'), 'no-store');
    assert.match((await failed.json()).error, /Failed to load/);
    failQueries = false;
    scheduleRows = [row(today, '02:30:00')];
    if (today !== '2026-03-08') {
      scheduleRows = [row('2026-03-08', '02:30:00')];
      await assert.rejects(
        getDashboardDay('2026-03-08', new Date('2026-03-08T12:00:00Z')),
        /does not exist/
      );
    }
  });
});

test('a late response body cannot replace the selected day after navigation', async () => {
  const html = fs.readFileSync(require.resolve('../admin-ui/manager.html'), 'utf8');
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
  const elements = new Map();
  function element() {
    return {
      textContent: '', hidden: false, children: [], listeners: {},
      append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; },
      addEventListener(event, callback) { this.listeners[event] = callback; },
    };
  }
  const document = {
    hidden: false,
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
    createElement: element,
    createTextNode: text => ({ textContent: text }),
    addEventListener() {},
  };
  let resolveOldBody;
  const oldBody = new Promise(resolve => { resolveOldBody = resolve; });
  const requests = [];
  const timers = [];
  const context = {
    document, Intl, Date,
    setInterval: callback => timers.push(callback),
    getScheduledMovieStatus: () => ({ label: 'No current or upcoming movie scheduled today', entries: [] }),
    fetch: async url => {
      const date = new URL(url, 'https://example.test').searchParams.get('date');
      requests.push(date);
      return {
        ok: true, status: 200,
        json: () => requests.length === 1 ? oldBody : Promise.resolve(day(date, 'New day')),
      };
    },
  };
  function day(date, title) {
    return {
      date, generatedAt: new Date().toISOString(), closure: null, previousDayEntries: [],
      entries: [{
        title, type: 'movie', startDate: date, startAt: new Date().toISOString(),
        runtimeMin: null, closureStatus: false,
      }],
    };
  }
  const flush = () => new Promise(resolve => setImmediate(resolve));
  vm.runInNewContext(script, context);
  await flush();
  elements.get('next').listeners.click();
  await flush();
  resolveOldBody(day(requests[0], 'Old day'));
  await flush();
  timers[0]();
  const entryTitle = elements.get('entries').children[0].children[0].textContent;
  assert.equal(entryTitle, 'New day');
});
