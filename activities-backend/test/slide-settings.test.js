'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const Module = require('node:module');

function loadWithMocks(file, mocks) {
  const originalLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (Object.hasOwn(mocks, request)) return mocks[request];
    return originalLoad.call(this, request, parent, isMain);
  };
  try {
    delete require.cache[require.resolve(file)];
    return require(file);
  } finally {
    Module._load = originalLoad;
  }
}

function response() {
  return {
    statusCode: 200,
    headers: {},
    set(name, value) { this.headers[name] = value; return this; },
    status(code) { this.statusCode = code; return this; },
    json(value) { this.body = value; return this; },
  };
}

test('settings endpoints enforce authorization, validate input, and report errors', async () => {
  const routes = [];
  const router = {};
  for (const method of ['get', 'post', 'patch', 'delete', 'use']) {
    router[method] = (...args) => routes.push({ method, args });
  }
  let visible = true;
  let fail = false;
  const settings = {
    async getPoolPartyVisible() { if (fail) throw new Error('database'); return visible; },
    async setPoolPartyVisible(value) { if (fail) throw new Error('database'); visible = value; },
  };
  const mocks = {
    express: { Router: () => router },
    '../db/db': {},
    '../db/slide-settings': settings,
  };
  loadWithMocks('../routes/admin', mocks);
  const authIndex = routes.findIndex(route => route.method === 'use');
  const patchIndex = routes.findIndex(route => route.method === 'patch' && route.args[0] === '/slide-settings');
  assert.ok(authIndex >= 0 && patchIndex > authIndex);
  const auth = routes[authIndex].args[0];
  const patch = routes[patchIndex].args[1];
  let res = response();
  auth({ headers: {}, session: {} }, res, () => assert.fail('unauthenticated request accepted'));
  assert.equal(res.statusCode, 401);
  let authenticated = false;
  auth({ headers: {}, session: { authed: true } }, response(), () => { authenticated = true; });
  assert.equal(authenticated, true);

  res = response();
  await patch({ body: { poolPartyVisible: 'false' } }, res);
  assert.equal(res.statusCode, 400);
  assert.equal(visible, true);
  res = response();
  await patch({ body: { poolPartyVisible: false } }, res);
  assert.equal(res.statusCode, 200);
  assert.equal(visible, false);

  routes.length = 0;
  loadWithMocks('../routes/api', mocks);
  const get = routes.find(route => route.method === 'get' && route.args[0] === '/slide-settings').args[1];
  res = response();
  await get({}, res);
  assert.deepEqual(res.body, { poolPartyVisible: false });
  assert.equal(res.headers['Cache-Control'], 'no-store');
  fail = true;
  const originalError = console.error;
  console.error = () => {};
  try {
    res = response();
    await get({}, res);
    assert.equal(res.statusCode, 500);
    res = response();
    await patch({ body: { poolPartyVisible: true } }, res);
    assert.equal(res.statusCode, 500);
  } finally {
    console.error = originalError;
  }
});

test('slide updates Pool Party independently and retains its state on errors', async () => {
  const script = fs.readFileSync(path.join(__dirname, '../../activities-web/newslide.js'), 'utf8');
  const callbacks = [];
  const timers = [];
  const classes = new Set();
  let visible = false;
  let failSettings = false;
  const frame = {
    classList: {
      toggle(name, enabled) { if (enabled) classes.add(name); else classes.delete(name); },
    },
  };
  const elements = {
    'pool-party-frame': frame,
    'today-label': {},
    'today-list': {},
    status: {},
  };
  const context = {
    window: { location: { href: 'https://example.com/activities-web/newslide.html' } },
    document: {
      querySelector() { return { getAttribute() { return 'https://backend.example/api/schedule'; } }; },
      getElementById(id) { return elements[id]; },
      addEventListener(_event, callback) { callbacks.push(callback); },
    },
    URL,
    console: { error() {} },
    setTimeout(callback, delay) { timers.push({ callback, delay }); },
    fetch(url) {
      if (url.endsWith('/api/slide-settings')) {
        if (failSettings) return Promise.reject(new Error('offline'));
        return Promise.resolve({ ok: true, json: async () => ({ poolPartyVisible: visible }) });
      }
      return Promise.reject(new Error('schedule offline'));
    },
  };
  vm.runInNewContext(script, context);
  callbacks.forEach(callback => callback());
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(classes.has('is-hidden'));
  assert.ok(timers.some(timer => timer.delay === 60000));
  assert.ok(timers.some(timer => timer.delay === 300000));

  visible = true;
  timers.find(timer => timer.delay === 300000).callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(!classes.has('is-hidden'));

  failSettings = true;
  timers.filter(timer => timer.delay === 300000).at(-1).callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(!classes.has('is-hidden'));
  assert.equal(timers.at(-1).delay, 60000);
});

test('dashboard saves the toggle and reloads its state after an uncertain failure', async () => {
  const html = fs.readFileSync(path.join(__dirname, '../admin-ui/dashboard.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = {};
  function element(id) {
    if (!elements[id]) {
      elements[id] = {
        disabled: id === 'pool-party-visible',
        classList: { add() {}, remove() {} },
        addEventListener(event, callback) { this[event] = callback; },
      };
    }
    return elements[id];
  }
  let visible = true;
  let failSave = false;
  const fetch = async (url, options) => {
    if (url === '/admin/csrf-token') return { ok: true, json: async () => ({ csrfToken: 'token' }) };
    if (url === '/api/slide-settings') return { ok: true, json: async () => ({ poolPartyVisible: visible }) };
    if (url === '/admin/slide-settings') {
      visible = JSON.parse(options.body).poolPartyVisible;
      if (failSave) throw new Error('connection lost after save');
      return { ok: true };
    }
    return { ok: true, json: async () => [] };
  };
  vm.runInNewContext(script, {
    document: {
      querySelector() { return { getAttribute() { return 'https://backend.example'; } }; },
      getElementById: element,
    },
    window: { location: { origin: 'https://backend.example' } },
    fetch,
    console: { error() {} },
    setTimeout() {},
    clearTimeout() {},
  });
  await new Promise(resolve => setImmediate(resolve));
  const toggle = element('pool-party-visible');
  assert.equal(toggle.checked, true);
  assert.equal(toggle.disabled, false);
  toggle.checked = false;
  await toggle.change();
  assert.equal(visible, false);
  assert.equal(toggle.disabled, false);

  failSave = true;
  toggle.checked = true;
  await toggle.change();
  assert.equal(visible, true);
  assert.equal(toggle.checked, true);
  assert.equal(toggle.disabled, false);
});
