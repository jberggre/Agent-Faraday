import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { acceptWindowInput, defaultWrappedApps } from "../packages/kernel/src/wrappedApps.ts";

const ROOT = resolve(import.meta.dirname, "..");

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "node_modules" ? [] : sourceFiles(full);
    return entry.name.endsWith(".ts") || entry.name.endsWith(".tsx") ? [full] : [];
  });
}

test("faraday-sourced input is refused for every wrapped app id in the catalog", () => {
  const ids = defaultWrappedApps().map((app) => app.id);
  assert.ok(ids.includes("freebuff"), "freebuff is in the catalog");
  assert.ok(ids.includes("deepai-code"), "deepai-code is in the catalog");
  for (const id of ids) {
    assert.equal(acceptWindowInput("faraday", id, "x"), false, `faraday input refused for ${id}`);
    assert.equal(acceptWindowInput("owner-browser", id, "x"), true, `owner-browser input accepted for ${id}`);
  }
});

test("only the owner-browser source is accepted; any other source string is refused", () => {
  for (const source of ["", "owner", "Owner-Browser", "faraday", "agent", "subagent", "system"]) {
    assert.equal(acceptWindowInput(source, "freebuff", "x"), false, `source ${JSON.stringify(source)} refused`);
  }
});

test("no kernel or daemon module other than the one defining acceptWindowInput writes to a window", () => {
  const scanned = [
    ...sourceFiles(join(ROOT, "packages", "kernel", "src")),
    ...sourceFiles(join(ROOT, "apps", "daemon", "src")),
    ...sourceFiles(join(ROOT, "apps", "sys", "src")),
  ];
  const writers = scanned
    .filter((file) => /stdin\.write\(/.test(readFileSync(file, "utf8")))
    .map((file) => relative(ROOT, file))
    .sort();
  const definers = scanned
    .filter((file) => /export function acceptWindowInput\b/.test(readFileSync(file, "utf8")))
    .map((file) => relative(ROOT, file));
  assert.deepEqual(definers, ["packages/kernel/src/wrappedApps.ts"], "acceptWindowInput is defined in exactly one file");
  // Approved stdin writers besides acceptWindowInput:
  // - apps/sys/src/mcpProcess.ts: MCP child JSON-RPC stdin, after checkSpec.
  // - packages/kernel/src/acp/nodeSpawner.ts: ACP child JSON-RPC stdin, only after getVerifiedAcpCommand, Cloud Fence, and askPermission.
  assert.deepEqual(
    writers,
    ["apps/sys/src/mcpProcess.ts", "packages/kernel/src/acp/nodeSpawner.ts", ...definers].sort(),
    "stdin writes happen only in acceptWindowInput's file and the approved MCP/ACP process modules",
  );
});
