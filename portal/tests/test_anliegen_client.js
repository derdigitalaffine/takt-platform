'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../app/static/anliegen.js'), 'utf8');

function input(value = '', options = []) {
  const events = {};
  return {
    value, options, dataset: {}, textContent: '', hidden: false, open: false,
    get selectedOptions() { return this.options.filter((opt) => opt.value === this.value); },
    addEventListener(name, fn) { events[name] = fn; },
    fire(name) { return events[name]?.(); },
    setAttribute() {}, removeAttribute() {}, focus() {}, scrollIntoView() {},
    querySelector() { return { value: 'test-csrf-token' }; },
  };
}

function fixture(nextDraft) {
  const opt = (value, category) => ({ value, dataset: { category } });
  const a = opt('101', '1');
  const b = opt('202', '2');
  const category = input('1', [opt('1'), opt('2'), opt('3')]);
  const process = input('101', [opt('0'), a, b]);
  const processStatus = input();
  const status = input();
  const title = input();
  const ai = input();
  ai.dataset.action = '/anliegen/ki-entwurf';
  ai.dataset.providerScope = 'visible-recipient-token';
  const fetch = async (url, opts) => {
    if (url !== ai.dataset.action) return { ok: true, json: async () => ({ ready: false, message: 'Test' }) };
    const response = await nextDraft(opts);
    return response?.status ? response : { ok: true, json: async () => response };
  };
  const doc = {
    'anliegen-create': input(), 'anliegen-description': input('Synthetische Beschreibung'),
    'anliegen-prompt-counter': input(), 'anliegen-review': input(),
    'anliegen-review-label': input(), 'anliegen-review-subtitle': input(),
    'anliegen-review-intro': input(), 'anliegen-title': title,
    'anliegen-category': category, 'anliegen-final-description': input(),
    'anliegen-process-select': process, 'anliegen-process-status': processStatus,
    'anliegen-secret': input(), 'anliegen-recipient-preview': input(),
    'anliegen-ai': ai, 'anliegen-ai-status': status,
  };
  vm.runInNewContext(source, {
    document: { getElementById: (id) => doc[id] },
    window: { AbortController, fetch, addEventListener() {}, confirm: () => true },
    AbortController, fetch, FormData: class extends Map { append(key, value) { this.set(key, value); } },
  });
  return { a, b, category, process, processStatus, status, title, ai, prompt: doc['anliegen-description'] };
}

const draft = { title: 'Neues Anliegen', description: 'Beschreibung aus Testdaten', category_id: 2 };

test('model category changes reset an incompatible process without selecting a new one', async () => {
  const f = fixture(() => draft);
  assert.equal(f.process.value, '101');
  assert.equal(f.b.disabled, true);
  await f.ai.fire('click');
  assert.equal(f.category.value, '2');
  assert.equal(f.process.value, '0');
  assert.equal(f.a.disabled, true);
  assert.equal(f.a.hidden, true);
  assert.equal(f.b.disabled, false);
  assert.equal(f.b.hidden, false);
  assert.match(f.processStatus.textContent, /passt nicht zur neuen Kategorie/);

  f.process.value = '202';
  f.process.fire('change');
  await f.ai.fire('click');
  assert.equal(f.process.value, '202', 'same category keeps the manual choice');
  f.category.value = '3';
  f.category.fire('change');
  assert.equal(f.process.value, '0');
  assert.match(f.processStatus.textContent, /kein Prozess auswählbar/);
});

test('a process change during generation prevents a stale draft from overwriting the selection', async () => {
  let complete;
  const f = fixture(() => new Promise((resolve) => { complete = resolve; }));
  const pending = f.ai.fire('click');
  f.process.value = '0';
  f.process.fire('change');
  complete(draft);
  await pending;
  assert.equal(f.category.value, '1');
  assert.equal(f.process.value, '0');
  assert.equal(f.title.value, '');
});

test('changed model leaves the text untouched and blocks retry on the stale page', async () => {
  let requests = 0;
  const f = fixture((opts) => {
    requests++;
    assert.equal(opts.body.get('provider_scope'), 'visible-recipient-token');
    return { ok: false, status: 409, json: async () => ({detail: 'Die angezeigte KI-Zuweisung ist nicht mehr aktuell.'}) };
  });
  await f.ai.fire('click');
  assert.match(f.status.textContent, /KI-Zuweisung ist nicht mehr aktuell/);
  assert.match(f.status.textContent, /Ohne KI erfassen/);
  assert.equal(f.prompt.value, 'Synthetische Beschreibung');
  assert.equal(f.ai.disabled, true);
  await f.ai.fire('click');
  assert.equal(requests, 1);
});
