import test from "node:test";
import assert from "node:assert/strict";
import { checkSpec, isApproved, specHash, MAX_MCP_SERVERS } from "../packages/kernel/src/mcpPolicy.ts";

const spec = { command: "npx", args: ["-y", "some-server"], envNames: ["TOKEN", "REGION"] };

test("hash is a 64-character hex string and stable", () => {
  assert.match(specHash(spec), /^[0-9a-f]{64}$/);
  assert.equal(specHash(spec), specHash({ ...spec, args: [...spec.args] }));
});

test("hash ignores the order of env names", () => {
  assert.equal(specHash(spec), specHash({ ...spec, envNames: ["REGION", "TOKEN"] }));
});

test("hash changes when the command, an argument or an env name changes", () => {
  const base = specHash(spec);
  assert.notEqual(base, specHash({ ...spec, command: "node" }));
  assert.notEqual(base, specHash({ ...spec, args: ["-y", "other-server"] }));
  assert.notEqual(base, specHash({ ...spec, args: ["-y", "some-server", "--extra"] }));
  assert.notEqual(base, specHash({ ...spec, envNames: ["TOKEN"] }));
});

test("argument boundaries matter: ['a b'] differs from ['a','b']", () => {
  assert.notEqual(
    specHash({ command: "x", args: ["a b"], envNames: [] }),
    specHash({ command: "x", args: ["a", "b"], envNames: [] }),
  );
});

test("isApproved only accepts an exact hash match", () => {
  const h = specHash(spec);
  assert.equal(isApproved(spec, [h]), true);
  assert.equal(isApproved(spec, ["0".repeat(64)]), false);
  assert.equal(isApproved(spec, []), false);
  assert.equal(isApproved({ ...spec, args: ["-y", "evil"] }, [h]), false);
});

test("a normal spec is accepted", () => {
  assert.deepEqual(checkSpec(spec, 0), { ok: true });
  assert.deepEqual(checkSpec(spec, MAX_MCP_SERVERS - 1), { ok: true });
});

test("the server limit is 12", () => {
  assert.equal(MAX_MCP_SERVERS, 12);
  assert.deepEqual(checkSpec(spec, 3), { ok: true });
  assert.deepEqual(checkSpec(spec, 11), { ok: true });
  const r = checkSpec(spec, 12);
  assert.equal(r.ok, false);
  if (!r.ok) assert.match(r.reason, /12/);
});

test("freebuff and deepai commands are refused in any form", () => {
  for (const s of [
    { command: "freebuff", args: [], envNames: [] },
    { command: "/home/me/bin/Freebuff", args: [], envNames: [] },
    { command: "node", args: ["/opt/deepai-code/cli.js"], envNames: [] },
    { command: "npx", args: ["DeepAI-Code"], envNames: [] },
  ]) {
    const r = checkSpec(s, 0);
    assert.equal(r.ok, false, JSON.stringify(s));
  }
});

test("an empty or blank command is refused", () => {
  assert.equal(checkSpec({ command: "", args: [], envNames: [] }, 0).ok, false);
  assert.equal(checkSpec({ command: "   ", args: [], envNames: [] }, 0).ok, false);
});

test("env names must look like variable names", () => {
  assert.equal(checkSpec({ ...spec, envNames: ["GOOD_NAME", "bad name"] }, 0).ok, false);
  assert.equal(checkSpec({ ...spec, envNames: ["A=b"] }, 0).ok, false);
});
