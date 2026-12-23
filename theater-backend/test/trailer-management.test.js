'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const express = require('express');

const calls = [];
let connectFailure = false;
const db = {
  query: async (sql) => {
    calls.push({ sql });
    if (sql.includes('FROM trailer_inventory')) return { rows: [] };
    if (sql.includes('FROM library item')) return { rows: [] };
    if (sql.includes('FROM main_features')) return { rows: [] };
    throw new Error(`Unexpected query: ${sql}`);
  },
  connect: async () => {
    if (connectFailure) throw new Error('Database offline');
    return ({
    query: async (sql, params) => { calls.push({ sql, params }); return { rows: [] }; },
    release() {},
    });
  },
};
require.cache[require.resolve('../db/db')] = { exports: db };
const router = require('../routes/player-sync');

async function request(path, { method = 'GET', token = 'sync-secret', body } = {}) {
  const app = express();
  app.use(express.json());
  app.use('/api/player', router);
  const server = app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  try {
    return await fetch(`http://127.0.0.1:${server.address().port}/api/player${path}`, {
      method,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(body ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
  } finally { await new Promise(resolve => server.close(resolve)); }
}

test('player sync endpoints require bearer auth and settings are never cached', async () => {
  process.env.PLAYER_SYNC_TOKEN = 'sync-secret';
  const denied = await request('/trailer-settings', { token: 'wrong' });
  assert.equal(denied.status, 401);
  const ok = await request('/trailer-settings');
  assert.equal(ok.status, 200);
  assert.equal(ok.headers.get('cache-control'), 'no-store');
  const body = await ok.json();
  assert.ok(Number.isFinite(Date.parse(body.generatedAt)));
  assert.deepEqual(body.clips, []);
  assert.deepEqual(body.titles, []);
  assert.deepEqual(body.mainFeatures, []);
});

test('only complete scans mark unseen clips missing, and inventory upserts preserve staff flags', async () => {
  process.env.PLAYER_SYNC_TOKEN = 'sync-secret';
  const clip = {
    clipId: 'a'.repeat(64), libraryId: 'tt1234567', filename: '[tt1234567] Trailer.mp4',
    durationSec: 92.5, state: 'available',
  };
  calls.length = 0;
  const partial = await request('/trailer-inventory', {
    method: 'POST', body: { scanId: 'partial-1', complete: false, clips: [clip] },
  });
  assert.equal(partial.status, 200);
  assert.equal(calls.some(call => call.sql.includes("SET state='missing'")), false);
  const upsert = calls.find(call => call.sql.includes('ON CONFLICT (clip_id)'));
  assert.ok(upsert);
  assert.doesNotMatch(upsert.sql, /child_approved\s*=/);
  calls.length = 0;
  const complete = await request('/trailer-inventory', {
    method: 'POST', body: { scanId: 'complete-2', complete: true, clips: [clip] },
  });
  assert.equal(complete.status, 200);
  assert.ok(calls.some(call => call.sql.includes("SET state='missing'")));
});

test('invalid trailer inventory is rejected before database writes', async () => {
  process.env.PLAYER_SYNC_TOKEN = 'sync-secret';
  calls.length = 0;
  const response = await request('/trailer-inventory', {
    method: 'POST', body: { scanId: 'bad', complete: true, clips: [{ clipId: 'bad' }] },
  });
  assert.equal(response.status, 400);
  assert.equal(calls.length, 0);
});

test('inventory responds 500 when a database connection cannot be obtained', async () => {
  process.env.PLAYER_SYNC_TOKEN = 'sync-secret';
  connectFailure = true;
  try {
    const response = await request('/trailer-inventory', {
      method: 'POST', body: { scanId: 'offline', complete: true, clips: [] },
    });
    assert.equal(response.status, 500);
    assert.equal((await response.json()).error, 'Inventory sync failed');
  } finally { connectFailure = false; }
});
