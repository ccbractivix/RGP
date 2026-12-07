'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');

test('player channel endpoint includes the automatic slide and reports upstream failures', async t => {
  const routes = {};
  const originalLoad = Module._load;
  const originalFetch = global.fetch;
  t.after(() => { global.fetch = originalFetch; });
  Module._load = function (request, parent, isMain) {
    if (parent?.filename.endsWith('/routes/api.js')) {
      if (request === 'express') return { Router: () => ({ get: (path, handler) => { routes[path] = handler; }, post() {} }) };
      if (request === '../services/channels') return {
        getChannel: async id => ({ id, name: id }),
        getChannelSlides: async () => [{ slide_url: 'https://example.com/slide', duration_sec: 30, label: 'Existing', display_order: 1 }],
        getCabanaCelebrationSlides: async () => [],
        getChannelRules: async () => [],
      };
      if (request === '../services/lightning') return {};
    }
    return originalLoad.call(this, request, parent, isMain);
  };
  try { require('../routes/api'); } finally { Module._load = originalLoad; }
  global.fetch = async () => ({ ok: true, json: async () => ({ title: 'Star Party', event_datetime: '2026-07-05T00:30:00Z' }) });
  const response = {
    code: 200,
    status(code) { this.code = code; return this; },
    json(body) { this.body = body; return this; },
  };
  await routes['/channels/:id']({ params: { id: 'building-2' } }, response);
  assert.equal(response.code, 200);
  assert.equal(response.body.slides.length, 2);
  assert.equal(response.body.slides[1].duration, 12);
  assert.equal(response.body.slides[1].order, 2);
  assert.match(response.body.slides[1].url, /go4launch-special-event-slide\.html/);

  global.fetch = async () => ({ ok: false, status: 503 });
  const originalError = console.error;
  console.error = () => {};
  try { await routes['/channels/:id']({ params: { id: 'building-2' } }, response); }
  finally { console.error = originalError; }
  assert.equal(response.code, 500);
  assert.equal(response.body.error, 'Failed to load channel');
});
