// A model that gets a tool's name wrong is told the closest one it may use here. Nothing runs on a guess.
import test from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { closestTool } from "../packages/kernel/src/closestTool.ts";
import { scriptedRun } from "./helpers/scriptedRun.ts";

const ALL = ["fs_list", "fs_read", "fs_read_range", "fs_search", "fs_write", "fs_patch", "fs_edit_lines", "run_command", "web_search", "web_fetch", "memory_search", "memory_add", "ask_owner", "git_diff", "git_log"];

test("common wrong names, word order and typos find the real tool", () => {
  const expected: Record<string, string> = {
    write_file: "fs_write", read_file: "fs_read", list_files: "fs_list", search_files: "fs_search", bash: "run_command",
    execute_command: "run_command", search_web: "web_search", google_search: "web_search", WebSearch: "web_search",
    fs_raed: "fs_read", run_comand: "run_command", edit_file: "fs_edit_lines", remember: "memory_add",
  };
  for (const [wrong, right] of Object.entries(expected)) assert.equal(closestTool(wrong, ALL), right, wrong);
});

test("nothing close means no guess", () => {
  for (const name of ["launch_rocket", "git_push", "delete_file", "x", ""]) assert.equal(closestTool(name, ALL), null, name);
});

test("a tool that may not be used is never named, and no lookalike takes its place", () => {
  const reading = ["fs_list", "fs_read", "fs_search", "web_fetch"];
  assert.equal(closestTool("write_file", reading), null);
  assert.equal(closestTool("bash", reading), null);
});

test("a wrong name is answered with the closest tool, and that tool is not run", async (t) => {
  const { run, dir } = await scriptedRun(t);
  const { answers, asked, requests } = await run([{ calls: [{ name: "write_file", arguments: { path: "made.txt", content: "hi" } }] }, { text: "Stopped." }], { access: "full" });
  const told = requests[1]!.messages.at(-1)?.content ?? "";
  assert.match(told, /^TOOL NOT AVAILABLE: there is no tool called write_file\. The closest one you can use here is fs_write\. Nothing was run\./);
  assert.equal(existsSync(join(dir, "made.txt")), false);
  assert.equal(asked.length, 0);
  assert.ok(answers.length >= 1);
});

test("in a mode that cannot write, no writing tool is named", async (t) => {
  const { run } = await scriptedRun(t);
  const { requests } = await run([{ calls: [{ name: "write_file", arguments: { path: "a.txt", content: "hi" } }] }, { text: "Stopped." }], { mode: "plan" });
  const told = requests[1]!.messages.at(-1)?.content ?? "";
  assert.match(told, /there is no tool called write_file\. Use only the tools you were given\./);
  assert.doesNotMatch(told, /fs_/);
});

test("web search that is switched off is not named", async (t) => {
  const { run, service } = await scriptedRun(t);
  service.config.updateSearch({ provider: "none" });
  const { requests } = await run([{ calls: [{ name: "google_search", arguments: { query: "x" } }] }, { text: "Stopped." }]);
  assert.doesNotMatch(requests[1]!.messages.at(-1)?.content ?? "", /web_search/);
});

test("a real tool this chat does not have keeps the plain answer", async (t) => {
  const { run } = await scriptedRun(t);
  const { requests } = await run([{ calls: [{ name: "fs_write", arguments: { path: "a.txt", content: "hi" } }] }, { text: "Stopped." }], { mode: "plan" });
  assert.equal(requests[1]!.messages.at(-1)?.content, "TOOL NOT AVAILABLE: fs_write is not allowed here.");
});
