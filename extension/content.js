(function (root) {
  "use strict";

  const MAX_NODES = 500;
  const MAX_CANDIDATES = 5000;
  const MAX_NAME = 200;
  const INTERACTIVE =
    "a[href], button, input, select, textarea, summary, " +
    "[role=button], [role=link], [role=tab], [role=menuitem], [role=option], " +
    "[role=checkbox], [role=radio], [role=switch], [onclick], [tabindex]";

  function clean(text) {
    return String(text || "").replace(/\s+/g, " ").trim().slice(0, MAX_NAME);
  }

  function roleOf(el) {
    const explicit = el.getAttribute("role");
    if (explicit) return explicit;
    const tag = String(el.tagName || "").toLowerCase();
    if (tag === "a") return "link";
    if (tag === "button" || tag === "summary") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      const type = String(el.getAttribute("type") || "text").toLowerCase();
      if (type === "checkbox" || type === "radio") return type;
      if (type === "button" || type === "submit" || type === "reset") return "button";
      return "textbox";
    }
    return "generic";
  }

  function labelledBy(el) {
    const ids = el.getAttribute("aria-labelledby");
    if (!ids) return "";
    const rootNode = el.getRootNode ? el.getRootNode() : null;
    const parts = [];
    ids.split(/\s+/).forEach(function (id) {
      const ref = rootNode && rootNode.getElementById ? rootNode.getElementById(id) : null;
      if (ref) parts.push(ref.textContent);
    });
    return clean(parts.join(" "));
  }

  // Text of a node including open shadow roots and slotted content, capped at MAX_NAME chars.
  function composedText(node, out) {
    if (out.len >= MAX_NAME) return;
    if (node.nodeType === 3) {
      const t = clean(node.data);
      if (t) { out.parts.push(t); out.len += t.length + 1; }
      return;
    }
    const tag = String(node.tagName || "").toLowerCase();
    let kids = node.childNodes || node.children || [];
    if (node.shadowRoot) {
      kids = node.shadowRoot.childNodes || node.shadowRoot.children || [];
    } else if (tag === "slot" && typeof node.assignedNodes === "function") {
      const assigned = node.assignedNodes({ flatten: true });
      if (assigned && assigned.length) kids = assigned;
    }
    if (!kids.length) {
      if (node.nodeType !== 1 || tag !== "slot") {
        const t = clean(node.textContent);
        if (t) { out.parts.push(t); out.len += t.length + 1; }
      }
      return;
    }
    for (let i = 0; i < kids.length && out.len < MAX_NAME; i++) composedText(kids[i], out);
  }

  function deepText(el) {
    const out = { parts: [], len: 0 };
    composedText(el, out);
    return clean(out.parts.join(" "));
  }

  function nameOf(el) {
    const fromAttr = function (n) {
      return clean(el.getAttribute(n));
    };
    let name = fromAttr("aria-label");
    if (name) return name;
    name = labelledBy(el);
    if (name) return name;
    // Editable content is never an accessible label for a click.
    const tag = String(el.tagName || "").toLowerCase();
    if (tag === "textarea" || el.isContentEditable || (tag === "input" &&
        !["button", "submit", "reset"].includes(String(el.getAttribute("type")).toLowerCase()))) {
      const labels = el.labels ? Array.from(el.labels, label => label.textContent) : [];
      return clean(labels.join(" ")) || fromAttr("title") || fromAttr("placeholder");
    }
    name = clean(el.textContent);
    if (name) return name;
    name = deepText(el);
    if (name) return name;
    name = fromAttr("title");
    if (name) return name;
    name = fromAttr("alt");
    if (name) return name;
    const img = el.querySelector ? el.querySelector("img[alt]") : null;
    if (img) {
      name = clean(img.getAttribute("alt"));
      if (name) return name;
    }
    name = tag === "input" ? clean(el.value) || fromAttr("value") : "";
    if (name) return name;
    return fromAttr("placeholder");
  }

  function createDex(win) {
    const nodes = new Map();

    function visible(el) {
      if (el.matches(":disabled") || el.getAttribute("aria-disabled") === "true") return null;
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width <= 0 || rect.height <= 0) return null;
      if (win.getComputedStyle) {
        const style = win.getComputedStyle(el);
        if (style && (style.visibility === "hidden" || style.display === "none")) return null;
      }
      return rect;
    }

    function collect(rootNode, out) {
      if (out.length >= MAX_CANDIDATES) return;
      const all = rootNode.querySelectorAll("*");
      for (let i = 0; i < all.length && out.length < MAX_CANDIDATES; i++) {
        const el = all[i];
        if (el.shadowRoot) collect(el.shadowRoot, out);
        if (el.matches(INTERACTIVE)) {
          if (el.matches("[tabindex]") && !el.matches("a[href], button, input, select, textarea, summary, [role], [onclick]")) {
            if (Number(el.getAttribute("tabindex")) < 0) continue;
          }
          out.push(el);
        }
      }
    }

    // Limit both work and output; do not read editable or hidden content.
    function contextOf(el, cache) {
      const container = el.closest && el.closest("tr, li, article, [role=row], [role=listitem], [role=article]");
      if (!container) return "";
      if (cache && cache.has(container)) return cache.get(container);
      const stack = [container], parts = [];
      let visited = 0, length = 0;
      while (stack.length && visited++ < 200 && length < MAX_NAME) {
        const node = stack.pop();
        if (node.nodeType === 3) {
          const part = clean(node.data);
          if (part) { parts.push(part); length += part.length + 1; }
          continue;
        }
        if (node.nodeType !== 1) continue;
        const tag = String(node.tagName || "").toLowerCase();
        if (["input", "textarea", "select", "script", "style"].includes(tag) ||
            node.isContentEditable || node.getAttribute("aria-hidden") === "true" ||
            node.hasAttribute("hidden")) continue;
        const style = win.getComputedStyle && win.getComputedStyle(node);
        if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) continue;
        const children = node.childNodes || [];
        for (let i = Math.min(children.length, 200) - 1; i >= 0; i--) stack.push(children[i]);
      }
      const result = clean(parts.join(" "));
      if (cache) cache.set(container, result);
      return result;
    }

    function snapshot(withContext = false) {
      const found = [];
      collect(win.document, found);
      const vh = win.innerHeight || 0;
      const vw = win.innerWidth || 0;
      const rows = [];
      found.forEach(function (el, index) {
        const rect = visible(el);
        if (!rect) return;
        const name = nameOf(el);
        if (!name) return;
        const inViewport = rect.bottom > 0 && rect.right > 0 && rect.top < vh && rect.left < vw;
        rows.push({ el: el, name: name, inViewport: inViewport, index: index });
      });
      rows.sort(function (a, b) {
        if (a.inViewport !== b.inViewport) return a.inViewport ? -1 : 1;
        return a.index - b.index;
      });
      const contextCache = withContext ? new Map() : null;
      nodes.clear();
      const out = rows.slice(0, MAX_NODES).map(function (row, i) {
        const id = "n" + (i + 1);
        const context = withContext && row.inViewport ? contextOf(row.el, contextCache) : "";
        nodes.set(id, { el: row.el, name: row.name, role: roleOf(row.el), href: row.el.getAttribute("href"),
          context: context, inViewport: row.inViewport });
        return {
          id: id,
          role: roleOf(row.el),
          name: row.name,
          ...(context ? { context } : {}),
          tag: String(row.el.tagName || "").toLowerCase(),
          href: row.el.getAttribute("href") || "",
          inViewport: row.inViewport,
        };
      });
      return { url: win.location ? String(win.location.href) : "", title: win.document.title || "", nodes: out };
    }

    function click(id) {
      const saved = nodes.get(String(id));
      const el = saved && saved.el;
      if (!el || el.isConnected === false || !visible(el) || nameOf(el) !== saved.name ||
          roleOf(el) !== saved.role || el.getAttribute("href") !== saved.href ||
          (saved.context && contextOf(el) !== saved.context)) {
        return { ok: false, error: "stale_node" };
      }
      if (saved.context) {
        // Reject when repeated controls appeared, disappeared, or changed since ranking.
        const current = [];
        collect(win.document, current);
        const previous = new Map();
        for (const item of nodes.values()) {
          if (item.name === saved.name && item.inViewport) previous.set(item.el, item.context);
        }
        const seen = new Map();
        const changed = current.some(candidate => {
          if (nameOf(candidate) !== saved.name) return false;
          const rect = visible(candidate);
          if (!rect || rect.bottom <= 0 || rect.right <= 0 ||
              rect.top >= win.innerHeight || rect.left >= win.innerWidth) return false;
          const old = previous.get(candidate);
          previous.delete(candidate);
          return old !== contextOf(candidate, seen);
        });
        if (changed || previous.size) {
          return { ok: false, error: "stale_node" };
        }
      }
      if (el.scrollIntoView) el.scrollIntoView({ block: "center", inline: "center" });
      el.click();
      return { ok: true };
    }

    return { nodes: nodes, snapshot: snapshot, click: click };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      createDex: createDex, nameOf: nameOf, roleOf: roleOf, INTERACTIVE: INTERACTIVE, MAX_NODES: MAX_NODES,
    };
  } else {
    root.__dexHelpers = { nameOf: nameOf, roleOf: roleOf, INTERACTIVE: INTERACTIVE };
    if (!root.__dex) root.__dex = createDex(root);
  }
})(typeof window !== "undefined" ? window : globalThis);
