'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const express = require('express');

const calls = [];
let currentItem;
const db = {
  query: async (sql, params) => {
    calls.push({ sql, params });
    if (sql.includes('SELECT * FROM library WHERE id = $1')) {
      return { rows: [{ ...currentItem }] };
    }
    if (sql.includes('UPDATE library SET title=')) {
      currentItem = { ...currentItem, is_holiday: params[13], kid_friendly_trailers_only: params[14] };
      return { rows: [] };
    }
    if (sql.includes('BOOL_OR(kid_friendly_trailers_only)')) {
      return { rows: [{ kid_friendly_trailers_only: currentItem.kid_friendly_trailers_only }] };
    }
    if (sql.includes('UPDATE library SET kid_friendly_trailers_only')) {
      currentItem = { ...currentItem, kid_friendly_trailers_only: params[1] };
      return { rows: [] };
    }
    throw new Error(`Unexpected query: ${sql}`);
  },
};
require.cache[require.resolve('../db/db')] = { exports: db };
const libraryRouter = require('../routes/library');

async function requestUpdate(body) {
  const app = express();
  app.use(express.json());
  app.use('/admin/library', libraryRouter);
  const server = app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  try {
    return await fetch(`http://127.0.0.1:${server.address().port}/admin/library/tt1234567`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
}

test('library edit persists the holiday flag', async () => {
  calls.length = 0;
  currentItem = {
    id: 'tt1234567', title: 'Movie', type: 'movie', runtime_min: 90, is_holiday: false,
  };
  const response = await requestUpdate({ title: 'Movie', is_holiday: true });
  assert.equal(response.status, 200);
  assert.equal(currentItem.is_holiday, true);
  const update = calls.find(call => call.sql.includes('UPDATE library SET title='));
  assert.ok(update.sql.includes('is_holiday=$14'));
  assert.equal(update.params[13], true);
});

test('library edit rejects a non-boolean holiday flag', async () => {
  calls.length = 0;
  currentItem = {
    id: 'tt1234567', title: 'Movie', type: 'movie', runtime_min: 90, is_holiday: false,
  };
  const response = await requestUpdate({ title: 'Movie', is_holiday: 'true' });
  assert.equal(response.status, 400);
  assert.equal(calls.some(call => call.sql.includes('UPDATE library SET title=')), false);
});

test('library edit persists and validates the kid-friendly trailer restriction', async () => {
  calls.length = 0;
  currentItem = {
    id: 'tt1234567', title: 'Movie', type: 'movie', runtime_min: 90,
    is_holiday: false, kid_friendly_trailers_only: false,
  };
  const response = await requestUpdate({ title: 'Movie', kid_friendly_trailers_only: true });
  assert.equal(response.status, 200);
  assert.equal(currentItem.kid_friendly_trailers_only, true);
  const update = calls.find(call => call.sql.includes('UPDATE library SET title='));
  assert.ok(update.sql.includes('kid_friendly_trailers_only=$15'));
  assert.equal(update.params[14], true);
  const familyUpdate = calls.find(call => call.sql.startsWith('UPDATE library SET kid_friendly_trailers_only'));
  assert.ok(familyUpdate);
  assert.equal(familyUpdate.params[1], true);

  const invalid = await requestUpdate({ kid_friendly_trailers_only: 'true' });
  assert.equal(invalid.status, 400);
});
