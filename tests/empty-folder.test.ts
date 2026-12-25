import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createRepeatBreaker } from "../packages/kernel/src/repeatBreaker.ts";
import { scriptedRun } from "./helpers/scriptedRun.ts";

/** What the model is shown after it lists `path` once, in a project set up by `prepare`. */
async function listed(t: Parameters<typeof scriptedRun>[0], path: string, prepare: (dir: string) => void): Promise<string> {
  const env = await scriptedRun(t);
  prepare(env.dir);
  let n = 0;
  const { requests } = await env.run(() => (n++ === 0 ? { calls: [{ name: "fs_list", arguments: { path } }] } : { text: "Done." }), { text: "Look around." });
  return requests[1].messages.filter((message) => message.role === "tool").at(-1)?.content ?? "";
}

test("an empty folder is called empty, and the model is told it can write there", async (t) => {
  assert.match(await listed(t, "new", (dir) => mkdirSync(join(dir, "new"))), /This folder is empty\. Files can be created in it with fs_write\./);
});

test("a folder that is not there is not called empty", async (t) => {
  assert.match(await listed(t, "nowhere", () => {}), /There is no folder "nowhere"/);
});

test("a folder that only holds things the listing leaves out says so", async (t) => {
  const shown = await listed(t, "deps", (dir) => mkdirSync(join(dir, "deps", "node_modules"), { recursive: true }));
  assert.match(shown, /No files to list here/);
  assert.doesNotMatch(shown, /is empty/);
});

test("a folder with files lists them as before", async (t) => {
  assert.match(await listed(t, "src", (dir) => (mkdirSync(join(dir, "src"), { recursive: true }), writeFileSync(join(dir, "src", "a.txt"), "a"))), /^src\/a\.txt$/m);
});

test("a repeated look is told what to do next, and that the run will stop", () => {
  const breaker = createRepeatBreaker();
  const call = { name: "fs_list", args: "{}", result: "This folder is empty." };
  breaker.observe(call);
  breaker.observe(call);
  const third = breaker.observe(call);
  assert.match(third.action === "switch_tool" ? third.message : "", /already have that answer.*fs_write.*The run stops if you keep repeating it\./s);
});
