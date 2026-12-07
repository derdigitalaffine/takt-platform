/* Exercise the actual agent handlers with a minimal DOM, without network calls. */
const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const script = fs.readFileSync(path.join(__dirname, "../app/static/law-ai-agents.js"), "utf8");

function node(attrs = {}, value = "") {
  return {
    attrs, value, events: {}, dataset: {}, hidden: false, textContent: "",
    classList: { values: new Set(), add(v) { this.values.add(v); } },
    getAttribute(key) { return this.attrs[key] ?? null; },
    addEventListener(key, callback) { this.events[key] = callback; },
    dispatchEvent(event) { this.lastEvent = event.type; },
    focus() { this.focused = true; },
    scrollIntoView() { this.scrolled = true; },
    setSelectionRange(start, end) { this.selection = [start, end]; },
    click() { this.events.click?.(); },
  };
}

function fixture({ text = "§ 1 Gebühren\n§ 2 Schluss", quote = "§ 2 Schluss", offset = 13, confirm = false } = {}) {
  const editor = node({}, text);
  const title = node({}, "Importtitel");
  title.maxLength = 400;
  const workspace = node(), back = node(), filter = node({}, "all"), search = node(), count = node();
  back.hidden = true;
  const locate = node({"data-law-ai-locate": quote, "data-law-ai-offset": String(offset)});
  const heading = node({"data-law-ai-apply-heading": quote, "data-law-ai-offset": String(offset),
                        "data-law-ai-heading-level": "3"});
  const field = node({"data-law-ai-apply-field": "title", "data-law-ai-value": "KI-Titel"});
  const high = node(), low = node();
  high.dataset.lawFinding = "high"; high.textContent = "Gebühr prüfen";
  low.dataset.lawFinding = "low"; low.textContent = "Verweis prüfen";
  const selectors = {".law-workspace": workspace, "[data-law-return-to-finding]": back,
    "[data-law-findings-filter]": filter, "[data-law-findings-search]": search,
    "[data-law-findings-count]": count};
  const collections = {"[data-law-ai-locate]": [locate], "[data-law-ai-apply-heading]": [heading],
    "[data-law-ai-apply-field]": [field], "[data-law-finding]": [high, low]};
  const document = {
    getElementById: id => ({"law-ai-body": editor, "law-ai-title": title})[id] || null,
    querySelector: selector => selectors[selector] || null,
    querySelectorAll: selector => collections[selector] || [],
  };
  vm.runInNewContext(script, { document, window: {confirm: () => confirm}, Event: class {constructor(type) {this.type = type;}} });
  return {editor, title, workspace, back, locate, heading, field, filter, search, count, high, low};
}

test("evidence reveals the editor and can return to the finding", () => {
  const f = fixture();
  f.locate.click();
  assert.ok(f.workspace.classList.values.has("law-review-editor-open"));
  assert.equal(f.back.hidden, false);
  assert.equal(f.editor.value.slice(...f.editor.selection), "§ 2 Schluss");
  f.back.click();
  assert.equal(f.locate.focused, true);
});

test("changed draft refuses a stale offset when the quote is repeated", () => {
  const f = fixture({text: "§ 2 Schluss", offset: 0});
  f.editor.value += "\n§ 2 Schluss";
  f.locate.click();
  f.heading.click();
  assert.equal(f.editor.selection, undefined);
  assert.equal(f.editor.value, "§ 2 Schluss\n§ 2 Schluss");
  assert.match(f.heading.textContent, /nicht eindeutig/);
});

test("formatting highlights the unique heading without reloading", () => {
  const f = fixture();
  f.heading.click();
  assert.equal(f.editor.value, "§ 1 Gebühren\n### § 2 Schluss");
  assert.equal(f.editor.value.slice(...f.editor.selection), "### § 2 Schluss");
  assert.equal(f.editor.lastEvent, "input");
});

test("metadata transfer preserves a manually edited value without consent", () => {
  const f = fixture();
  f.title.value = "Manuell";
  f.field.click();
  assert.equal(f.title.value, "Manuell");
  const g = fixture({confirm: true});
  g.title.value = "Manuell";
  g.field.click();
  assert.equal(g.title.value, "KI-Titel");
  assert.ok(g.workspace.classList.values.has("law-review-editor-open"));
});

test("verification filter combines priority and free-text search", () => {
  const f = fixture();
  f.filter.value = "important"; f.filter.events.change();
  assert.equal(f.high.hidden, false);
  assert.equal(f.low.hidden, true);
  assert.equal(f.count.textContent, "1 von 2 Hinweisen sichtbar");
  f.search.value = "Verweis"; f.search.events.input();
  assert.equal(f.high.hidden, true);
  assert.equal(f.low.hidden, true);
  assert.equal(f.count.textContent, "0 von 2 Hinweisen sichtbar");
});
