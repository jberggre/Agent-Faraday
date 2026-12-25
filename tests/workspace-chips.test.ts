// Work landing workspace chips: at most four chips, sample and selected always shown, recents by last use.

import test from "node:test";
import assert from "node:assert/strict";
import { filterWorkspaces, isSampleWorkspace, MAX_CHIPS, orderChipWorkspaces, sanitizeRecents, touchRecent } from "../apps/web/src/workspaceChips.ts";

const ws = (id: string, name = id, path = `/home/x/${id}`) => ({ id, name, path });
const SAMPLE = { id: "s", name: "calc-demo", path: "fixtures/calc-demo" };

test("the sample and the selected workspace always show; recents fill the rest up to four", () => {
  const all = [SAMPLE, ws("a"), ws("b"), ws("c"), ws("d"), ws("e")];
  const recents = { a: 100, c: 300, e: 200 };
  const { visible, hidden } = orderChipWorkspaces(all, "b", recents);
  assert.equal(visible.length, MAX_CHIPS);
  assert.deepEqual(visible.map((w) => w.id), ["s", "b", "c", "e"]);
  assert.deepEqual(hidden.map((w) => w.id), ["a", "d"]);
});

test("with no recents, the first workspaces in added order fill the row", () => {
  const all = [ws("a"), ws("b"), ws("c"), ws("d"), ws("e")];
  const { visible, hidden } = orderChipWorkspaces(all, "a", {});
  assert.deepEqual(visible.map((w) => w.id), ["a", "b", "c", "d"]);
  assert.deepEqual(hidden.map((w) => w.id), ["e"]);
});

test("few workspaces never hide anything", () => {
  const { visible, hidden } = orderChipWorkspaces([SAMPLE, ws("a")], "a", {});
  assert.equal(visible.length, 2);
  assert.equal(hidden.length, 0);
});

test("an unknown selected id does not take a chip slot", () => {
  const all = [ws("a"), ws("b")];
  const { visible } = orderChipWorkspaces(all, "missing", { b: 5 });
  assert.deepEqual(visible.map((w) => w.id), ["a", "b"]);
});

test("recent timestamps are kept only for known workspaces with positive finite values", () => {
  const cleaned = sanitizeRecents({ a: 5, b: -1, c: "x", d: 9, a2: Number.NaN, z: 3 }, ["a", "b", "c", "d"]);
  assert.deepEqual(cleaned, { a: 5, d: 9 });
  assert.deepEqual(sanitizeRecents(["a"], ["a"]), {});
  assert.deepEqual(sanitizeRecents(null, ["a"]), {});
});

test("touchRecent stamps the workspace without changing the others", () => {
  assert.deepEqual(touchRecent({ a: 1 }, "b", 7), { a: 1, b: 7 });
  assert.deepEqual(touchRecent({ a: 1 }, "a", 9), { a: 9 });
});

test("the sample is recognised by its fixture path or name", () => {
  assert.equal(isSampleWorkspace(SAMPLE), true);
  assert.equal(isSampleWorkspace({ path: "/x/calc-demo", name: "calc-demo" }), true);
  assert.equal(isSampleWorkspace({ path: "/x/other", name: "other" }), false);
});

test("filterWorkspaces matches every word against name and path", () => {
  const all = [SAMPLE, ws("alpha", "Alpha app", "/src/alpha"), ws("beta", "Beta", "/src/beta")];
  assert.deepEqual(filterWorkspaces(all, "").length, 3);
  assert.deepEqual(filterWorkspaces(all, "ALPHA app").map((w) => w.id), ["alpha"]);
  assert.deepEqual(filterWorkspaces(all, "src beta").map((w) => w.id), ["beta"]);
  assert.deepEqual(filterWorkspaces(all, "gamma"), []);
});
