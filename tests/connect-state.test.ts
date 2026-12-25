import test from "node:test";
import assert from "node:assert/strict";
import { getConnector } from "../packages/kernel/src/connect/catalog.ts";
import { connectionState, nextStep } from "../packages/kernel/src/connect/state.ts";
import type { ConnectorEntry } from "../packages/kernel/src/connect/catalog.ts";

const found = { id: "claude", found: true, path: "/usr/bin/claude" };
const missing = { id: "claude", found: false, path: null };
const claudeEntry = () => getConnector("claude") as ConnectorEntry;

test("not installed when the binary was not found", () => {
  assert.equal(connectionState(claudeEntry(), missing, null), "not_installed");
});

test("not installed when there is no detection result at all", () => {
  assert.equal(connectionState(claudeEntry(), undefined, null), "not_installed");
});

test("not installed even when an old proof passed, if the binary is gone", () => {
  assert.equal(connectionState(claudeEntry(), missing, { passed: true, at: 1 }), "not_installed");
});

test("installed when found and never proven", () => {
  assert.equal(connectionState(claudeEntry(), found, null), "installed");
});

test("needs_login when found and the proof failed", () => {
  assert.equal(connectionState(claudeEntry(), found, { passed: false, at: 1 }), "needs_login");
});

test("connected when found and the proof passed", () => {
  assert.equal(connectionState(claudeEntry(), found, { passed: true, at: 1 }), "connected");
});

test("nextStep for not_installed points at the install recipe in plain words", () => {
  const text = nextStep(claudeEntry(), missing, null);
  assert.ok(text.length > 0 && text.length <= 160, text);
  assert.ok(/install/i.test(text), text);
});

test("nextStep for installed asks the owner to run the check", () => {
  const text = nextStep(claudeEntry(), found, null);
  assert.ok(/check/i.test(text), text);
});

test("nextStep for needs_login names the first login step", () => {
  const text = nextStep(claudeEntry(), found, { passed: false, at: 1 });
  assert.ok(/log in|sign in/i.test(text) || text.includes(claudeEntry().loginSteps[0]), text);
});

test("nextStep for connected says nothing else is needed", () => {
  const text = nextStep(claudeEntry(), found, { passed: true, at: 1 });
  assert.ok(/ready|connected|nothing/i.test(text), text);
});

test("every nextStep is one plain sentence with no code noise", () => {
  const entries = ["claude", "freebuff", "deepai-code"].map((id) => getConnector(id) as ConnectorEntry);
  const cases = [
    [missing, null],
    [found, null],
    [found, { passed: false, at: 1 }],
    [found, { passed: true, at: 1 }],
  ] as const;
  for (const entry of entries) {
    for (const [detected, proof] of cases) {
      const text = nextStep(entry, detected, proof);
      assert.ok(text.length > 0 && text.length <= 160, `${entry.id}: ${text}`);
      assert.doesNotMatch(text, /undefined|null|\[object|[{}]|TODO/, `${entry.id}: ${text}`);
    }
  }
});

test("for user-operated windows, nextStep addresses the owner as you", () => {
  const freebuff = getConnector("freebuff") as ConnectorEntry;
  const text = nextStep(freebuff, { id: "freebuff", found: true, path: "/x/freebuff" }, null);
  assert.match(text, /\byou\b/i, text);
});
