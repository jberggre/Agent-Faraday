import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { findMark, focusMark, latest, once } from "../latest.js";

test("only the newest request may use its answer, and a cancel ends it", () => {
  const turn = latest();
  const first = turn.begin();
  assert.equal(first(), true);
  const second = turn.begin();
  assert.deepEqual([first(), second()], [false, true]);
  turn.cancel();
  assert.equal(second(), false);
});

test("a second press while the first runs does nothing, and a failure does not lock the button", async () => {
  const guard = once();
  let runs = 0;
  let finish;
  const going = guard("a", () => { runs += 1; return new Promise((done) => { finish = done; }); });
  await guard("a", async () => { runs += 1; });
  await guard("b", async () => { runs += 10; });
  assert.equal(runs, 11);
  finish();
  await going;
  await assert.rejects(guard("a", async () => { throw new Error("no"); }));
  await guard("a", async () => { runs += 1; });
  assert.equal(runs, 12);
});

function page(items) {
  const all = items.map((item) => ({ dataset: {}, textContent: "", ...item, getAttribute: (name) => item.attrs?.[name] ?? null }));
  return {
    all,
    contains: (item) => all.includes(item),
    querySelectorAll: (tag) => all.filter((item) => item.tagName === tag),
    querySelector: (wanted) => all.find((item) => wanted === `#${item.id}` || wanted === `[name="${item.name}"]`) || null,
  };
}

test("the keyboard finds the same button again after a redraw", () => {
  const items = [
    { tagName: "BUTTON", dataset: { action: "inspect-diff", file: "a" }, textContent: "a" },
    { tagName: "BUTTON", dataset: { action: "inspect-diff", file: "b" }, textContent: "b" },
    { tagName: "BUTTON", textContent: "Close" },
    { tagName: "BUTTON", textContent: "Close" },
  ];
  const before = page(items);
  const after = page(items);
  for (const place of [0, 1, 2, 3]) assert.equal(findMark(after, focusMark(before, before.all[place])), after.all[place]);
  assert.equal(findMark(page([]), focusMark(before, before.all[0])), null);
  assert.equal(findMark(before, focusMark(before, before.all[3])), before.all[3]);
});

const source = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
const body = (text, start) => text.slice(text.indexOf(start), text.indexOf("\n}\n", text.indexOf(start)));

test("the App's late answers and repeated presses go through the guards", () => {
  const app = source("app-main.js");
  assert.match(body(app, "async function touchProject("), /const mine = touchTurn\.begin\(\)[\s\S]*if \(!mine\(\)\) return;[\s\S]*state\.projects =/);
  assert.match(body(app, "async function copyStep("), /const mine = copyTurn\.begin\(\)[\s\S]*if \(!mine\(\)/);
  assert.match(app, /"copy-close"\) \{\s*copyTurn\.cancel\(\);/);
  assert.match(app, /"close-diff"\) \{\s*diffTurn\.cancel\(\);/);
  assert.match(body(app, "async function inspectDiff("), /if \(!mine\(\) \|\| project !== String\(state\.route\.project/);
  for (const name of ["addFoundProject", "settleQuestion", "decideBuildApproval", "stopBuildRun", "setExperience"]) {
    assert.match(body(app, `function ${name}(`), /pressOnce\(/, name);
  }
});

test("choosing the journal already shown ends the one being read", () => {
  const load = body(source("app.js"), "async function loadLogs(");
  assert.match(load, /requested_unit === selected && !state\.logsError\) \{\s*state\.logsRequest \+= 1;\s*state\.logsLoading = false;/);
  assert.match(source("views/system.js"), /id="fw-log-read"/);
});
