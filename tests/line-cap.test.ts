import test from "node:test";
import assert from "node:assert/strict";
import { countLines, evaluateCaps, DEFAULT_CAP, RATCHET_CAPS } from "../scripts/lib/lineCaps.ts";

test("countLines counts newlines, like wc -l", () => {
  assert.equal(countLines(""), 0);
  assert.equal(countLines("a\n"), 1);
  assert.equal(countLines("a\nb\n"), 2);
  assert.equal(countLines("a\nb"), 1);
});

test("a file at the default cap passes, one line over fails", () => {
  assert.deepEqual(evaluateCaps([{ path: "packages/x/src/a.ts", lines: DEFAULT_CAP }]), []);
  const v = evaluateCaps([{ path: "packages/x/src/a.ts", lines: DEFAULT_CAP + 1 }]);
  assert.deepEqual(v, [{ path: "packages/x/src/a.ts", lines: DEFAULT_CAP + 1, cap: DEFAULT_CAP }]);
});

test("a non-ratchet file at 2500 lines is a violation", () => {
  const v = evaluateCaps([{ path: "apps/web/src/Big.tsx", lines: 2500 }]);
  assert.equal(v.length, 1);
  assert.equal(v[0].cap, DEFAULT_CAP);
});

test("ratchet: service.ts passes at its recorded cap and fails one line over", () => {
  const path = "packages/kernel/src/service.ts";
  const cap = RATCHET_CAPS[path];
  assert.equal(cap, 800);
  assert.deepEqual(evaluateCaps([{ path, lines: cap }]), []);
  assert.deepEqual(evaluateCaps([{ path, lines: cap + 1 }]), [{ path, lines: cap + 1, cap }]);
});

test("ratchet caps are explicit tables: a custom table overrides the default", () => {
  const caps = { "a.ts": 100 };
  assert.equal(evaluateCaps([{ path: "a.ts", lines: 101 }], caps).length, 1);
  assert.equal(evaluateCaps([{ path: "b.ts", lines: 101 }], caps).length, 0);
});
