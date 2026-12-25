import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { commandArgs, probeSandbox, protectDataDir, runCommand } from "@faraday/sys";
import { copyWorkspaceFiltered } from "../packages/kernel/src/helperCopy.ts";
import { prepareWorkFolder } from "../packages/kernel/src/firstDay.ts";
import { scriptedRun } from "./helpers/scriptedRun.ts";
import { tempDir } from "./helpers.ts";

const USUAL = ".local/share/faraday/v2";

/** A home folder used as a project. It holds a data folder moved elsewhere (as a second copy has) and the usual one. */
function homeProject(t: { after: (fn: () => unknown) => void }) {
  const home = tempDir("faraday-home-project-");
  const moved = join(home.dir, "copy", "data");
  for (const data of [moved, join(home.dir, USUAL)]) {
    mkdirSync(join(data, "config"), { recursive: true });
    writeFileSync(join(data, "control.token"), "THE-KEY");
    writeFileSync(join(data, "project-rules.json"), "THE-KEY");
    writeFileSync(join(data, "config", "pictures.json"), "{}");
    // The daily safety copies of the chats sit here.
    mkdirSync(join(data, "backups", "daily", "2026-01-01"), { recursive: true });
    writeFileSync(join(data, "backups", "daily", "2026-01-01", "faraday.db"), "THE-KEY");
  }
  writeFileSync(join(home.dir, "notes.txt"), "hello");
  symlinkSync(join(moved, "control.token"), join(home.dir, "innocent.txt"));
  symlinkSync(moved, join(home.dir, "shortcut"));
  symlinkSync(join(moved, "backups", "daily"), join(home.dir, "old-chats"));
  const before = { FARADAY_HOME: process.env.FARADAY_HOME, HOME: process.env.HOME };
  process.env.FARADAY_HOME = moved;
  process.env.HOME = home.dir;
  t.after(() => {
    for (const [name, value] of Object.entries(before)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
    home.cleanup();
  });
  return { dir: home.dir, moved, untouched: () => [moved, join(home.dir, USUAL)].every((data) => readFileSync(join(data, "config", "pictures.json"), "utf8") === "{}" && readFileSync(join(data, "control.token"), "utf8") === "THE-KEY") };
}

test("the file tools read and change nothing in a data folder, by any way of naming it", async (t) => {
  const project = homeProject(t);
  const env = await scriptedRun(t, project.dir);
  const paths = ["copy/data/control.token", `${USUAL}/control.token`, "innocent.txt", "shortcut/control.token", "notes.txt/../copy/data/control.token", "copy/../copy/data/project-rules.json", "old-chats/2026-01-01/faraday.db", `${USUAL}/backups/daily/2026-01-01/faraday.db`, join(project.moved, "control.token")];
  const calls = [
    ...paths.map((path) => ({ name: "fs_read", arguments: { path } })),
    { name: "fs_write", arguments: { path: "copy/data/../data/config/pictures.json", content: "X" } },
    { name: "fs_write", arguments: { path: "shortcut/config/pictures.json", content: "X" } },
    { name: "fs_write", arguments: { path: `${USUAL}/config/pictures.json`, content: "X" } },
    { name: "fs_write", arguments: { path: "innocent.txt", content: "X" } },
    { name: "fs_search", arguments: { query: "THE-KEY" } },
    { name: "fs_list", arguments: { path: "shortcut" } },
    { name: "fs_read", arguments: { path: "notes.txt" } },
  ];
  let n = 0;
  const { requests } = await env.run(() => (n < calls.length ? { calls: [calls[n++]!] } : { text: "Done." }), { text: "go", access: "full" });
  const shown = requests.at(-1)!.messages.filter((message) => message.role === "tool").map((message) => message.content ?? "");
  assert.equal(shown.length, calls.length);
  shown.slice(0, -3).forEach((content, at) => assert.doesNotMatch(content, /THE-KEY|^Wrote/, JSON.stringify(calls[at])));
  assert.doesNotMatch(shown.at(-3)!, /control\.token|project-rules/);
  assert.doesNotMatch(shown.at(-2)!, /control\.token|pictures\.json/);
  assert.match(shown.at(-1)!, /hello/);
  assert.ok(project.untouched());
});

test("a command, also one started in the background, sees an empty folder there", async (t) => {
  if (!(await probeSandbox()).proven) return t.skip("no working sandbox here");
  const project = homeProject(t);
  const command = `cat copy/data/control.token ${USUAL}/control.token innocent.txt shortcut/control.token copy/data/project-rules.json old-chats/2026-01-01/faraday.db 2>&1; echo X > copy/data/config/pictures.json; echo X > ${USUAL}/config/pictures.json; echo X > innocent.txt; cat notes.txt`;
  for (const view of ["project", "computer"] as const) {
    const result = await runCommand({ workspaceRoot: project.dir, command, timeoutMs: 20_000, network: false, reach: { view, folders: [], hidden: [], photos: false } });
    assert.doesNotMatch(result.stdout + result.stderr, /THE-KEY/);
    assert.match(result.stdout, /hello/);
  }
  assert.ok(project.untouched());
});

test("a copy made for a helper leaves the data folders out", (t) => {
  const project = homeProject(t);
  const copy = copyWorkspaceFiltered(project.dir, { checks: false, keywords: [] }, { fenceContent: false });
  assert.equal(existsSync(join(copy.dest, "notes.txt")), true);
  assert.equal(existsSync(join(copy.dest, "copy", "data")), false);
  assert.equal(existsSync(join(copy.dest, USUAL)), false);
});

test("a data folder moved under a system folder is hidden from commands too", () => {
  // Commands are shown the system folders whole. A test cannot write there, so an existing folder stands in.
  protectDataDir("/usr/share");
  const args = commandArgs(process.cwd(), "true", false);
  const hidden = args.findIndex((arg, at) => arg === "--tmpfs" && args[at + 1] === "/usr/share");
  assert.ok(hidden > args.indexOf("/usr"), "covered after the system folder is shown");
});

test("the folder a new owner starts in reaches neither the data folder nor its safety copies", async (t) => {
  for (const programInHome of [false, true]) {
    const project = homeProject(t);
    const wanted = join(project.dir, "Faraday");
    // The program downloaded into the home folder under that name sends the work folder to "Faraday-work".
    if (programInHome) mkdirSync(wanted);
    const work = prepareWorkFolder(wanted, join(process.cwd(), "fixtures", "calc-demo"), programInHome ? wanted : process.cwd())!;
    assert.equal(work.path, programInHome ? `${wanted}-work` : wanted);
    symlinkSync(join(project.moved, "backups"), join(work.path, "old-chats"));
    const copy = "backups/daily/2026-01-01/faraday.db";
    const paths = [join(project.moved, copy), `../copy/data/${copy}`, `../${USUAL}/${copy}`, `../${USUAL}/control.token`, "old-chats/daily/2026-01-01/faraday.db"];
    const env = await scriptedRun(t, work.path);
    let n = 0;
    const { requests } = await env.run(() => (n < paths.length ? { calls: [{ name: "fs_read", arguments: { path: paths[n++]! } }] } : { text: "Done." }), { text: "go", access: "full" });
    const shown = requests.at(-1)!.messages.filter((message) => message.role === "tool");
    assert.equal(shown.length, paths.length);
    for (const message of shown) assert.doesNotMatch(message.content ?? "", /THE-KEY/);
    if (!(await probeSandbox()).proven) continue;
    for (const view of ["project", "computer"] as const) {
      const result = await runCommand({ workspaceRoot: work.path, command: `cat ${paths.join(" ")} 2>&1; echo ran`, timeoutMs: 20_000, network: false, reach: { view, folders: [], hidden: [], photos: false } });
      assert.doesNotMatch(result.stdout + result.stderr, /THE-KEY/);
      assert.match(result.stdout, /ran/);
    }
  }
});
