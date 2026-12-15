import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const extDir = path.join(here, "..", "..", "extension");
const { createRecorder, causeOf } = require(path.join(extDir, "recorder.js"));
const { createRecContent, comboOf } = require(path.join(extDir, "rec_content.js"));
const content = require(path.join(extDir, "content.js"));
const { createHandler } = require(path.join(extDir, "handler.js"));

function emitter() {
  const fns = [];
  return {
    fns,
    addListener: (fn) => fns.push(fn),
    removeListener: (fn) => { const i = fns.indexOf(fn); if (i >= 0) fns.splice(i, 1); },
    fire: (...args) => fns.slice().forEach((fn) => fn(...args)),
  };
}

function fakeClock() {
  const clock = { t: 100000, timers: [], next: 1 };
  clock.now = () => clock.t;
  clock.setTimeout = (fn, ms) => { const id = clock.next++; clock.timers.push({ id, at: clock.t + ms, fn }); return id; };
  clock.clearTimeout = (id) => { clock.timers = clock.timers.filter((x) => x.id !== id); };
  clock.advance = (ms) => {
    clock.t += ms;
    const due = clock.timers.filter((x) => x.at <= clock.t);
    clock.timers = clock.timers.filter((x) => x.at > clock.t);
    due.forEach((x) => x.fn());
  };
  return clock;
}

function world(tabs) {
  const state = { tabs, messages: [], scripts: [] };
  const containers = { "firefox-container-2": { name: "School" } };
  const b = {
    state,
    tabs: {
      onCreated: emitter(), onActivated: emitter(), onUpdated: emitter(),
      get: async (id) => state.tabs.find((t) => t.id === id),
      query: async (q) => (q && q.active ? state.tabs.filter((t) => t.active) : state.tabs),
      executeScript: async (id, d) => { state.scripts.push([id, d.file]); return [undefined]; },
      sendMessage: async (id, msg) => { state.messages.push([id, msg]); },
    },
    webNavigation: { onCommitted: emitter() },
    downloads: { onCreated: emitter() },
    runtime: { onMessage: emitter() },
    contextualIdentities: {
      get: async (id) => { if (!containers[id]) throw new Error("none"); return containers[id]; },
    },
  };
  return b;
}

function setup() {
  const tab = { id: 7, url: "https://learn.uwaterloo.ca/d2l/home", title: "Homepage", cookieStoreId: "firefox-container-2", active: true, windowId: 1 };
  const b = world([tab]);
  const events = [];
  const clock = fakeClock();
  const rec = createRecorder(b, (e) => events.push(e), clock);
  return { b, tab, events, clock, rec };
}

test("recorder: transition types map to causes", () => {
  const cases = [
    [{ transitionType: "typed" }, "typed"],
    [{ transitionType: "generated" }, "typed"],
    [{ transitionType: "auto_bookmark" }, "typed"],
    [{ transitionType: "link" }, "link"],
    [{ transitionType: "form_submit" }, "link"],
    [{ transitionType: "reload" }, "reload"],
    [{ transitionType: "link", transitionQualifiers: ["server_redirect"] }, "redirect"],
    [{ transitionType: "typed", transitionQualifiers: ["client_redirect"] }, "redirect"],
    [{ transitionType: "manual_subframe" }, "other"],
    [{}, "other"],
  ];
  for (const [details, cause] of cases) assert.equal(causeOf(details), cause, JSON.stringify(details));
});

test("recorder: a navigation is emitted once the title settles, with the container name", async () => {
  const { b, tab, events, clock, rec } = setup();
  await rec.start();
  tab.title = "Loading...";
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 0, url: tab.url, transitionType: "typed" });
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 3, url: "https://ads.test/", transitionType: "link" });
  await rec.idle();
  assert.equal(events.length, 0, "waits for the title");
  tab.title = "Homepage - University of Waterloo";
  b.tabs.onUpdated.fire(7, { status: "complete" }, tab);
  await rec.idle();
  assert.equal(events.length, 1);
  const e = events[0];
  assert.equal(e.kind, "navigate");
  assert.deepEqual(e.data, { url: tab.url, title: "Homepage - University of Waterloo", cause: "typed" });
  assert.equal(e.surface.context, "School");
  assert.equal(e.surface.tab_id, 7);
  assert.equal(e.surface.host, "learn.uwaterloo.ca");
  assert.equal(e.ts, 100);
  clock.advance(5000);
  await rec.idle();
  assert.equal(events.length, 1, "the timer was cancelled by the completed load");
});

test("recorder: a slow page is emitted after 1.5 s with whatever title it has", async () => {
  const { b, tab, events, clock, rec } = setup();
  await rec.start();
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 0, url: tab.url, transitionType: "link" });
  clock.advance(1499);
  await rec.idle();
  assert.equal(events.length, 0);
  clock.advance(2);
  await rec.idle();
  assert.equal(events.length, 1);
  assert.equal(events[0].data.cause, "link");
});

test("recorder: default container gives an empty context", async () => {
  const { b, tab, events, rec } = setup();
  tab.cookieStoreId = "firefox-default";
  await rec.start();
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 0, url: tab.url, transitionType: "typed" });
  b.tabs.onUpdated.fire(7, { status: "complete" }, tab);
  await rec.idle();
  assert.equal(events[0].surface.context, "");
});

test("recorder: click.nav is true when a main-frame navigation follows within 1.5 s", async () => {
  const { b, tab, events, clock, rec } = setup();
  await rec.start();
  b.runtime.onMessage.fire({ dexRec: "click", name: "MATH 115", role: "link", href: "/d2l/home/1" }, { tab });
  clock.advance(400);
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 0, url: "https://learn.uwaterloo.ca/d2l/home/1", transitionType: "link" });
  await rec.idle();
  assert.equal(events.length, 1);
  assert.equal(events[0].kind, "click");
  assert.deepEqual(events[0].data, { name: "MATH 115", role: "link", href: "/d2l/home/1", nav: true });
  assert.equal(events[0].surface.context, "School");
  b.tabs.onUpdated.fire(7, { status: "complete" }, tab);
  await rec.idle();
  assert.deepEqual(events.map((e) => e.kind), ["click", "navigate"], "click first, then its navigation");
  assert.ok(events[0].ts < events[1].ts || events[0].ts === events[1].ts);
});

test("recorder: click.nav is false without a navigation, and true for a new tab from that tab", async () => {
  const { b, tab, events, clock, rec } = setup();
  await rec.start();
  b.runtime.onMessage.fire({ dexRec: "click", name: "Download", role: "button", href: "" }, { tab });
  clock.advance(1600);
  await rec.idle();
  assert.equal(events.length, 1);
  assert.equal(events[0].data.nav, false);
  b.runtime.onMessage.fire({ dexRec: "click", name: "Open", role: "link", href: "/n" }, { tab });
  clock.advance(300);
  b.tabs.onCreated.fire({ id: 8, url: "https://learn.uwaterloo.ca/n", openerTabId: 7, cookieStoreId: "firefox-default" });
  await rec.idle();
  assert.deepEqual(events.slice(1).map((e) => [e.kind, e.data.nav]), [["click", true], ["open", undefined]]);
  b.runtime.onMessage.fire({ dexRec: "click", name: "Late", role: "link", href: "" }, { tab });
  clock.advance(1600);
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 0, url: tab.url, transitionType: "link" });
  await rec.idle();
  assert.equal(events.filter((e) => e.kind === "click").at(-1).data.nav, false, "too late to be its consequence");
});

test("recorder: open, focus, download and shortcut events", async () => {
  const { b, tab, events, clock, rec } = setup();
  await rec.start();
  b.tabs.onCreated.fire({ id: 9, url: "about:newtab", cookieStoreId: "firefox-container-2" });
  b.tabs.onActivated.fire({ tabId: 7 });
  b.runtime.onMessage.fire({ dexRec: "keys", combo: "ctrl+f" }, { tab });
  b.runtime.onMessage.fire({ dexRec: "click", name: "Final", role: "link", href: "" }, { tab });
  clock.advance(100);
  b.downloads.onCreated.fire({ filename: "C:\\Users\\me\\Downloads\\exam-info.pdf", url: "https://x/exam-info.pdf" });
  clock.advance(2000);
  await rec.idle();
  const byKind = Object.fromEntries(events.map((e) => [e.kind, e]));
  assert.equal(byKind.open.data.url, "about:newtab");
  assert.equal(byKind.open.surface.context, "School");
  assert.equal(byKind.focus.surface.tab_id, 7);
  assert.deepEqual(byKind.keys.data, { combo: "ctrl+f" });
  assert.deepEqual(byKind.download.data, { filename: "exam-info.pdf", url: "https://x/exam-info.pdf" });
  assert.equal(byKind.download.surface.tab_id, 7);
});

test("recorder: start injects the content scripts into http(s) tabs only, idempotently", async () => {
  const { b, tab, rec } = setup();
  b.state.tabs.push({ id: 8, url: "about:preferences", active: false });
  await rec.start();
  await rec.start();
  await rec.idle();
  assert.deepEqual(b.state.scripts, [[7, "content.js"], [7, "rec_content.js"]]);
  b.tabs.onUpdated.fire(7, { status: "loading" }, tab);
  b.tabs.onUpdated.fire(7, { status: "complete" }, tab);
  await rec.idle();
  assert.equal(b.state.scripts.length, 4, "re-injected after a page load");
});

test("recorder: stop flushes what is pending, tells the pages and removes every listener", async () => {
  const { b, tab, events, rec } = setup();
  await rec.start();
  const emitters = [b.tabs.onCreated, b.tabs.onActivated, b.tabs.onUpdated, b.webNavigation.onCommitted, b.downloads.onCreated, b.runtime.onMessage];
  assert.ok(emitters.every((e) => e.fns.length === 1));
  b.webNavigation.onCommitted.fire({ tabId: 7, frameId: 0, url: tab.url, transitionType: "typed" });
  b.runtime.onMessage.fire({ dexRec: "click", name: "Last", role: "link", href: "" }, { tab });
  await rec.stop();
  assert.deepEqual(events.map((e) => e.kind).sort(), ["click", "navigate"]);
  assert.ok(emitters.every((e) => e.fns.length === 0));
  assert.deepEqual(b.state.messages, [[7, { dexRecCmd: "stop" }]]);
  assert.equal(rec.isActive(), false);
  b.runtime.onMessage.fire({ dexRec: "click", name: "After", role: "link", href: "" }, { tab });
  await rec.idle();
  assert.equal(events.length, 2);
  await rec.start();
  assert.ok(emitters.every((e) => e.fns.length === 1), "can record again");
});

test("handler: rec.start and rec.stop drive the recorder", async () => {
  const { b, rec } = setup();
  const h = createHandler(b, { recorder: rec });
  assert.deepEqual(await h.handle("rec.start", {}), { ok: true });
  assert.equal(rec.isActive(), true);
  assert.deepEqual(await h.handle("rec.stop", {}), { ok: true });
  assert.equal(rec.isActive(), false);
  await assert.rejects(createHandler(b).handle("rec.start", {}), (e) => e.code === "unsupported");
});

// ---- page side: what may never be recorded
function el(tag, props = {}) {
  const attrs = props.attrs || {};
  return {
    tagName: tag.toUpperCase(),
    textContent: props.text || "",
    value: props.value,
    childNodes: [],
    isContentEditable: props.editable === true,
    interactive: props.interactive !== false,
    getAttribute: (n) => (n in attrs ? attrs[n] : null),
    matches(sel) { return this.interactive && sel === content.INTERACTIVE; },
    querySelector: () => null,
  };
}

function pageWorld() {
  const listeners = {};
  const win = {
    addEventListener: (t, fn, cap) => { listeners[t] = { fn, cap }; },
    removeEventListener: (t, fn) => { if (listeners[t] && listeners[t].fn === fn) delete listeners[t]; },
  };
  const sent = [];
  const rc = createRecContent(win, content, (m) => sent.push(m));
  rc.enable();
  const click = (target, path) => listeners.click.fn({ target, composedPath: () => path || [target] });
  const key = (target, init) => listeners.keydown.fn({ target, composedPath: () => [target], ...init });
  return { listeners, sent, rc, click, key };
}

test("rec_content: clicks are captured in the capture phase and named like the snapshot", () => {
  const { listeners, sent, click } = pageWorld();
  assert.equal(listeners.click.cap, true);
  assert.equal(listeners.keydown.cap, true);
  const span = el("span", { text: "MATH 115", interactive: false });
  const link = el("a", { text: "MATH 115", attrs: { href: "/d2l/home/1" } });
  click(span, [span, link, el("body", { interactive: false })]);
  assert.deepEqual(sent, [{ dexRec: "click", name: "MATH 115", role: "link", href: "/d2l/home/1" }]);
  click(el("div", { text: "plain", interactive: false }));
  assert.equal(sent.length, 1, "non-interactive clicks are ignored");
  click(el("button", { attrs: {} }));
  assert.equal(sent[1].name, "", "an unnamed control is sent with an empty name");
});

test("rec_content: text fields are labelled, never read", () => {
  const { sent, click } = pageWorld();
  click(el("input", { value: "my secret query", attrs: { type: "text", placeholder: "Search courses" } }));
  click(el("textarea", { text: "private draft text", value: "private draft text" }));
  click(el("input", { value: "Sign in", attrs: { type: "submit" } }));
  click(el("input", { value: "hunter2", attrs: { type: "password", placeholder: "Password" } }));
  assert.deepEqual(sent.map((m) => m.name), ["Search courses", "", "Sign in"]);
  assert.ok(!JSON.stringify(sent).includes("secret") && !JSON.stringify(sent).includes("hunter2"));
  assert.ok(!JSON.stringify(sent).includes("private"));
});

test("rec_content: printable characters are never emitted, shortcuts are", () => {
  const { sent, key } = pageWorld();
  const body = el("body", { interactive: false });
  for (const init of [
    { key: "a" }, { key: "A", shiftKey: true }, { key: "1" }, { key: " " }, { key: "@", ctrlKey: true, altKey: true, getModifierState: (m) => m === "AltGraph" },
    { key: "Backspace" }, { key: "Delete" }, { key: "ArrowLeft" }, { key: "Shift", shiftKey: true }, { key: "Control", ctrlKey: true },
    { key: "é" }, { key: "Dead" }, { key: "Process" },
  ]) key(body, init);
  assert.deepEqual(sent, [], "nothing was emitted for typing");
  key(body, { key: "f", ctrlKey: true });
  key(body, { key: "P", ctrlKey: true, shiftKey: true });
  key(body, { key: "ArrowLeft", altKey: true });
  key(body, { key: "Enter" });
  key(body, { key: "Escape" });
  key(body, { key: "Tab", shiftKey: true });
  key(body, { key: "F5" });
  key(body, { key: "k", metaKey: true });
  key(body, { key: "=", ctrlKey: true });
  assert.deepEqual(sent.map((m) => m.combo), ["ctrl+f", "ctrl+shift+p", "alt+left", "enter", "esc", "shift+tab", "f5", "win+k", "ctrl+="]);
  assert.ok(sent.every((m) => m.dexRec === "keys"));
});

test("rec_content: nothing at all from a password field", () => {
  const { sent, key } = pageWorld();
  const pw = el("input", { attrs: { type: "password" } });
  for (const init of [{ key: "a" }, { key: "Enter" }, { key: "f", ctrlKey: true }, { key: "Tab" }, { key: "F5" }]) key(pw, init);
  assert.deepEqual(sent, []);
  const text = el("input", { attrs: { type: "text" } });
  key(text, { key: "a" });
  key(text, { key: "Enter" });
  assert.deepEqual(sent.map((m) => m.combo), ["enter"]);
});

test("rec_content: disabling removes the listeners and enabling is idempotent", () => {
  const { listeners, rc, sent, click } = pageWorld();
  rc.enable();
  assert.equal(Object.keys(listeners).length, 2);
  rc.disable();
  assert.equal(Object.keys(listeners).length, 0);
  assert.equal(rc.isEnabled(), false);
  rc.disable();
  assert.deepEqual(sent, []);
  assert.equal(comboOf({ key: "a" }), null);
  assert.equal(click === undefined, false);
});
