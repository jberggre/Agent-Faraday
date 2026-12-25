import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Action } from "@faraday/protocol";
import { scriptedRun } from "./helpers/scriptedRun.ts";
import type { Call, Reply, Sent } from "./helpers/scriptedRun.ts";

const PAGE = "<!DOCTYPE html>\n<html><body><h1>Hello</h1></body></html>\n";
const SHORT = /^Your content is fine[^\n]*"path"[^\n]*$/;
const GENERAL = /Use a different tool or different arguments/;
const CHOSE = /Faraday chose/;

const write = (args: Record<string, unknown> = {}): Reply => ({ calls: [{ name: "fs_write", arguments: { content: PAGE, ...args } }] });
const END: Reply = { text: "Done." };
const toolTexts = (requests: Sent[]): string[] => (requests.at(-1)?.messages ?? []).filter((m) => m.role === "tool").map((m) => m.content ?? "");

async function setup(t: { after: (fn: () => unknown) => void }) {
  const dir = mkdtempSync(join(tmpdir(), "faraday-nopath-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return scriptedRun(t, dir);
}

test("the second write without a path gets one short line and no general warning", async (t) => {
  const { run } = await setup(t);
  const { requests } = await run([write(), write({ path: "  " }), END]);
  const [first, second] = toolTexts(requests);
  assert.match(first!, /you left out path/);
  assert.match(second!, SHORT);
});

test("identical repeats never get the general warning, and a good call resets the count", async (t) => {
  const { run } = await setup(t);
  const { requests } = await run([write(), write(), write({ path: "a.html" }), write(), END], { access: "auto" });
  const texts = toolTexts(requests);
  assert.match(texts[1]!, SHORT);
  assert.match(texts[2]!, /Wrote a\.html/);
  assert.match(texts[3]!, /you left out path/);
  assert.ok(texts.every((text) => !GENERAL.test(text)));
});

test("other tools and other repeats keep the general warning", async (t) => {
  const { run } = await setup(t);
  const list: Reply = { calls: [{ name: "fs_list", arguments: {} }] };
  const { requests } = await run([list, list, list, END]);
  assert.match(toolTexts(requests)[2]!, GENERAL);
});

for (const access of ["ask", "auto", "full"] as const) {
  test(`${access}: a name Faraday chose is asked about and then told to the model`, async (t) => {
    const { run, dir } = await setup(t);
    const { requests, asked } = await run([write(), write(), write(), END], { access, decide: "once" });
    assert.equal(asked.length, 1);
    const action: Action = asked[0]!.action;
    assert.match(action.summary, /index\.html/);
    assert.match(action.summary, CHOSE);
    assert.match(action.preview.body ?? "", CHOSE);
    assert.equal(action.effects.onlyOnce, true);
    assert.equal(readFileSync(join(dir, "index.html"), "utf8"), PAGE);
    assert.match(toolTexts(requests)[2]!, /index\.html/);
    assert.doesNotMatch(toolTexts(requests)[2]!, GENERAL);
  });
}

test("a standing grant does not cover a name Faraday chose", async (t) => {
  const { run, dir } = await setup(t);
  const { asked, sessionId } = await run([write({ path: "a.html" }), END], { access: "ask", decide: "session" });
  assert.equal(asked.length, 1);
  const next = await run([write(), write(), write(), END], { access: "ask", sessionId, decide: "deny" });
  assert.equal(next.asked.length, 1);
  assert.equal(existsSync(join(dir, "index.html")), false);
});

test("a denied name writes nothing and is not proposed again", async (t) => {
  const { run, dir } = await setup(t);
  const { asked, requests } = await run([write(), write(), write(), write({ content: `${PAGE} ` }), END], { access: "full", decide: "deny" });
  assert.equal(asked.length, 1);
  assert.equal(existsSync(join(dir, "index.html")), false);
  assert.match(toolTexts(requests)[3]!, SHORT);
});

test("taken names, folders and dangling links are skipped", async (t) => {
  const { run, dir } = await setup(t);
  writeFileSync(join(dir, "index.html"), "mine");
  mkdirSync(join(dir, "index-2.html"));
  symlinkSync(join(dir, "nowhere"), join(dir, "index-3.html"));
  const { asked } = await run([write(), write(), write(), END], { decide: "once" });
  assert.deepEqual(asked[0]!.action.effects.files, ["index-4.html"]);
  assert.equal(readFileSync(join(dir, "index.html"), "utf8"), "mine");
  assert.equal(existsSync(join(dir, "nowhere")), false);
  assert.equal(readFileSync(join(dir, "index-4.html"), "utf8"), PAGE);
});

test("text that is not a page gets a plain name", async (t) => {
  const { run } = await setup(t);
  const notes = write({ content: "# Plan\n\nOne thing." });
  const first = await run([notes, notes, notes, END]);
  assert.deepEqual(first.asked[0]!.action.effects.files, ["notes.md"]);
  const other = write({ content: "just words about <html> tags" });
  const second = await run([other, other, other, END]);
  assert.deepEqual(second.asked[0]!.action.effects.files, ["file.txt"]);
});

test("a file that appears while the approval waits is not overwritten", async (t) => {
  const { service, workspace, dir, script } = await setup(t);
  script([write(), write(), write(), END]);
  const sessionId = service.sessions.createSession(workspace.id).id;
  const handle = service.runControl.startTurn(sessionId, { text: "Do the work.", mode: "build", access: "auto", route: "private" }, {
    approve: async () => { writeFileSync(join(dir, "index.html"), "theirs"); return "once"; },
  });
  await service.runControl.waitForRun(handle.runId);
  assert.equal(readFileSync(join(dir, "index.html"), "utf8"), "theirs");
  const finished = service.store.listEvents(sessionId).filter((e) => e.type === "tool.finished").at(-1)!;
  assert.equal(finished.data.ok, false);
  assert.match(String(finished.data.output), /nothing was overwritten/i);
});

test("an unattended run gets no proposed name", async (t) => {
  const { service, workspace, dir, script } = await setup(t);
  script([write(), write(), write(), END]);
  const sessionId = service.sessions.createSession(workspace.id).id;
  const handle = service.runControl.startTurn(sessionId, { text: "Do the work.", mode: "build", access: "auto", route: "private" }, { autonomous: true });
  await service.runControl.waitForRun(handle.runId);
  assert.equal(existsSync(join(dir, "index.html")), false);
  assert.equal(service.store.listEvents(sessionId).filter((e) => e.type === "approval.requested").length, 0);
});

for (const mode of ["plan", "ask"] as const) {
  test(`${mode} mode writes nothing`, async (t) => {
    const { run, dir } = await setup(t);
    const { asked } = await run([write(), write(), write(), END], { mode, access: "full", decide: "once" });
    assert.equal(asked.length, 0);
    assert.equal(existsSync(join(dir, "index.html")), false);
  });
}
