import test from "node:test";
import assert from "node:assert/strict";

import { createRouter, parseHash, routeHash, sectionForRoute } from "../router.js";

test("parses home, section, chat and run hashes", () => {
  assert.deepEqual(parseHash("#/home"), {
    name: "home",
    section: "home",
    id: "",
    sub: "",
    query: new URLSearchParams(),
  });
  assert.equal(parseHash("#/website").name, "website");
  assert.equal(parseHash("#/daemons/operations").sub, "operations");
  assert.equal(parseHash("#/agents/mcp").sub, "mcp");
  assert.equal(parseHash("#/chat/fs-abc").id, "fs-abc");
  assert.equal(parseHash("#/runs/run-123").name, "runs");
  assert.equal(parseHash("#/customize").name, "customize");
});

test("unknown and malformed routes fall back to home", () => {
  assert.equal(parseHash("#/not-a-route").name, "home");
  assert.equal(parseHash("#/%").name, "home");
  assert.equal(parseHash("").name, "home");
  const fallback = parseHash("#/wat?q=hello");
  assert.equal(fallback.name, "home");
  assert.equal(fallback.query.get("q"), "hello");
});

test("legacy page names map into the owner sidebar", () => {
  assert.equal(sectionForRoute(parseHash("#/overview")), "home");
  assert.equal(sectionForRoute(parseHash("#/operations")), "daemons");
  assert.equal(sectionForRoute(parseHash("#/sites")), "website");
  assert.equal(sectionForRoute(parseHash("#/integrations")), "agents");
  assert.equal(sectionForRoute(parseHash("#/rewards")), "home");
  assert.equal(sectionForRoute(parseHash("#/providers")), "providers");
  assert.equal(sectionForRoute(parseHash("#/chat/fs-1")), "home");
  assert.equal(sectionForRoute(parseHash("#/customize")), "customize");
});

test("routeHash round-trips ids and queries", () => {
  const route = { name: "runs", id: "run-9", query: { after: 3 } };
  assert.equal(routeHash(route), "#/runs/run-9?after=3");
  assert.equal(routeHash({ name: "chat", id: "fs-1" }), "#/chat/fs-1");
  assert.equal(routeHash({ name: "chat" }), "#/chat");
  assert.equal(parseHash("#/chat").name, "chat");
  assert.equal(routeHash({ name: "runs" }), "#/runs");
});

test("router starts, responds to hash changes, and stops cleanly", () => {
  const listeners = new Map();
  const win = {
    location: { hash: "#/home" },
    addEventListener(type, callback) {
      listeners.set(type, callback);
    },
    removeEventListener(type) {
      listeners.delete(type);
    },
  };
  const seen = [];
  const router = createRouter(win);
  router.start((route) => seen.push(route.name));
  assert.deepEqual(seen, ["home"]);
  win.location.hash = "#/daemons";
  listeners.get("hashchange")();
  assert.deepEqual(seen, ["home", "daemons"]);
  router.stop();
  assert.equal(listeners.has("hashchange"), false);
  win.location.hash = "#/sites";
  assert.deepEqual(seen, ["home", "daemons"]);
});
