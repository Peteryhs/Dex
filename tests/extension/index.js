// Lets `node --test tests/extension/` work on Node 22+, where a directory is resolved as a module.
import("./handler.test.mjs");
import("./recorder.test.mjs");
