import test from "node:test";
import assert from "node:assert/strict";
import { scanPlaceholders } from "../packages/kernel/src/placeholderScan.ts";

test("clean code has no findings", () => {
  assert.deepEqual(scanPlaceholders("export const a = 1;\n", "a.ts"), []);
});

test("a comment saying 'for now' is a placeholder, with its line number", () => {
  const f = scanPlaceholders("const a = 1;\n// for now just return zero\nexport const b = 0;\n", "a.ts");
  assert.equal(f.length, 1);
  assert.equal(f[0].line, 2);
  assert.equal(f[0].rule, "placeholder-phrase");
  assert.equal(f[0].path, "a.ts");
});

test("the phrases placeholder, not implemented yet and stub are found, case-insensitively", () => {
  const src = "// PLACEHOLDER value\n// Not Implemented Yet\n// this is a stub\n";
  assert.deepEqual(scanPlaceholders(src, "a.ts").map((x) => x.line), [1, 2, 3]);
});

test("throwing not implemented is a placeholder body", () => {
  const f = scanPlaceholders("export function f() {\n  throw new Error('not implemented');\n}\n", "a.ts");
  assert.equal(f.length, 1);
  assert.equal(f[0].rule, "not-implemented-throw");
  assert.equal(f[0].line, 2);
});

test("a TODO that says implement is a placeholder, a plain TODO note is not", () => {
  assert.equal(scanPlaceholders("// TODO: implement this\n", "a.ts").length, 1);
  assert.equal(scanPlaceholders("// TODO(owner): rename later\n", "a.ts").length, 0);
});

test("a test that cannot fail is flagged in test files only", () => {
  const body = "import test from 'node:test';\nimport assert from 'node:assert/strict';\ntest('x', () => { assert.ok(true); });\n";
  const inTest = scanPlaceholders(body, "tests/a.test.ts");
  assert.equal(inTest.length, 1);
  assert.equal(inTest[0].rule, "test-cannot-fail");
  assert.equal(scanPlaceholders(body, "src/a.ts").length, 0);
});

test("assert.equal(1, 1) and expect(true).toBe(true) cannot fail either", () => {
  const a = scanPlaceholders("assert.equal(1, 1);\n", "tests/a.test.ts");
  const b = scanPlaceholders("expect(true).toBe(true);\n", "tests/a.test.ts");
  assert.equal(a.length, 1);
  assert.equal(b.length, 1);
});

test("an allow marker on the same line silences a finding", () => {
  assert.deepEqual(scanPlaceholders("// for now we only support utf8 // placeholder-ok\n", "a.ts"), []);
});

test("the phrase inside a string literal about the scanner itself is still reported unless marked", () => {
  const f = scanPlaceholders("const msg = 'this is a placeholder';\n", "a.ts");
  assert.equal(f.length, 1);
});
