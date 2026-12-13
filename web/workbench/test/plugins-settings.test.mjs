import test from "node:test";
import assert from "node:assert/strict";

import { parseHash } from "../router.js";
import { renderPlugins } from "../views/plugins.js";

const plugins = {
  at: "2026-11-24T12:00:00+00:00",
  plugins: [
    {
      id: "sample-tools",
      name: "Sample tools",
      version: "1.0.0",
      kind: "mcp",
      enabled: false,
      healthy: true,
      entrypoint: "server.py",
      path: "/home/owner/.faraday/plugins/sample-tools",
      permissions: ["mcp:read"],
      env_names: ["SAMPLE_TOKEN"],
      manifest: { id: "sample-tools", env: { SAMPLE_TOKEN: "<redacted>" } },
    },
  ],
};

test("plugins show disabled installs, permissions and redacted env names", () => {
  const html = renderPlugins({ plugins, selected: "sample-tools" });
  assert.match(html, /sample-tools/);
  assert.match(html, /disabled/);
  assert.match(html, /mcp:read/);
  assert.match(html, /SAMPLE_TOKEN/);
  assert.match(html, /fw-plugin-install-form/);
  assert.match(html, /Remove to trash/);
  assert.doesNotMatch(html, /do-not-leak/);
  assert.equal(parseHash("#/agents/plugins").sub, "plugins");
});

test("plugin failures and loading are explicit", () => {
  assert.match(renderPlugins({ error: "registry unavailable" }), /registry unavailable/);
  assert.match(renderPlugins({ loading: true }), /Reading the plugin registry/);
});
