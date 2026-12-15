(function (root) {
  "use strict";

  // Workflow recording, background side. Pure logic over an injected browser API so it can be
  // tested in Node. Emits ONE event format: {kind, surface, data, ts} (see docs/DESIGN.md).
  const CLICK_NAV_MS = 1500;
  const TITLE_SETTLE_MS = 1500;
  const DOWNLOAD_TAB_MS = 10000;
  const HTTP = /^https?:/i;

  function causeOf(details) {
    const qualifiers = details.transitionQualifiers || [];
    if (qualifiers.indexOf("server_redirect") >= 0 || qualifiers.indexOf("client_redirect") >= 0) {
      return "redirect";
    }
    switch (details.transitionType) {
      case "typed":
      case "generated":
      case "auto_bookmark":
        return "typed";
      case "link":
      case "form_submit":
        return "link";
      case "reload":
        return "reload";
      default:
        return "other";
    }
  }

  function basename(path) {
    const parts = String(path || "").split(/[\\/]/);
    return parts[parts.length - 1] || "";
  }

  function hostOf(url) {
    try {
      return new URL(url).hostname;
    } catch (e) {
      return "";
    }
  }

  function createRecorder(b, emit, deps) {
    const now = (deps && deps.now) || (() => Date.now());
    const setT = (deps && deps.setTimeout) || ((fn, ms) => setTimeout(fn, ms));
    const clearT = (deps && deps.clearTimeout) || ((id) => clearTimeout(id));
    let active = false;
    let listeners = [];
    const pendingNav = new Map(); // tabId -> {ts, url, cause, timer}
    const contexts = new Map(); // cookieStoreId -> container name
    const inflight = new Set();
    let pendingClick = null; // {tabId, ts, tab, data, timer}
    let lastTabId = null;
    let lastClick = { tabId: null, ts: 0 };

    function track(promise) {
      const p = Promise.resolve(promise).catch(function () {});
      inflight.add(p);
      p.then(function () {
        inflight.delete(p);
      });
      return p;
    }

    async function contextName(store) {
      if (!store || store === "firefox-default") return "";
      if (contexts.has(store)) return contexts.get(store);
      let name = "";
      try {
        const identity = await b.contextualIdentities.get(store);
        name = (identity && identity.name) || "";
      } catch (e) {
        name = "";
      }
      contexts.set(store, name);
      return name;
    }

    // `hint` is the tab as it was when the event happened; without it the tab is looked up.
    async function surfaceFor(tabId, hint) {
      let tab = hint;
      if (!tab) {
        try {
          tab = await b.tabs.get(tabId);
        } catch (e) {
          return null;
        }
      }
      const url = tab.url || tab.pendingUrl || "";
      return {
        kind: "page",
        host: hostOf(url),
        url: url,
        title: tab.title || "",
        process: "",
        context: await contextName(tab.cookieStoreId),
        tab_id: tab.id,
      };
    }

    function out(kind, surface, data, ts) {
      emit({ kind: kind, surface: surface || { kind: "page" }, data: data || {}, ts: ts / 1000 });
    }

    function add(target, fn) {
      if (!target || !target.addListener) return;
      target.addListener(fn);
      listeners.push([target, fn]);
    }

    function flushClick() {
      const pc = pendingClick;
      if (!pc) return;
      pendingClick = null;
      clearT(pc.timer);
      track(
        surfaceFor(pc.tabId, pc.tab).then(function (surface) {
          out("click", surface, pc.data, pc.ts);
        })
      );
    }

    function markNav(tabId) {
      if (pendingClick && pendingClick.tabId === tabId && now() - pendingClick.ts <= CLICK_NAV_MS) {
        pendingClick.data.nav = true;
        flushClick();
      }
    }

    function flushNav(tabId) {
      const entry = pendingNav.get(tabId);
      if (!entry) return;
      pendingNav.delete(tabId);
      clearT(entry.timer);
      track(
        surfaceFor(tabId, null).then(function (surface) {
          if (!surface) return;
          out("navigate", surface, { url: entry.url, title: surface.title, cause: entry.cause }, entry.ts);
        })
      );
    }

    function inject(tab) {
      if (!active || !tab || !HTTP.test(tab.url || "")) return;
      track(
        b.tabs
          .executeScript(tab.id, { file: "content.js" })
          .then(function () {
            return b.tabs.executeScript(tab.id, { file: "rec_content.js" });
          })
          .catch(function () {})
      );
    }

    function onCreated(tab) {
      if (!active) return;
      if (pendingClick && tab.openerTabId === pendingClick.tabId) markNav(pendingClick.tabId);
      track(
        surfaceFor(tab.id, tab).then(function (surface) {
          out("open", surface, { url: tab.url || tab.pendingUrl || "" }, now());
        })
      );
    }

    function onActivated(info) {
      if (!active) return;
      lastTabId = info.tabId;
      const ts = now();
      track(
        surfaceFor(info.tabId, null).then(function (surface) {
          if (surface) out("focus", surface, {}, ts);
        })
      );
    }

    function onCommitted(details) {
      if (!active || details.frameId !== 0) return;
      const ts = now();
      markNav(details.tabId);
      flushNav(details.tabId);
      pendingNav.set(details.tabId, {
        ts: ts,
        url: details.url,
        cause: causeOf(details),
        timer: setT(function () {
          flushNav(details.tabId);
        }, TITLE_SETTLE_MS),
      });
    }

    function onUpdated(tabId, change, tab) {
      if (!active || change.status !== "complete") return;
      flushNav(tabId);
      inject(tab);
    }

    function onDownload(item) {
      if (!active) return;
      const ts = now();
      const tabId = lastClick.tabId !== null && ts - lastClick.ts <= DOWNLOAD_TAB_MS ? lastClick.tabId : lastTabId;
      const data = { filename: basename(item.filename || item.url), url: item.url || "" };
      track(
        (tabId === null ? Promise.resolve({ kind: "page" }) : surfaceFor(tabId, null)).then(function (surface) {
          out("download", surface, data, ts);
        })
      );
    }

    function onMessage(msg, sender) {
      if (!active || !msg || !msg.dexRec || !sender || !sender.tab) return;
      const ts = now();
      const tab = sender.tab;
      if (msg.dexRec === "click") {
        flushClick();
        lastClick = { tabId: tab.id, ts: ts };
        pendingClick = {
          tabId: tab.id,
          ts: ts,
          tab: tab,
          data: {
            name: String(msg.name || ""),
            role: String(msg.role || ""),
            href: String(msg.href || ""),
            nav: false,
          },
          timer: setT(flushClick, CLICK_NAV_MS),
        };
      } else if (msg.dexRec === "keys" && msg.combo) {
        track(
          surfaceFor(tab.id, tab).then(function (surface) {
            out("keys", surface, { combo: String(msg.combo) }, ts);
          })
        );
      }
    }

    async function start() {
      if (active) return;
      active = true;
      add(b.tabs.onCreated, onCreated);
      add(b.tabs.onActivated, onActivated);
      add(b.tabs.onUpdated, onUpdated);
      add(b.webNavigation && b.webNavigation.onCommitted, onCommitted);
      add(b.downloads && b.downloads.onCreated, onDownload);
      add(b.runtime && b.runtime.onMessage, onMessage);
      try {
        const tabs = await b.tabs.query({});
        tabs.forEach(inject);
        const current = await b.tabs.query({ active: true });
        if (current.length) lastTabId = current[0].id;
      } catch (e) {
        /* no tabs to inject into */
      }
    }

    async function stop() {
      if (!active) return;
      active = false;
      listeners.forEach(function (pair) {
        pair[0].removeListener(pair[1]);
      });
      listeners = [];
      Array.from(pendingNav.keys()).forEach(flushNav);
      flushClick();
      try {
        const tabs = await b.tabs.query({});
        tabs.forEach(function (tab) {
          try {
            const sent = b.tabs.sendMessage(tab.id, { dexRecCmd: "stop" });
            if (sent && sent.catch) sent.catch(function () {});
          } catch (e) {
            /* tab without our content script */
          }
        });
      } catch (e) {
        /* nothing to tell */
      }
      await idle();
    }

    async function idle() {
      while (inflight.size) await Promise.all(Array.from(inflight));
    }

    return {
      start: start,
      stop: stop,
      idle: idle,
      isActive: function () {
        return active;
      },
    };
  }

  const api = { createRecorder: createRecorder, causeOf: causeOf, CLICK_NAV_MS: CLICK_NAV_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.DexRecorder = api;
})(typeof self !== "undefined" ? self : this);
