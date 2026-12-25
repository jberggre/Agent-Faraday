import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ConfigStore } from "../packages/kernel/src/config.ts";
import { FREE_PROVIDERS, addProvider } from "../packages/kernel/src/secrets/providerCatalog.ts";

function tempConfig(): { dir: string; config: ConfigStore } {
  const dir = mkdtempSync(join(tmpdir(), "provider-catalog-"));
  return { dir, config: new ConfigStore(dir) };
}

test("catalog ids are unique", () => {
  const ids = FREE_PROVIDERS.map((p) => p.id);
  assert.equal(new Set(ids).size, ids.length);
});

test("every key entry has a signup URL and a card note", () => {
  for (const entry of FREE_PROVIDERS.filter((p) => p.auth === "key")) {
    assert.match(entry.signup, /^https:\/\//, entry.id);
    assert.ok(entry.cardNote.length > 0, entry.id);
  }
});

test("hand-use-only entries are never added", () => {
  const { dir, config } = tempConfig();
  try {
    for (const entry of FREE_PROVIDERS.filter((p) => p.handUseOnly)) {
      assert.throws(() => addProvider(config, entry, { model: "x" }), entry.id);
    }
    assert.ok(!config.config.models.providers.some((p) => p.id === "freebuff" || p.id === "deepai-code"));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("CLI-login entries are never added as API providers", () => {
  const { dir, config } = tempConfig();
  try {
    for (const entry of FREE_PROVIDERS.filter((p) => p.auth === "cli-login")) {
      assert.throws(() => addProvider(config, entry, { model: "x" }), entry.id);
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("cloudflare without an account id throws", () => {
  const { dir, config } = tempConfig();
  try {
    const entry = FREE_PROVIDERS.find((p) => p.id === "cloudflare");
    assert.ok(entry);
    assert.throws(() => addProvider(config, entry, {}), /account/i);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("adding the same provider twice replaces it", () => {
  const { dir, config } = tempConfig();
  try {
    const entry = FREE_PROVIDERS.find((p) => p.id === "groq");
    assert.ok(entry);
    addProvider(config, entry, {});
    addProvider(config, entry, {});
    assert.equal(config.config.models.providers.filter((p) => p.id === "groq").length, 1);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("an added provider keeps its secret id and private flag after reload", () => {
  const { dir, config } = tempConfig();
  try {
    const entry = FREE_PROVIDERS.find((p) => p.id === "groq");
    assert.ok(entry);
    addProvider(config, entry, {});
    const reloaded = new ConfigStore(dir);
    reloaded.load();
    const saved = reloaded.config.models.providers.find((p) => p.id === "groq");
    assert.equal(saved?.secretId, "groq");
    assert.equal(saved?.private, false);
    assert.equal(saved?.baseUrl, "https://api.groq.com/openai/v1");
    assert.ok(!JSON.stringify(saved).includes("gsk_"));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("openrouter needs a model because no free default is confirmed", () => {
  const { dir, config } = tempConfig();
  try {
    const entry = FREE_PROVIDERS.find((p) => p.id === "openrouter");
    assert.ok(entry);
    assert.throws(() => addProvider(config, entry, {}), /model/i);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
