'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');

test('saving an existing activity binds a typed venue and preserves its details', async () => {
  const routes = [];
  const router = {};
  for (const method of ['get', 'post', 'patch', 'delete', 'use']) {
    router[method] = (...args) => routes.push({ method, args });
  }
  const queries = [];
  let released = false;
  const client = {
    async query(sql, params) {
      queries.push({ sql, params });
      return { rowCount: 1 };
    },
    release() { released = true; },
  };
  const originalLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === 'express') return { Router: () => router };
    if (request === '../db/db') return { connect: async () => client };
    if (request === '../db/slide-settings') return {};
    return originalLoad.call(this, request, parent, isMain);
  };
  try {
    delete require.cache[require.resolve('../routes/admin')];
    require('../routes/admin');
  } finally {
    Module._load = originalLoad;
  }

  const save = routes.find(route => route.method === 'post' && route.args[0] === '/schedule/day').args[1];
  const details = { name: 'Swim', venue: 'Main Pool Deck', duration_min: 60 };
  const res = {
    statusCode: 200,
    status(code) { this.statusCode = code; return this; },
    json(body) { this.body = body; return this; },
  };
  await save({ body: {
    date: '2026-12-19',
    activities: [{ id: 'existing-id', library_id: 'ACT-SWIM', start_time: '10:00', activity_details: details }],
  } }, res);

  assert.equal(res.statusCode, 200);
  assert.deepEqual(res.body, { ok: true });
  const update = queries.find(query => query.sql.includes('UPDATE activities_schedule'));
  assert.match(update.sql, /\$5::text IS NOT NULL/);
  assert.equal(update.params[4], details.venue);
  assert.equal(JSON.parse(update.params[3]).name, details.name);
  assert.equal(queries.at(-1).sql, 'COMMIT');
  assert.equal(released, true);
});
