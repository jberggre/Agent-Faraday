import test from "node:test";
import assert from "node:assert/strict";
import { outlineFile, buildOutline } from "../packages/kernel/src/fileOutline.ts";

const TS_SOURCE = [
  'import { x } from "./x";', // 1
  "", // 2
  "export interface Edit {", // 3
  "  path: string;", // 4
  "}", // 5
  "", // 6
  "export function applyEdit(a: number): number {", // 7
  "  return a;", // 8
  "}", // 9
  "", // 10
  "// export function ghost() {", // 11
  "class Foo {", // 12
  "  constructor(private n: number) {}", // 13
  "", // 14
  "  bar(x: number) {", // 15
  "    if (x) {", // 16
  "      return 1;", // 17
  "    }", // 18
  "    return 2;", // 19
  "  }", // 20
  "", // 21
  "  static make() {", // 22
  "    return new Foo(1);", // 23
  "  }", // 24
  "}", // 25
  "", // 26
  "export const double = (n: number) => n * 2;", // 27
  "const plain = 5;", // 28
].join("\n");

test("outlineFile lists TS interfaces, functions, classes, members and const arrows with 1-based lines", () => {
  const result = outlineFile(TS_SOURCE, "src/edit.ts");
  assert.deepEqual(result, {
    lines: [
      { line: 3, text: "export interface Edit {" },
      { line: 7, text: "export function applyEdit(a: number): number {" },
      { line: 12, text: "class Foo {" },
      { line: 13, text: "  constructor(private n: number) {}" },
      { line: 15, text: "  bar(x: number) {" },
      { line: 22, text: "  static make() {" },
      { line: 27, text: "export const double = (n: number) => n * 2;" },
    ],
    truncated: false,
  });
});

test("outlineFile handles .tsx, .js, .mjs, .cjs and .jsx the same way as TS", () => {
  for (const ext of ["tsx", "js", "mjs", "cjs", "jsx"]) {
    const result = outlineFile(TS_SOURCE, `src/edit.${ext}`);
    assert.equal(result.lines[0]?.text, "export interface Edit {", `.${ext} outline starts with the interface`);
    assert.equal(result.truncated, false);
  }
});

test("outlineFile lists python classes, methods and top-level defs", () => {
  const source = [
    "import os", // 1
    "", // 2
    "class Store:", // 3
    "    def __init__(self, path):", // 4
    "        self.path = path", // 5
    "", // 6
    "    async def load(self):", // 7
    "        return 1", // 8
    "", // 9
    "def main():", // 10
    "    x = 1", // 11
  ].join("\n");
  assert.deepEqual(outlineFile(source, "app/store.py"), {
    lines: [
      { line: 3, text: "class Store:" },
      { line: 4, text: "    def __init__(self, path):" },
      { line: 7, text: "    async def load(self):" },
      { line: 10, text: "def main():" },
    ],
    truncated: false,
  });
});

test("outlineFile caps the outline at 200 lines and reports truncation", () => {
  const source = Array.from({ length: 250 }, (_, i) => `export function f${i}() {}`).join("\n");
  const result = outlineFile(source, "big.ts");
  assert.equal(result.lines.length, 200);
  assert.equal(result.truncated, true);
  assert.deepEqual(result.lines[0], { line: 1, text: "export function f0() {}" });
  assert.deepEqual(result.lines[199], { line: 200, text: "export function f199() {}" });
});

test("outlineFile of exactly 200 declarations is not truncated", () => {
  const source = Array.from({ length: 200 }, (_, i) => `export function f${i}() {}`).join("\n");
  const result = outlineFile(source, "exact.ts");
  assert.equal(result.lines.length, 200);
  assert.equal(result.truncated, false);
});

test("outlineFile falls back to the first 40 non-empty lines for an unsupported type", () => {
  const source = Array.from({ length: 90 }, (_, i) => (i % 3 === 0 ? "" : `note ${i + 1}`)).join("\n");
  const fallback = buildOutline(source, "notes.md");
  assert.equal(fallback.fallback, true);
  assert.equal(fallback.lines.length, 40);
  assert.deepEqual(fallback.lines[0], { line: 2, text: "note 2" });
  assert.equal(fallback.truncated, true, "more non-empty lines exist beyond the first 40");
  const result = outlineFile(source, "notes.md");
  assert.deepEqual(result, { lines: fallback.lines, truncated: true });
});

test("outlineFile falls back for a supported type with no matches", () => {
  const source = "const a = 1;\nconst b = 2;\n";
  const result = buildOutline(source, "values.ts");
  assert.equal(result.fallback, true);
  assert.deepEqual(result.lines, [
    { line: 1, text: "const a = 1;" },
    { line: 2, text: "const b = 2;" },
  ]);
  assert.equal(result.truncated, false);
});

test("buildOutline reports no fallback when rules matched", () => {
  assert.equal(buildOutline(TS_SOURCE, "edit.ts").fallback, false);
});
