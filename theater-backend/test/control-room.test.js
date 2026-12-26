'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const express = require('express');

let rows = [];
let closures = {};
let failure = false;
const calls = [];
const db = { query: async () => ({ rows: [] }) };
const scheduleData = {
  getRange: async (startDate, endDate) => {
    calls.push({ startDate, endDate });
    if (failure) throw new Error('Database unavailable');
    return rows;
  },
  getClosures: async (startDate, endDate) => {
    calls.push({ startDate, endDate });
    if (failure) throw new Error('Database unavailable');
    return closures;
  },
};
require.cache[require.resolve('../db/db')] = { exports: db };
require.cache[require.resolve('../services/schedule-data')] = { exports: scheduleData };
const router = require('../routes/player-sync');

async function request(path, token = 'sync-secret') {
  const app = express();
  app.use('/api/player', router);
  const server = app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  try {
    return await fetch(`http://127.0.0.1:${server.address().port}/api/player${path}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
}

test('control room feed authenticates, avoids caching, and retains dates and stable showing fields', async () => {
  process.env.PLAYER_SYNC_TOKEN = 'sync-secret';
  const denied = await request('/control-room?date=2026-12-26', 'wrong');
  assert.equal(denied.status, 401);

  rows = [
    {
      id: 'overnight-row', date: '2026-12-25', start_time: '23:30:00',
      library_id: 'tt1234567', title: 'Overnight Movie', type: 'movie', runtime_min: 120,
    },
    {
      id: 'event-row', date: '2026-12-26', start_time: '14:00:00',
      library_id: 'EVT-ABC', title: 'Matinee Event', type: 'live_event', runtime_min: null,
    },
  ];
  closures = {
    '2026-12-25': { type: 'private_meeting', expectedReopen: '18:00' },
  };
  calls.length = 0;
  const response = await request('/control-room?date=2026-12-26');
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('cache-control'), 'no-store');
  const result = await response.json();
  assert.equal(result.timezone, 'America/New_York');
  assert.ok(result.generatedAt.endsWith('Z'));
  assert.equal(result.date, '2026-12-26');
  assert.deepEqual(result.closure, null);
  assert.deepEqual(result.entries, [{
    scheduleId: 'event-row',
    libraryId: 'EVT-ABC',
    startDate: '2026-12-26',
    startTime: '14:00:00',
    title: 'Matinee Event',
    type: 'live_event',
    runtimeMin: null,
  }]);
  assert.equal(result.previousDay.date, '2026-12-25');
  assert.deepEqual(result.previousDay.closure, {
    type: 'private_meeting',
    expectedReopen: '18:00',
  });
  assert.deepEqual(result.previousDay.entries, [{
    scheduleId: 'overnight-row',
    libraryId: 'tt1234567',
    startDate: '2026-12-25',
    startTime: '23:30:00',
    title: 'Overnight Movie',
    type: 'movie',
    runtimeMin: 120,
  }]);
  assert.deepEqual(calls.map(call => [call.startDate, call.endDate]), [
    ['2026-12-25', '2026-12-26'],
    ['2026-12-25', '2026-12-26'],
  ]);
});

test('control room feed distinguishes a loaded empty day from invalid dates and database failures', async () => {
  process.env.PLAYER_SYNC_TOKEN = 'sync-secret';
  rows = [];
  closures = {};
  failure = false;
  calls.length = 0;

  const empty = await request('/control-room?date=2026-12-26');
  assert.equal(empty.status, 200);
  const emptyBody = await empty.json();
  assert.deepEqual(emptyBody.entries, []);
  assert.equal(emptyBody.closure, null);
  assert.deepEqual(emptyBody.previousDay.entries, []);
  assert.equal(emptyBody.previousDay.closure, null);

  calls.length = 0;
  const invalid = await request('/control-room?date=2026-02-30');
  assert.equal(invalid.status, 400);
  assert.equal(calls.length, 0);

  failure = true;
  try {
    const unavailable = await request('/control-room?date=2026-12-26');
    assert.equal(unavailable.status, 500);
    assert.deepEqual(await unavailable.json(), {
      error: 'Failed to load control room schedule',
    });
  } finally {
    failure = false;
  }
});
