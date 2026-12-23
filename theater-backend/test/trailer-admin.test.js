'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const express = require('express');

const calls = [];
const db = {
  query: async (sql, params) => {
    calls.push({ sql, params });
    if (sql.includes('SELECT s.library_id')) return { rows: [{ library_id: 'tt1234567' }] };
    if (sql.includes('INSERT INTO main_features')) return { rows: [] };
    if (sql.includes('DELETE FROM main_features')) return { rows: [] };
    if (sql.includes('UPDATE library SET kid_friendly')) {
      return { rows: [{ id: params[0], kidFriendlyTrailersOnly: params[1] }] };
    }
    if (sql.includes('SELECT COALESCE(parent_id,id)')) return { rows: [{ root_id: 'tt1234567' }] };
    if (sql.includes('FROM trailer_inventory t')) return { rows: [] };
    if (sql.includes('FROM trailer_inventory_sync')) return { rows: [{ lastInventoryAt: null, complete: false }] };
    throw new Error(`Unexpected query: ${sql}`);
  },
};
require.cache[require.resolve('../db/db')] = { exports: db };
const router = require('../routes/trailer-admin');

async function request(path, method = 'GET', body) {
  const app = express();
  app.use(express.json());
  app.use('/admin/trailers', router);
  const server = app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  try {
    return await fetch(`http://127.0.0.1:${server.address().port}/admin/trailers${path}`, {
      method,
      ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    });
  } finally { await new Promise(resolve => server.close(resolve)); }
}

test('main feature is one scheduled movie per date and can be cleared', async () => {
  calls.length = 0;
  const selected = await request('/main-feature/2026-12-24', 'PUT', {
    libraryId: 'tt1234567', startTime: '20:00:00',
  });
  assert.equal(selected.status, 200);
  assert.ok(calls.some(call => call.sql.includes('ON CONFLICT(date) DO UPDATE')));
  const clear = await request('/main-feature/2026-12-24', 'PUT', {
    libraryId: null, startTime: null,
  });
  assert.equal(clear.status, 200);
  assert.ok(calls.some(call => call.sql === 'DELETE FROM main_features WHERE date=$1'));
});

test('main feature rejects a non-movie or unscheduled identity', async () => {
  const invalidDate = await request('/main-feature/2026-02-31', 'PUT', {
    libraryId: 'tt1234567', startTime: '20:00:00',
  });
  assert.equal(invalidDate.status, 400);
  const invalidSelection = await request('/main-feature/2026-12-24', 'PUT', {
    libraryId: 5, startTime: '20:00:00',
  });
  assert.equal(invalidSelection.status, 400);
});

test('title restriction is saved and inventory response is no-store', async () => {
  const title = await request('/title/tt1234567', 'PUT', {
    kidFriendlyTrailersOnly: true,
  });
  assert.equal(title.status, 200);
  assert.equal((await title.json()).kidFriendlyTrailersOnly, true);
  const inventory = await request('/');
  assert.equal(inventory.status, 200);
  assert.equal(inventory.headers.get('cache-control'), 'no-store');
  assert.equal((await inventory.json()).offline, true);
});
