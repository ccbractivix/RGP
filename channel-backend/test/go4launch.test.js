'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { addSpecialEventSlide } = require('../services/go4launch');

test('published events are added only to building lineups and follow publication state', async t => {
  const originalFetch = global.fetch;
  const originalBase = process.env.GO4LAUNCH_API_URL;
  t.after(() => {
    global.fetch = originalFetch;
    if (originalBase === undefined) delete process.env.GO4LAUNCH_API_URL;
    else process.env.GO4LAUNCH_API_URL = originalBase;
  });
  process.env.GO4LAUNCH_API_URL = 'https://go4launch.example/';
  const event = { title: 'Star Party', event_datetime: '2026-07-05T00:30:00Z' };
  let published = event;
  let calls = 0;
  global.fetch = async url => {
    calls++;
    assert.equal(url, 'https://go4launch.example/api/special-event');
    return { ok: true, json: async () => published };
  };
  const configured = [{ slide_url: 'https://example.com/slide', duration_sec: 30, display_order: 5 }];

  for (const id of ['building-1', 'building-2', 'building-3']) {
    const slides = await addSpecialEventSlide(id, configured);
    assert.equal(slides.length, 2);
    assert.deepEqual(slides[0], configured[0]);
    assert.equal(slides[1].duration_sec, 12);
    assert.equal(slides[1].display_order, 6);
    assert.equal(slides[1].label, 'Special Event — Star Party');
    assert.equal(new URL(slides[1].slide_url).searchParams.get('api'), 'https://go4launch.example');
    assert.equal((await addSpecialEventSlide(id, slides)).length, 2);
    published = null;
    assert.deepEqual(await addSpecialEventSlide(id, slides), configured);
    published = event;
  }
  const before = calls;
  assert.equal(await addSpecialEventSlide('restaurant', configured), configured);
  assert.equal(calls, before);
  assert.deepEqual(configured, [{ slide_url: 'https://example.com/slide', duration_sec: 30, display_order: 5 }]);
});

test('upstream failures and malformed event responses do not replace the player lineup', async t => {
  const originalFetch = global.fetch;
  t.after(() => { global.fetch = originalFetch; });
  const originalError = console.error;
  console.error = () => {};
  t.after(() => { console.error = originalError; });
  for (const response of [
    { ok: false, status: 503 },
    { ok: true, json: async () => [] },
    { ok: true, json: async () => ({ title: 'Event', event_datetime: 'invalid' }) },
  ]) {
    global.fetch = async () => response;
    await assert.rejects(addSpecialEventSlide('building-1', []));
  }
  global.fetch = async () => { throw new Error('offline'); };
  await assert.rejects(addSpecialEventSlide('building-2', []), /offline/);
});
