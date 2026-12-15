(function (root) {
  "use strict";

  function errorPayload(err) {
    return { code: (err && err.code) || "internal", message: String((err && err.message) || err) };
  }

  // Connects to the Dex bridge, sends the hello frame, dispatches requests to handler.handle
  // and reconnects with backoff (minDelay -> maxDelay). No keepalive timers.
  function connectBridge(opts) {
    const WS = opts.WebSocketImpl;
    const setT = opts.setTimeoutImpl || setTimeout;
    const minDelay = opts.minDelay || 1000;
    const maxDelay = opts.maxDelay || 10000;
    const onStatus = opts.onStatus || function () {};
    let delay = minDelay;
    let ws = null;
    let closed = false;

    function open() {
      if (closed) return;
      ws = new WS(opts.url);
      const mine = ws;
      mine.onopen = function () {
        mine.send(JSON.stringify({ type: "hello", role: "extension", token: opts.token }));
      };
      mine.onmessage = async function (ev) {
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch (e) {
          return;
        }
        if (msg.type === "hello_ok") {
          delay = minDelay;
          onStatus("connected");
          return;
        }
        if (msg.id === undefined || !msg.method) return;
        let reply;
        try {
          reply = { id: msg.id, result: await opts.handler.handle(msg.method, msg.params || {}) };
        } catch (err) {
          reply = { id: msg.id, error: errorPayload(err) };
        }
        try {
          mine.send(JSON.stringify(reply));
        } catch (e) {
          /* socket went away mid-request */
        }
      };
      mine.onerror = function () {};
      mine.onclose = function () {
        if (ws === mine) ws = null;
        onStatus("disconnected");
        if (!closed) {
          setT(open, delay);
          delay = Math.min(delay * 2, maxDelay);
        }
      };
    }

    open();
    return {
      sendEvent: function (event, data) {
        if (!ws || ws.readyState !== 1) return false;
        try {
          ws.send(JSON.stringify({ type: "event", event: event, data: data }));
          return true;
        } catch (e) {
          return false;
        }
      },
      close: function () {
        closed = true;
        if (ws) ws.close();
      },
    };
  }

  const api = { connectBridge: connectBridge };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.DexConnect = api;
})(typeof self !== "undefined" ? self : this);
