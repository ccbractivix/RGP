'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const dbPath = require.resolve('../db/db');
let queryHandler;
require.cache[dbPath] = {
  id: dbPath,
  filename: dbPath,
  loaded: true,
  exports: {
    connect: async () => ({ query: (...args) => queryHandler(...args), release: () => queryHandler('RELEASE') }),
    query: (...args) => queryHandler(...args),
  },
};

const { activateLightning, getLatestLightningActivation, LIGHTNING_IDS } = require('../services/amenities');

test('lightning activation and group closure commit together', async () => {
  const calls = [];
  queryHandler = async (sql, params) => {
    calls.push([sql.trim(), params]);
    return { rowCount: LIGHTNING_IDS.length };
  };
  await activateLightning(30);
  assert.equal(calls[0][0], 'BEGIN');
  assert.match(calls[1][0], /^UPDATE amenities/);
  assert.deepEqual(calls[1][1][0], LIGHTNING_IDS);
  assert.equal(calls[1][1][1], 30);
  assert.equal(calls[1][1][3].getTime() - calls[1][1][2].getTime(), 30 * 60_000);
  assert.match(calls[2][0], /^INSERT INTO lightning_activations/);
  assert.equal(calls[1][1][2], calls[2][1][0]);
  assert.equal(calls[3][0], 'COMMIT');
  assert.equal(calls[4][0], 'RELEASE');
});

test('failed activation rolls back and does not publish an event', async () => {
  const calls = [];
  queryHandler = async sql => {
    calls.push(sql.trim());
    return { rowCount: 1 };
  };
  await assert.rejects(activateLightning(null), /amenity is missing/);
  assert.deepEqual(calls.map(sql => sql.split(/\s+/)[0]), ['BEGIN', 'UPDATE', 'ROLLBACK', 'RELEASE']);
});

test('latest activation returns a string ID and activation time from database', async () => {
  const activation = { id: '123', activated_at: new Date('2026-12-17T20:00:00Z') };
  queryHandler = async sql => {
    assert.match(sql, /ORDER BY id DESC LIMIT 1/);
    return { rows: [activation] };
  };
  assert.deepEqual(await getLatestLightningActivation(), activation);
  queryHandler = async () => ({ rows: [] });
  assert.equal(await getLatestLightningActivation(), null);
});
