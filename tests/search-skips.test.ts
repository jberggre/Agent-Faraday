// A search or listing that did not look at everything says so.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { scriptedRun } from "./helpers/scriptedRun.ts";
import { tempDir } from "./helpers.ts";

const call = (name: string, args: Record<string, unknown>) => ({ calls: [{ name, arguments: args }] });

async function inFolder(t: test.TestContext, fill: (dir: string) => void) {
  const folder = tempDir();
  t.after(folder.cleanup);
  fill(folder.dir);
  const chat = await scriptedRun(t, folder.dir);
  return async (name: string, args: Record<string, unknown>) => (await chat.run([call(name, args), { text: "Done." }], { mode: "ask", text: "Look." })).answers[0];
}

const many = (dir: string, count: number) => {
  mkdirSync(join(dir, "src"));
  for (let i = 0; i < count; i++) writeFileSync(join(dir, "src", `f${i}.txt`), "plain\n");
};

test("a search that skipped a big file or a PDF says so, with or without matches", async (t) => {
  const tool = await inFolder(t, (dir) => {
    writeFileSync(join(dir, "big.log"), `${"x".repeat(300_000)}\nEND-MARK\n`);
    writeFileSync(join(dir, "scan.pdf"), "%PDF-1.4");
    writeFileSync(join(dir, "small.txt"), "a small note\n");
  });
  const none = await tool("fs_search", { query: "END-MARK" });
  assert.match(none, /too big to search \(over 200 KB\): big\.log/);
  assert.match(none, /1 file that is not plain text/);
  assert.match(none, /No matches/);
  const some = await tool("fs_search", { query: "small note" });
  assert.match(some, /big\.log/);
  assert.match(some, /small\.txt:1: a small note/);
});

test("a search or listing that stopped early says so", async (t) => {
  const tool = await inFolder(t, (dir) => many(dir, 700));
  assert.match(await tool("fs_search", { query: "needle" }), /only the first 600 files/);
  assert.match(await tool("fs_search", { query: "plain" }), /only the first 60 matches/);
  const listing = await tool("fs_list", {});
  assert.match(listing, /stopped at 150 files/);
  assert.doesNotMatch(listing, /30 more$/);
});

test("a search that looked at everything adds nothing", async (t) => {
  const tool = await inFolder(t, (dir) => many(dir, 130));
  assert.match(await tool("fs_search", { query: "needle" }), /^No matches/);
  assert.match(await tool("fs_list", {}), /\n… 10 more$/);
});
