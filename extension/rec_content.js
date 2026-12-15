(function (root) {
  "use strict";

  // Workflow recording, page side. Captures clicks on interactive elements (named exactly like
  // the snapshot names them) and keyboard SHORTCUTS only. It never reads what is typed: no
  // printable key, no input value, nothing at all from a password field.
  const MODIFIER_KEYS = { Control: 1, Alt: 1, Shift: 1, Meta: 1, AltGraph: 1, OS: 1 };
  const NAMED = {
    Enter: "enter", Escape: "esc", Tab: "tab", Backspace: "backspace", Delete: "delete",
    Insert: "insert", Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown",
    ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down", " ": "space",
  };
  const BARE_OK = /^(enter|esc|tab|f([1-9]|1\d|2[0-4]))$/;
  const TEXT_FIELD = /^(input|textarea|select)$/;
  const BUTTON_INPUT = /^(button|submit|reset|image)$/;

  function tagOf(el) {
    return String((el && el.tagName) || "").toLowerCase();
  }

  function inputType(el) {
    return String((el.getAttribute && el.getAttribute("type")) || "text").toLowerCase();
  }

  function isPassword(el) {
    return tagOf(el) === "input" && inputType(el) === "password";
  }

  function normalizeKey(e) {
    let key = NAMED[e.key];
    if (!key) {
      const k = String(e.key || "");
      if (/^F([1-9]|1\d|2[0-4])$/.test(k)) key = k.toLowerCase();
      else if (k.length === 1) key = k.toLowerCase();
      else return null;
    }
    return key;
  }

  // Combos that are shortcuts: Ctrl/Alt/Meta + a non-modifier key, or a bare Enter/Escape/Tab/F-key.
  function comboOf(e) {
    if (MODIFIER_KEYS[e.key]) return null;
    if (typeof e.getModifierState === "function" && e.getModifierState("AltGraph")) return null;
    const key = normalizeKey(e);
    if (!key) return null;
    const shortcut = e.ctrlKey || e.altKey || e.metaKey;
    if (!shortcut && !BARE_OK.test(key)) return null;
    const mods = [];
    if (e.ctrlKey) mods.push("ctrl");
    if (e.altKey) mods.push("alt");
    if (e.shiftKey) mods.push("shift");
    if (e.metaKey) mods.push("win");
    return mods.concat([key]).join("+");
  }

  function createRecContent(win, helpers, send) {
    let enabled = false;

    function safeName(el) {
      const tag = tagOf(el);
      const editable = TEXT_FIELD.test(tag) && !(tag === "input" && BUTTON_INPUT.test(inputType(el)));
      if (!editable && !(el.isContentEditable === true)) return helpers.nameOf(el);
      // labels only: never the value or text the user typed
      const get = function (n) {
        return String((el.getAttribute && el.getAttribute(n)) || "").replace(/\s+/g, " ").trim();
      };
      return get("aria-label") || get("title") || get("placeholder") || "";
    }

    function interactiveIn(path) {
      for (let i = 0; i < path.length; i++) {
        const el = path[i];
        if (el && typeof el.matches === "function" && el.matches(helpers.INTERACTIVE)) return el;
      }
      return null;
    }

    function onClick(e) {
      const path = typeof e.composedPath === "function" ? e.composedPath() : [];
      const el = interactiveIn(path.length ? path : [e.target]);
      if (!el || isPassword(el)) return;
      send({
        dexRec: "click",
        name: safeName(el),
        role: helpers.roleOf(el),
        href: (el.getAttribute && el.getAttribute("href")) || "",
      });
    }

    function onKey(e) {
      const target = (typeof e.composedPath === "function" && e.composedPath()[0]) || e.target;
      if (isPassword(target)) return;
      const combo = comboOf(e);
      if (combo) send({ dexRec: "keys", combo: combo });
    }

    function enable() {
      if (enabled) return;
      enabled = true;
      win.addEventListener("click", onClick, true);
      win.addEventListener("keydown", onKey, true);
    }

    function disable() {
      if (!enabled) return;
      enabled = false;
      win.removeEventListener("click", onClick, true);
      win.removeEventListener("keydown", onKey, true);
    }

    return { enable: enable, disable: disable, isEnabled: function () { return enabled; } };
  }

  const api = { createRecContent: createRecContent, comboOf: comboOf };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else if (root.__dexHelpers) {
    if (root.__dexRec) {
      root.__dexRec.enable();
    } else {
      root.__dexRec = createRecContent(root, root.__dexHelpers, function (msg) {
        try {
          browser.runtime.sendMessage(msg);
        } catch (e) {
          /* extension reloaded */
        }
      });
      root.__dexRec.enable();
      browser.runtime.onMessage.addListener(function (msg) {
        if (msg && msg.dexRecCmd === "stop" && root.__dexRec) root.__dexRec.disable();
      });
    }
  }
})(typeof window !== "undefined" ? window : globalThis);
