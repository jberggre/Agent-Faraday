import test from "node:test";
import assert from "node:assert/strict";

import { parseHash } from "../router.js";
import { renderPlugins } from "../views/plugins.js";
import { renderSettings } from "../views/settings.js";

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

const settings = {
  at: "2026-11-24T12:00:00+00:00",
  values: { "worker.max_gpu_c": 78, "offload.enabled": true, "offload.chain": ["gemini", "qwen"] },
  secrets: ["offload.secrets_file"],
  raw: "worker:\n  max_gpu_c: 78\nsecrets_file: \"<redacted>\"\n",
  sections: [
    {
      id: "daemons",
      title: "Daemons",
      fields: [
        { path: "worker.max_gpu_c", label: "GPU ceiling", type: "integer", value: 78, min: 0, max: 100 },
        { path: "offload.enabled", label: "Offload enabled", type: "boolean", value: true },
      ],
    },
  ],
};

const revisions = { revisions: [{ id: "rev-1", section: "config", created_at: "2026-11-24T12:00:00+00:00", applied: true }] };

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

test("settings render schema controls, a read-only raw view and revisions", () => {
  const html = renderSettings({ settings, revisions, preferences: { wallpaper: "off" } });
  assert.match(html, /GPU ceiling/);
  assert.match(html, /data-setting-path="worker.max_gpu_c"/);
  assert.match(html, /data-setting-path="offload.enabled"/);
  assert.match(html, /Preview changes/);
  assert.match(html, /Read-only config.yaml/);
  assert.match(html, /offload.secrets_file/);
  assert.match(html, /rev-1/);
  assert.match(html, /REVERT SETTINGS/);
  assert.doesNotMatch(html, /do-not-leak/);
});

test("settings and plugin failures are explicit", () => {
  assert.match(renderPlugins({ error: "registry unavailable" }), /registry unavailable/);
  assert.match(renderPlugins({ loading: true }), /Reading the plugin registry/);
  assert.match(renderSettings({ error: "settings unavailable" }), /settings unavailable/);
  assert.match(renderSettings({ loading: true }), /Reading settings/);
  const preview = renderSettings({
    settings,
    preview: {
      preview_id: "p1",
      confirm: "APPLY SETTINGS",
      changes: [{ path: "worker.max_gpu_c", old: 78, new: 70 }],
      diff: "-  max_gpu_c: 78\n+  max_gpu_c: 70",
      warnings: [],
    },
  });
  assert.match(preview, /fw-settings-apply/);
  assert.match(preview, /APPLY SETTINGS/);
  assert.match(preview, /max_gpu_c: 70/);
});
