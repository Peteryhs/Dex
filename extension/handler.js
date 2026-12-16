(function (root) {
  "use strict";

  const METHODS = ["tabs.open", "tabs.activate", "tabs.get", "page.snapshot", "page.click", "page.follow", "containers.list", "rec.start", "rec.stop", "ping"];
  const SNAPSHOT_WAIT_MS = 5000;
  const SNAPSHOT_POLL_MS = 100;
  const VERSION = "0.3.0";
  const TRACK_MS = 60000;
  const MAX_TRACKED = 200;

  class HandlerError extends Error {
    constructor(code, message) {
      super(message || code);
      this.code = code;
    }
  }

  function normalizeUrl(raw) {
    try {
      const u = new URL(raw);
      u.hash = "";
      let path = u.pathname;
      if (path.length > 1 && path.endsWith("/")) path = path.slice(0, -1);
      return u.protocol + "//" + u.host + path + u.search;
    } catch (e) {
      return String(raw);
    }
  }

  function createHandler(browserApi, deps) {
    const b = browserApi;
    const now = (deps && deps.now) || (() => Date.now());
    const tracked = new Map(); // tabId -> creation time, for tabs this handler created
    const sleep = (deps && deps.sleep) || ((ms) => new Promise((r) => setTimeout(r, ms)));

    async function lastFocusedWindow() {
      try {
        return await b.windows.getLastFocused({ windowTypes: ["normal"] });
      } catch (e) {
        return null;
      }
    }

    async function resolveTabId(params) {
      if (params && params.tabId !== undefined && params.tabId !== null) return params.tabId;
      const win = await lastFocusedWindow();
      const query = { active: true };
      if (win) query.windowId = win.id;
      const tabs = await b.tabs.query(query);
      if (!tabs.length) throw new HandlerError("no_tab", "no active tab");
      return tabs[0].id;
    }

    async function tabsOpen(params) {
      const url = params && params.url;
      if (!url) throw new HandlerError("bad_params", "url required");
      const store = params.cookieStoreId;
      if (store && store !== "firefox-default") {
        try {
          await b.contextualIdentities.get(store);
        } catch (e) {
          throw new HandlerError("no_container", "container " + store + " does not exist");
        }
      }
      if (params.reuse !== false) {
        const want = normalizeUrl(url);
        const tabs = await b.tabs.query({});
        const hit = tabs.find(
          (t) => normalizeUrl(t.url) === want && (!store || t.cookieStoreId === store)
        );
        if (hit) {
          // A reused page may point at a different heading or hash-based view.
          const update = { active: true };
          if (!sameDestination(hit.url, url)) update.url = url;
          await b.tabs.update(hit.id, update);
          await b.windows.update(hit.windowId, { focused: true });
          return { tabId: hit.id, url: update.url || hit.url, reused: true };
        }
      }
      const win = await lastFocusedWindow();
      const create = { url: url, active: true };
      if (win) create.windowId = win.id;
      if (store) create.cookieStoreId = store;
      const tab = await b.tabs.create(create);
      track(tab.id);
      await b.windows.update(tab.windowId !== undefined ? tab.windowId : win && win.id, { focused: true });
      return { tabId: tab.id, url: url, reused: false };
    }

    function prune() {
      const t = now();
      for (const [id, born] of tracked) {
        if (t - born > TRACK_MS || tracked.size > MAX_TRACKED) tracked.delete(id);
      }
    }

    function track(tabId) {
      if (tabId === undefined || tabId === null) return;
      prune();
      tracked.set(tabId, now());
    }

    // Called from tabs.onRemoved: returns the `tab.closed` event data for a tab we opened.
    function tabClosed(tabId) {
      prune();
      if (!tracked.has(tabId)) return null;
      const born = tracked.get(tabId);
      tracked.delete(tabId);
      return { tabId: tabId, aliveMs: Math.max(0, now() - born) };
    }

    async function tabsActivate(params) {
      const tab = await b.tabs.update(params.tabId, { active: true });
      await b.windows.update(tab.windowId, { focused: true });
      return { tabId: tab.id };
    }

    async function tabsGet(params) {
      const id = await resolveTabId(params);
      const t = await b.tabs.get(id);
      return {
        id: t.id, url: t.url, title: t.title, status: t.status,
        cookieStoreId: t.cookieStoreId, windowId: t.windowId, active: t.active,
      };
    }

    async function waitComplete(tabId) {
      let waited = 0;
      while (waited < SNAPSHOT_WAIT_MS) {
        const t = await b.tabs.get(tabId);
        if (t.status === "complete") return;
        await sleep(SNAPSHOT_POLL_MS);
        waited += SNAPSHOT_POLL_MS;
      }
    }

    async function runInTab(tabId, code) {
      try {
        const out = await b.tabs.executeScript(tabId, { code: code, allFrames: false });
        return out && out[0];
      } catch (e) {
        throw new HandlerError("script_failed", String(e && e.message ? e.message : e));
      }
    }

    async function injectContent(tabId) {
      try {
        await b.tabs.executeScript(tabId, { file: "content.js", allFrames: false });
      } catch (e) {
        throw new HandlerError("script_failed", String(e && e.message ? e.message : e));
      }
    }

    async function pageSnapshot(params) {
      const tabId = await resolveTabId(params);
      await waitComplete(tabId);
      await injectContent(tabId);
      const code = params && params.context === true ? "window.__dex.snapshot(true)" : "window.__dex.snapshot()";
      const snap = await runInTab(tabId, code);
      if (!snap) throw new HandlerError("script_failed", "empty snapshot");
      return snap;
    }

    async function pageClick(params) {
      if (params === undefined || params.nodeId === undefined) {
        throw new HandlerError("bad_params", "nodeId required");
      }
      const tabId = await resolveTabId(params);
      const res = await runInTab(tabId, "window.__dex ? window.__dex.click(" + JSON.stringify(String(params.nodeId)) + ") : { ok: false, error: 'stale_node' }");
      if (!res || !res.ok) {
        throw new HandlerError(res && res.error ? res.error : "stale_node", "node is not in the latest snapshot");
      }
      return { ok: true };
    }

    function sameDestination(actual, expected) {
      // Permit canonical trailing slashes. A different fragment, query or host
      // might represent an entirely different document.
      try {
        return normalizeUrl(actual) === normalizeUrl(expected) &&
          new URL(actual).hash === new URL(expected).hash;
      } catch (_) { return false; }
    }

    async function pageFollow(params) {
      if (!params || !Number.isInteger(params.tabId) || typeof params.url !== "string" ||
          typeof params.label !== "string" || !params.label.trim() || params.label.length > 120) {
        throw new HandlerError("bad_params", "tabId, url and label required");
      }
      let base;
      try { base = new URL(params.url); } catch (_) { throw new HandlerError("bad_params"); }
      if (!["http:", "https:"].includes(base.protocol) || base.username || base.password) {
        throw new HandlerError("bad_params", "invalid url");
      }
      const id = params.tabId;
      await waitComplete(id);
      const source = (await b.tabs.get(id)).url;
      if (!sameDestination(source, base.href)) throw new HandlerError("stale_page");
      await injectContent(id);
      const code = "window.__dex.follow(" + JSON.stringify(params.label) + "," + JSON.stringify(source) + ")";
      for (let attempt = 0; attempt < 6; attempt++) {
        const res = await runInTab(id, code);
        if (res && res.ok) {
          let target;
          try { target = new URL(res.url); } catch (_) { throw new HandlerError("unsafe_link"); }
          if (!["http:", "https:"].includes(target.protocol) || target.origin !== base.origin ||
              target.username || target.password) throw new HandlerError("unsafe_link");
          if ((await b.tabs.get(id)).url !== source) throw new HandlerError("stale_page");
          await b.tabs.update(id, { url: target.href });
          // tabs.update can resolve while the old document is still visible.
          for (let waited = 0; waited < SNAPSHOT_WAIT_MS; waited += SNAPSHOT_POLL_MS) {
            const tab = await b.tabs.get(id);
            if (tab.status === "complete" && sameDestination(tab.url, target.href)) {
              return { ok: true, url: tab.url };
            }
            if (tab.status === "complete" && tab.url !== source) break;
            await sleep(SNAPSHOT_POLL_MS);
          }
          throw new HandlerError("stale_page");
        }
        const error = res && res.error || "no_link";
        if (error !== "no_link" || attempt === 5) throw new HandlerError(error);
        await sleep(100);
      }
    }

    async function containersList() {
      const list = await b.contextualIdentities.query({});
      return list.map((c) => ({ cookieStoreId: c.cookieStoreId, name: c.name, color: c.color, icon: c.icon }));
    }

    const table = {
      "tabs.open": tabsOpen,
      "tabs.activate": tabsActivate,
      "tabs.get": tabsGet,
      "page.snapshot": pageSnapshot,
      "page.click": pageClick,
      "page.follow": pageFollow,
      "containers.list": containersList,
      "rec.start": async () => {
        if (!deps || !deps.recorder) throw new HandlerError("unsupported", "recording is not available");
        await deps.recorder.start();
        return { ok: true };
      },
      "rec.stop": async () => {
        if (!deps || !deps.recorder) throw new HandlerError("unsupported", "recording is not available");
        await deps.recorder.stop();
        return { ok: true };
      },
      ping: async () => ({ pong: true, version: VERSION }),
    };

    async function handle(method, params) {
      const fn = table[method];
      if (!fn) throw new HandlerError("unknown_method", "unknown method " + method);
      return fn(params || {});
    }

    return { handle: handle, METHODS: METHODS, tabClosed: tabClosed };
  }

  const api = { createHandler: createHandler, METHODS: METHODS, HandlerError: HandlerError, normalizeUrl: normalizeUrl };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.DexHandler = api;
})(typeof self !== "undefined" ? self : this);
