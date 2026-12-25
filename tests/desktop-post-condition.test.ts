import test from "node:test";
import assert from "node:assert/strict";
import { verify, type Expect } from "../packages/kernel/src/desktop/postCondition.ts";

const OBS = {
  title: "Invoice 42 - Fixture Store",
  url: "http://127.0.0.1:8080/invoices/42",
  treeText: "Saved. Total 12.50",
};

function fsWith(...paths: string[]) {
  const set = new Set(paths);
  return { exists: (p: string) => set.has(p) };
}

const NO_FILES = fsWith();

test("a window title that includes the expected text is satisfied", () => {
  const r = verify({ windowTitleIncludes: "Invoice 42" }, OBS, NO_FILES);
  assert.deepEqual(r, { ok: true, missing: [] });
});

test("a window title that does not include the expected text is missing", () => {
  const r = verify({ windowTitleIncludes: "Receipt" }, OBS, NO_FILES);
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing, ["windowTitleIncludes"]);
});

test("the url must match exactly, so a different page is missing", () => {
  assert.deepEqual(verify({ url: OBS.url }, OBS, NO_FILES), { ok: true, missing: [] });
  const r = verify({ url: "http://127.0.0.1:8080/invoices" }, OBS, NO_FILES);
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing, ["url"]);
});

test("a file expectation passes only when the file exists", () => {
  const e: Expect = { fileExists: "/home/owner/Downloads/invoice.pdf" };
  assert.equal(verify(e, OBS, NO_FILES).ok, false);
  assert.deepEqual(verify(e, OBS, fsWith(e.fileExists!)), { ok: true, missing: [] });
});

test("tree text must include the expected text", () => {
  assert.deepEqual(verify({ textIncludes: "Total 12.50" }, OBS, NO_FILES), { ok: true, missing: [] });
  const r = verify({ textIncludes: "Total 99" }, OBS, NO_FILES);
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing, ["textIncludes"]);
});

test("every unmet field is listed, and all must be met for ok", () => {
  const r = verify(
    { windowTitleIncludes: "Invoice 42", textIncludes: "Paid", fileExists: "/x/y.pdf" },
    OBS,
    NO_FILES,
  );
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing, ["fileExists", "textIncludes"]);
});

test("an empty expectation is never ok, because nothing was verified", () => {
  const r = verify({}, OBS, NO_FILES);
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing, ["no expectation given"]);
});

test("a vision hint saying yes cannot make a step ok on its own", () => {
  const hint = { vision: true };
  const r = verify({ textIncludes: "Paid" }, OBS, NO_FILES, hint);
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing, ["textIncludes"]);
  assert.equal(verify({}, OBS, NO_FILES, hint).ok, false);
});

test("a vision hint does not change the result when the text evidence is met", () => {
  const withHint = verify({ textIncludes: "Total" }, OBS, NO_FILES, { vision: false });
  assert.deepEqual(withHint, { ok: true, missing: [] });
});
