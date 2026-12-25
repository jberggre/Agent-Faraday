import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, readdirSync, statSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { SecretStore } from "../packages/kernel/src/secrets/secretStore.ts";

function tempDir(): string {
  return mkdtempSync(join(tmpdir(), "secret-store-"));
}

test("set then get returns the stored value", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    store.set("groq", "gsk_example_value_123");
    assert.equal(store.get("groq"), "gsk_example_value_123");
    assert.equal(store.has("groq"), true);
    assert.equal(store.get("missing"), null);
    assert.equal(store.has("missing"), false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a value with a trailing newline and quotes is stored clean", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    store.set("groq", '  "gsk_example_value_123"\n');
    assert.equal(store.get("groq"), "gsk_example_value_123");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("the secrets file is written with mode 0600", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    store.set("groq", "gsk_example_value_123");
    const mode = statSync(join(dir, "secrets.json")).mode & 0o777;
    assert.equal(mode, 0o600);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("ids() lists ids but never values", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    store.set("groq", "gsk_example_value_123");
    store.set("sambanova", "sn_example_value_456");
    const ids = store.ids();
    assert.deepEqual([...ids].sort(), ["groq", "sambanova"]);
    assert.ok(!JSON.stringify(ids).includes("example_value"));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("delete removes the value", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    store.set("groq", "gsk_example_value_123");
    store.delete("groq");
    assert.equal(store.get("groq"), null);
    assert.equal(store.has("groq"), false);
    assert.deepEqual(store.ids(), []);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a second instance on the same folder reads the saved value", () => {
  const dir = tempDir();
  try {
    new SecretStore(dir).set("groq", "gsk_example_value_123");
    assert.equal(new SecretStore(dir).get("groq"), "gsk_example_value_123");
    assert.ok(readFileSync(join(dir, "secrets.json"), "utf8").includes("gsk_example_value_123"));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("an empty value is rejected", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    assert.throws(() => store.set("groq", "   \n"), /empty/i);
    assert.equal(store.has("groq"), false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a value over 4 KB is rejected", () => {
  const dir = tempDir();
  try {
    const store = new SecretStore(dir);
    assert.throws(() => store.set("groq", "x".repeat(4097)), /4 KB/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a corrupt secrets file is treated as empty and kept renamed", () => {
  const dir = tempDir();
  try {
    const bad = '{"groq": "gsk_example_value_123"';
    writeFileSync(join(dir, "secrets.json"), bad);
    const store = new SecretStore(dir);
    assert.doesNotThrow(() => store.get("groq"));
    assert.equal(store.get("groq"), null);
    assert.deepEqual(store.ids(), []);
    const kept = readdirSync(dir).filter((name) => /^secrets\.json\.corrupt-\d+$/.test(name));
    assert.equal(kept.length, 1);
    assert.equal(readFileSync(join(dir, kept[0]), "utf8"), bad);
    store.set("sambanova", "sn_example_value_456");
    assert.equal(new SecretStore(dir).get("sambanova"), "sn_example_value_456");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("an empty secrets file is treated as empty and kept renamed", () => {
  const dir = tempDir();
  try {
    writeFileSync(join(dir, "secrets.json"), "");
    const store = new SecretStore(dir);
    assert.deepEqual(store.ids(), []);
    const kept = readdirSync(dir).filter((name) => /^secrets\.json\.corrupt-\d+$/.test(name));
    assert.equal(kept.length, 1);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
