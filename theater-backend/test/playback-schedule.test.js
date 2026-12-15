'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const express = require('express');

const calls = [];
const db = {
  query: async (sql, params) => {
    calls.push({ sql, params });
    if (sql.includes('FROM schedule')) {
      return { rows: [{
        id: 1, date: params[0], start_time: '23:30:00', library_id: 'tt1234567',
        title: 'Overnight Movie', type: 'movie', runtime_min: 120,
      }] };
    }
    if (sql.includes('FROM theater_closures')) return { rows: [] };
    throw new Error('Unexpected query');
  },
};
require.cache[require.resolve('../db/db')] = { exports: db };
const api = require('../routes/api');

test('playback schedule includes previous day for movies crossing midnight', async () => {
  const app = express();
  app.use('/api', api);
  const server = app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  try {
    const response = await fetch(`http://127.0.0.1:${server.address().port}/api/schedule/playback`);
    assert.equal(response.status, 200);
    const result = await response.json();
    const today = new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' });
    const expected = new Date(`${today}T12:00:00Z`);
    expected.setUTCDate(expected.getUTCDate() - 1);
    const previous = expected.toISOString().slice(0, 10);
    assert.equal(result.shows[0].date, previous);
    assert.equal(result.shows[0].endTime, '01:30:00');
    assert.equal(result.windowDays, 3);
    assert.ok(calls.every(call => call.params[0] === previous));
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
});
