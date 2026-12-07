'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('special event slide renders live content safely and updates when hidden', async () => {
  const elements = {};
  for (const id of ['content', 'text', 'image', 'title', 'subtitle', 'location', 'date', 'description']) {
    elements[id] = {
      style: {}, textContent: '', hidden: false, clientHeight: 600, clientWidth: 1000,
      scrollHeight: 300, scrollWidth: 700, addEventListener() {}, removeAttribute(name) { delete this[name]; },
    };
  }
  elements.title.textContent = 'Loading special event…';
  let event = {
    title: '<Star Party>', subtitle: 'Look up', location: 'Resort lawn',
    description: 'Bring a blanket.\nMeet at the <lawn>.',
    event_datetime: '2026-07-05T00:30:00Z', has_image: true,
  };
  let requested;
  let interval;
  const context = vm.createContext({
    document: {
      querySelector: () => ({ getAttribute: () => 'https://default.example' }),
      getElementById: id => elements[id],
    },
    window: { location: { search: '?api=https%3A%2F%2Fbackend.example' }, innerWidth: 1920, addEventListener() {} },
    URLSearchParams, Date, console,
    fetch: async url => { requested = url; return { ok: true, json: async () => event }; },
    setInterval: (fn, ms) => { interval = { fn, ms }; },
  });
  vm.runInContext(fs.readFileSync(require.resolve('../go4launch-special-event-slide.js'), 'utf8'), context);
  await vm.runInContext('refreshEvent()', context);
  assert.equal(requested, 'https://backend.example/api/special-event');
  assert.equal(elements.title.textContent, '<Star Party>');
  assert.equal(elements.subtitle.textContent, 'Look up');
  assert.equal(elements.location.textContent, 'Resort lawn');
  assert.equal(elements.description.textContent, 'Bring a blanket.\nMeet at the <lawn>.');
  assert.match(elements.date.textContent, /Saturday, July 4, 2026 - 08:30 PM EDT/);
  assert.match(elements.image.src, /^https:\/\/backend\.example\/api\/special-event\/image\?t=/);
  assert.equal(elements.image.hidden, false);
  assert.equal(interval.ms, 60_000);

  event = null;
  await interval.fn();
  assert.equal(elements.title.textContent, 'No special event is currently published');
  assert.equal(elements.description.textContent, '');
  assert.equal(elements.image.hidden, true);
  assert.equal(elements.image.src, undefined);
});
