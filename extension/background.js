(async function () {
  "use strict";
  let cfg;
  try {
    const res = await fetch(browser.runtime.getURL("config.json"));
    cfg = await res.json();
  } catch (e) {
    console.error("dex: extension/config.json missing; run `dex extension build`", e);
    return;
  }
  const handler = DexHandler.createHandler(browser);
  DexConnect.connectBridge({
    url: "ws://127.0.0.1:" + cfg.port,
    token: cfg.token,
    handler: handler,
    WebSocketImpl: WebSocket,
    onStatus: function (s) {
      console.log("dex bridge:", s);
    },
  });
})();
