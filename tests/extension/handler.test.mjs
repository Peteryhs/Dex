import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import path from "node:path";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const extDir = path.join(here, "..", "..", "extension");
const { createHandler, METHODS } = require(path.join(extDir, "handler.js"));
const { connectBridge } = require(path.join(extDir, "connect.js"));
const content = require(path.join(extDir, "content.js"));

// ---------- minimal fake DOM (content.js only) ----------
class El {
  constructor(tag, attrs = {}, text = "", children = []) {
    this.tagName = tag.toUpperCase();
    this.attrs = attrs;
    this.textContent = text;
    this.children = children;
    this.shadowRoot = null;
    this.rect = { width: 10, height: 10, top: 5, bottom: 15, left: 5, right: 15 };
    this.isConnected = true;
    this.clicked = false;
    this.value = attrs.value || "";
    this.owner = null;
  }
  getAttribute(n) { return n in this.attrs ? this.attrs[n] : null; }
  getBoundingClientRect() { return this.rect; }
  getRootNode() { return this.owner; }
  click() { this.clicked = true; }
  scrollIntoView() {}
  querySelector(sel) {
    const m = /^img\[alt\]$/.exec(sel);
    if (!m) return null;
    return flatten(this).find((e) => e.tagName === "IMG" && e.getAttribute("alt") !== null) || null;
  }
  querySelectorAll() { return flatten(this); }
  matches(sel) {
    return sel.split(",").some((part) => {
      const m = /^\s*([a-z]*)(?:\[([a-z-]+)(?:=([a-z]+))?\])?\s*$/.exec(part);
      if (!m) return false;
      const [, tag, attr, val] = m;
      if (tag && this.tagName.toLowerCase() !== tag) return false;
      if (attr) {
        const got = this.getAttribute(attr);
        if (got === null) return false;
        if (val !== undefined && got !== val) return false;
      }
      return Boolean(tag || attr);
    });
  }
}
function flatten(el) {
  const out = [];
  for (const c of el.children) { out.push(c, ...flatten(c)); }
  return out;
}
function setOwner(node, owner) {
  node.owner = owner;
  node.children.forEach((c) => setOwner(c, owner));
}
function makeRoot(children) {
  const root = {
    children,
    ids: new Map(),
    querySelectorAll() { return flatten(root); },
    getElementById(id) { return root.ids.get(id) || null; },
  };
  children.forEach((c) => setOwner(c, root));
  return root;
}
function makeWin(rootChildren) {
  const doc = makeRoot(rootChildren);
  doc.title = "Fake page";
  return {
    document: doc, innerHeight: 100, innerWidth: 100,
    location: { href: "https://fake.test/" },
    getComputedStyle: () => ({ visibility: "visible", display: "block" }),
  };
}

test("content.js: accessible name precedence and roles", () => {
  const win = makeWin([]);
  const labelTarget = new El("span", {}, "Labelled by span");
  win.document.ids.set("lbl", labelTarget);
  const cases = [
    [new El("button", { "aria-label": "Aria", title: "T" }, "Text"), "Aria"],
    [new El("button", { "aria-labelledby": "lbl" }, "Text"), "Labelled by span"],
    [new El("a", { href: "/x" }, "  Link\n  text "), "Link text"],
    [new El("a", { href: "/x", title: "Titled" }, ""), "Titled"],
    [new El("a", { href: "/x" }, "", [new El("img", { alt: "Logo" })]), "Logo"],
    [new El("input", { type: "submit", value: "Go" }), "Go"],
    [new El("input", { type: "text", placeholder: "Search here" }), "Search here"],
  ];
  for (const [el] of cases) el.owner = win.document;
  for (const [el, want] of cases) assert.equal(content.nameOf(el), want);
  assert.equal(content.roleOf(new El("a", { href: "/" })), "link");
  assert.equal(content.roleOf(new El("div", { role: "tab" })), "tab");
  assert.equal(content.roleOf(new El("input", { type: "checkbox" })), "checkbox");
});

test("content.js: name falls back to shadow-root and slotted text", () => {
  const host = new El("div", { role: "link" });
  host.shadowRoot = makeRoot([new El("span", {}, "Card title"), new El("span", {}, "in shadow")]);
  assert.equal(content.nameOf(host), "Card title in shadow");

  const slotted = new El("span", {}, "Slotted label");
  const slot = new El("slot");
  slot.assignedNodes = () => [slotted];
  const host2 = new El("div", { role: "link" });
  host2.shadowRoot = makeRoot([new El("div", {}, "", [slot])]);
  assert.equal(content.nameOf(host2), "Slotted label");

  const nested = new El("div");
  nested.shadowRoot = makeRoot([new El("b", {}, "Nested")]);
  const host3 = new El("div", { role: "link", title: "Title attr" });
  host3.shadowRoot = makeRoot([nested]);
  assert.equal(content.nameOf(host3), "Nested");
  assert.equal(content.nameOf(new El("div", { role: "link", title: "Only title" })), "Only title");

  const long = new El("div", { role: "link" });
  long.shadowRoot = makeRoot([new El("p", {}, "x".repeat(500))]);
  assert.equal(content.nameOf(long).length, 200);
  const aria = new El("div", { role: "link", "aria-label": "Aria wins" });
  aria.shadowRoot = makeRoot([new El("p", {}, "ignored")]);
  assert.equal(content.nameOf(aria), "Aria wins");
});

test("content.js: recurses into nested open shadow roots, viewport first", () => {
  const deep = new El("a", { href: "/deep" }, "MATH 117");
  const innerHost = new El("div");
  innerHost.shadowRoot = makeRoot([deep]);
  const outerHost = new El("div");
  outerHost.shadowRoot = makeRoot([innerHost]);
  const offscreen = new El("button", {}, "Offscreen");
  offscreen.rect = { width: 10, height: 10, top: 500, bottom: 510, left: 0, right: 10 };
  const light = new El("a", { href: "/l" }, "Light");
  const hidden = new El("a", { href: "/h" }, "Hidden");
  hidden.rect = { width: 0, height: 0, top: 0, bottom: 0, left: 0, right: 0 };
  const win = makeWin([offscreen, outerHost, light, hidden]);
  const dex = content.createDex(win);
  const snap = dex.snapshot();
  assert.deepEqual(snap.nodes.map((n) => n.name), ["MATH 117", "Light", "Offscreen"]);
  assert.equal(snap.nodes[0].role, "link");
  assert.equal(snap.nodes[2].inViewport, false);
  assert.equal(snap.title, "Fake page");
  assert.deepEqual(dex.click(snap.nodes[0].id), { ok: true });
  assert.equal(deep.clicked, true);
  assert.deepEqual(dex.click("nope"), { ok: false, error: "stale_node" });
  deep.isConnected = false;
  assert.equal(dex.click(snap.nodes[0].id).error, "stale_node");
});

test("content.js: caps nodes and renumbers each snapshot", () => {
  const many = Array.from({ length: content.MAX_NODES + 50 }, (_, i) => new El("a", { href: "/" + i }, "Link " + i));
  const dex = content.createDex(makeWin(many));
  const snap = dex.snapshot();
  assert.equal(snap.nodes.length, content.MAX_NODES);
  assert.equal(dex.nodes.size, content.MAX_NODES);
  assert.equal(dex.snapshot().nodes[0].id, "n1");
});

test("content.js: re-injection keeps the same __dex", () => {
  const code = readFileSync(path.join(extDir, "content.js"), "utf8");
  const win = makeWin([new El("a", { href: "/" }, "One")]);
  win.window = win;
  const ctx = vm.createContext(win);
  vm.runInContext(code, ctx);
  const first = ctx.__dex;
  assert.ok(first);
  vm.runInContext(code, ctx);
  assert.equal(ctx.__dex, first);
  assert.equal(vm.runInContext("window.__dex.snapshot().nodes.length", ctx), 1);
});

// ---------- handler against a fake browser API ----------
function fakeBrowser() {
  const state = {
    nextId: 10,
    tabs: [{ id: 1, url: "https://a.test/page/", windowId: 1, cookieStoreId: "firefox-default", active: true, status: "complete" }],
    calls: [],
    scripts: [],
  };
  const containers = [{ cookieStoreId: "firefox-container-2", name: "Work", color: "orange", icon: "briefcase" }];
  const api = {
    state,
    windows: {
      getLastFocused: async () => ({ id: 1 }),
      update: async (id, info) => { state.calls.push(["windows.update", id, info]); return {}; },
    },
    tabs: {
      query: async (q) => state.tabs.filter((t) => (q.active === undefined || t.active === q.active) && (q.windowId === undefined || t.windowId === q.windowId)),
      get: async (id) => state.tabs.find((t) => t.id === id),
      update: async (id, info) => {
        state.calls.push(["tabs.update", id, info]);
        const tab = state.tabs.find((t) => t.id === id);
        if (info.url) tab.url = info.url;
        return tab;
      },
      create: async (info) => {
        const t = { id: state.nextId++, url: info.url, windowId: info.windowId || 1, cookieStoreId: info.cookieStoreId || "firefox-default", active: true, status: "complete" };
        state.tabs.push(t);
        state.calls.push(["tabs.create", info]);
        return t;
      },
      executeScript: async (id, details) => {
        state.scripts.push(details);
        if (details.file) return [undefined];
        if (details.code.startsWith("window.__dex.follow(")) {
          const tab = state.tabs.find(t => t.id === id);
          const first = tab.url === "https://guide.test/";
          const win = makeWin([new El("a", { href: first ? "/docs" : "/docs/api" }, first ? "Docs" : "API")]);
          win.location.href = tab.url;
          win.__dex = content.createDex(win);
          return [vm.runInNewContext(details.code, { window: win })];
        }
        if (details.code === "window.__dex.snapshot()") {
          return [{ url: "https://a.test/", title: "A", nodes: [{ id: "n1", role: "link", name: "MATH 117", tag: "a", href: "/m", inViewport: true }] }];
        }
        if (details.code.includes('"bad"')) return [{ ok: false, error: "stale_node" }];
        return [{ ok: true }];
      },
    },
    contextualIdentities: {
      get: async (id) => { const c = containers.find((x) => x.cookieStoreId === id); if (!c) throw new Error("no such"); return c; },
      query: async () => containers,
    },
  };
  return api;
}

async function rejectsWith(promise, code) {
  await assert.rejects(promise, (e) => e.code === code);
}

test("handler: METHODS matches the dispatch table", async () => {
  const recorder = { start: async () => {}, stop: async () => {} };
  const h = createHandler(fakeBrowser(), { recorder });
  assert.deepEqual(h.METHODS, METHODS);
  for (const m of METHODS.filter((x) => x !== "page.click" && x !== "page.follow" && x !== "tabs.activate")) {
    await h.handle(m, m === "tabs.open" ? { url: "https://z.test/" } : {});
  }
  await rejectsWith(h.handle("nope", {}), "unknown_method");
});

test("handler: tabs.open creates, reuses, honours containers", async () => {
  const b = fakeBrowser();
  const h = createHandler(b);
  const fresh = await h.handle("tabs.open", { url: "https://new.test/x", reuse: true });
  assert.equal(fresh.reused, false);
  assert.ok(fresh.tabId >= 10);
  assert.ok(b.state.calls.some((c) => c[0] === "windows.update" && c[2].focused));
  const again = await h.handle("tabs.open", { url: "https://new.test/x/#frag", reuse: true });
  assert.deepEqual([again.reused, again.tabId], [true, fresh.tabId]);
  assert.equal((await b.tabs.get(fresh.tabId)).url, "https://new.test/x/#frag");
  const top = await h.handle("tabs.open", { url: "https://new.test/x", reuse: true });
  assert.equal(top.tabId, fresh.tabId);
  assert.equal((await b.tabs.get(fresh.tabId)).url, "https://new.test/x");
  const reuseA = await h.handle("tabs.open", { url: "https://a.test/page", reuse: true });
  assert.deepEqual([reuseA.reused, reuseA.tabId], [true, 1]);
  const work = await h.handle("tabs.open", { url: "https://a.test/page", cookieStoreId: "firefox-container-2", reuse: true });
  assert.equal(work.reused, false);
  assert.equal(b.state.tabs.at(-1).cookieStoreId, "firefox-container-2");
  await rejectsWith(h.handle("tabs.open", { url: "https://q.test/", cookieStoreId: "firefox-container-9" }), "no_container");
  const dupe = await h.handle("tabs.open", { url: "https://a.test/page", reuse: false });
  assert.equal(dupe.reused, false);
});

test("handler: snapshot and click", async () => {
  const b = fakeBrowser();
  const h = createHandler(b, { sleep: async () => {} });
  const snap = await h.handle("page.snapshot", {});
  assert.equal(snap.nodes[0].name, "MATH 117");
  assert.deepEqual(b.state.scripts[0], { file: "content.js", allFrames: false });
  await h.handle("page.snapshot", { context: true });
  assert.equal(b.state.scripts.at(-1).code, "window.__dex.snapshot(true)");
  assert.deepEqual(await h.handle("page.click", { nodeId: "n1" }), { ok: true });
  await rejectsWith(h.handle("page.click", { nodeId: "bad" }), "stale_node");
  await rejectsWith(h.handle("page.click", {}), "bad_params");
});

test("handler: snapshot proceeds after the load wait when the tab never completes", async () => {
  const b = fakeBrowser();
  b.state.tabs[0].status = "loading";
  let slept = 0;
  const h = createHandler(b, { sleep: async (ms) => { slept += ms; } });
  const snap = await h.handle("page.snapshot", { tabId: 1 });
  assert.equal(snap.nodes.length, 1);
  assert.ok(slept >= 5000);
});

// ---------- live bridge session, driven from Python (tests/test_extension_node.py) ----------
test("bridge session", { skip: !process.env.DEX_BRIDGE_URL, timeout: 40000 }, async () => {
  const handler = createHandler(fakeBrowser(), { sleep: async () => {} });
  let finish;
  const done = new Promise((r) => { finish = r; });
  const wrapped = {
    handle: async (method, params) => {
      if (method === "test.done") { finish(); return { ok: true }; }
      return handler.handle(method, params);
    },
  };
  const conn = connectBridge({
    url: process.env.DEX_BRIDGE_URL,
    token: process.env.DEX_BRIDGE_TOKEN,
    handler: wrapped,
    WebSocketImpl: WebSocket,
    minDelay: 50,
    maxDelay: 200,
  });
  await done;
  await new Promise((r) => setTimeout(r, 100));
  conn.close();
});

test("handler: tracks created tabs and reports tab.closed with their age", async () => {
  let clock = 1000;
  const b = fakeBrowser();
  const h = createHandler(b, { now: () => clock });
  const fresh = await h.handle("tabs.open", { url: "https://new.test/x", reuse: true });
  const reused = await h.handle("tabs.open", { url: "https://a.test/page", reuse: true });
  assert.equal(reused.reused, true);
  clock += 3200;
  assert.equal(h.tabClosed(reused.tabId), null, "reused tabs were not created by Dex");
  assert.equal(h.tabClosed(999), null);
  assert.deepEqual(h.tabClosed(fresh.tabId), { tabId: fresh.tabId, aliveMs: 3200 });
  assert.equal(h.tabClosed(fresh.tabId), null, "reported once");
});

test("handler: stops tracking tabs after a minute", async () => {
  let clock = 0;
  const h = createHandler(fakeBrowser(), { now: () => clock });
  const t = await h.handle("tabs.open", { url: "https://new.test/y", reuse: false });
  clock += 61000;
  assert.equal(h.tabClosed(t.tabId), null);
});

test("handler: ping reports the extension version", async () => {
  const h = createHandler(fakeBrowser());
  assert.equal((await h.handle("ping", {})).version, "0.3.0");
});

test("content.js: disabled controls are excluded and rechecked before click", () => {
  const disabled = new El("button", { "aria-disabled": "true" }, "Save");
  const enabled = new El("button", {}, "Save");
  const dex = content.createDex(makeWin([disabled, enabled]));
  const snapshot = dex.snapshot();
  assert.equal(snapshot.nodes.length, 1);
  assert.equal(snapshot.nodes[0].role, "button");
  enabled.attrs["aria-disabled"] = "true";
  assert.equal(dex.click(snapshot.nodes[0].id).ok, false);
  assert.equal(enabled.clicked, false);
});

test("content.js: snapshots use labels, never editable values, and reject changed links", () => {
  const secret = new El("input", { type: "password", value: "private" });
  const area = new El("textarea", { placeholder: "Message" }, "private draft");
  const link = new El("a", { href: "/report" }, "Report");
  const dex = content.createDex(makeWin([secret, area, link]));
  const snap = dex.snapshot();
  assert.deepEqual(snap.nodes.map(n => n.name), ["Message", "Report"]);
  link.attrs.href = "/other";
  assert.equal(dex.click(snap.nodes[1].id).ok, false);
  assert.equal(link.clicked, false);
});

test("content.js: repeated controls expose context and reject changed rows", () => {
  const a = new El("button", {}, "Edit");
  const b = new El("button", {}, "Edit");
  const rowA = new El("li", {}, "Budget Edit", [a]);
  const rowB = new El("li", {}, "Forecast Edit", [b]);
  rowA.nodeType = rowB.nodeType = 1;
  rowA.hasAttribute = rowB.hasAttribute = () => false;
  rowA.childNodes = [{ nodeType: 3, data: "Budget Edit" }];
  rowB.childNodes = [{ nodeType: 3, data: "Forecast Edit" }];
  a.closest = () => rowA;
  b.closest = () => rowB;
  const dex = content.createDex(makeWin([rowA, rowB]));
  assert.equal(dex.snapshot().nodes[0].context, undefined);
  const nodes = dex.snapshot(true).nodes;
  assert.equal(nodes[0].context, "Budget Edit");
  assert.equal(nodes[1].context, "Forecast Edit");
  rowA.childNodes[0].data = "Changed Edit";
  assert.deepEqual(dex.click(nodes[0].id), { ok: false, error: "stale_node" });
  assert.equal(a.clicked, false);
});

test("context runs on request, skips private text and rejects a new matching control", () => {
  const a = new El("button", {}, "Edit");
  const row = new El("li", {}, "Budget", [a]);
  const win = makeWin([row]);
  const dex = content.createDex(win);
  let lookups = 0;
  a.closest = () => { lookups++; return row; };
  const text = data => ({ nodeType: 3, data });
  function element(tag, content, attrs = {}) {
    const node = new El(tag, attrs);
    node.nodeType = 1;
    node.hasAttribute = key => key in attrs;
    node.childNodes = [text(content)];
    return node;
  }
  row.nodeType = 1;
  row.hasAttribute = () => false;
  const hidden = element("span", "hidden");
  const editable = element("div", "draft");
  editable.isContentEditable = true;
  row.childNodes = [text("Budget"), hidden, editable, element("textarea", "draft"),
    element("span", "private", { "aria-hidden": "true" })];
  win.getComputedStyle = el => ({ display: el === hidden ? "none" : "block" });
  dex.snapshot();
  assert.equal(lookups, 0);
  const snap = dex.snapshot(true);
  assert.equal(snap.nodes[0].context, "Budget");
  assert.equal(dex.click(snap.nodes[0].id).ok, true);
  a.clicked = false;
  const b = new El("button", {}, "Edit");
  b.closest = () => row;
  row.children.push(b);
  assert.equal(dex.click(snap.nodes[0].id).ok, false);
  assert.equal(a.clicked, false);
});


test("content follow: unique safe anchors only", () => {
  const a = new El("a", { href: "/courses" }, "Course list!");
  const duplicate = new El("a", { href: "/courses" }, "Course list");
  const win = makeWin([a, duplicate]);
  const dex = content.createDex(win);
  assert.deepEqual(dex.follow("COURSE list", win.location.href), { ok: true, url: "https://fake.test/courses" });
  duplicate.attrs.href = "/other";
  assert.equal(dex.follow("course list", win.location.href).error, "ambiguous_link");
  duplicate.attrs.href = "https://outside.test/";
  assert.equal(dex.follow("course list", win.location.href).error, "unsafe_link");
  assert.equal(dex.follow("course list", "https://fake.test/old").error, "stale_page");
  assert.equal(a.clicked, false);
});

test("handler follow navigates only after resolving and checking the page", async () => {
  const b = fakeBrowser();
  const old = b.tabs.executeScript;
  b.tabs.executeScript = async (id, details) => details.code && details.code.includes(".__dex.follow(") ? [{ ok: true, url: "https://a.test/next" }] : old(id, details);
  const h = createHandler(b, { sleep: async () => {} });
  assert.deepEqual(await h.handle("page.follow", { tabId: 1, url: "https://a.test/page/", label: "Next" }), { ok: true, url: "https://a.test/next" });
  assert.deepEqual(b.state.calls.at(-1), ["tabs.update", 1, { url: "https://a.test/next" }]);
  await rejectsWith(h.handle("page.follow", { tabId: 1, url: "https://a.test/old", label: "Next" }), "stale_page");
});

test("content follow skips non-links and rejects downloads and unsafe URLs", () => {
  const a = new El("a", { href: "/guide", role: "button" }, "Guide");
  const win = makeWin([a]);
  const dex = content.createDex(win);
  const follow = () => dex.follow("Guide", win.location.href);
  assert.equal(follow().error, "no_link");
  a.attrs = { href: "/guide", "aria-hidden": "true" };
  assert.equal(follow().error, "no_link");
  a.attrs = { href: "/guide", download: "" };
  assert.equal(follow().error, "unsafe_link");
  for (const href of ["/%6Cogout", "/checkout", "https://user@fake.test/", "javascript:void(0)"]) {
    a.attrs = { href };
    assert.equal(follow().error, "unsafe_link");
  }
  assert.equal(a.clicked, false);
});

test("handler follow stops on an unexpected redirect", async () => {
  const b = fakeBrowser();
  b.tabs.executeScript = async () => [{ ok: true, url: "https://a.test/docs" }];
  b.tabs.update = async () => { b.state.tabs[0].url = "https://other.test/login"; };
  const h = createHandler(b, { sleep: async () => {} });
  await rejectsWith(h.handle("page.follow", { tabId: 1, url: "https://a.test/page", label: "Docs" }), "stale_page");
});
