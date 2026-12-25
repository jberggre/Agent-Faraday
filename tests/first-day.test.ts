// The first day: a folder of the owner's own to work in, only tools that are there, and honest words about graphics.

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, readdirSync, symlinkSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { prepareWorkFolder } from "../packages/kernel/src/firstDay.ts";
import { readMachine } from "../packages/kernel/src/setup/machine.ts";
import { canBeUsed, isAppOnThisComputer, isHandOffHelper, isOffered } from "../apps/web/src/offered.ts";
import { graphicsLine } from "../apps/web/src/setup/graphics.ts";
import { tempDir } from "./helpers.ts";

const SAMPLE = join(process.cwd(), "fixtures", "calc-demo");

function start(dataDir: string, workDir: string) {
  return new FaradayService({ dataDir, workDir, startScheduler: false });
}

test("a new owner starts in their own folder, with the sample copied into it", async () => {
  const tmp = tempDir();
  const work = join(tmp.dir, "Faraday");
  const service = start(join(tmp.dir, "data"), work);
  try {
    const spaces = service.store.listWorkspaces();
    assert.deepEqual(spaces.map((w) => [w.name, w.path]), [["Faraday folder", work], ["Calc demo (sample)", join(work, "calc-demo")]]);
    assert.equal(readFileSync(join(work, "calc-demo", "src", "calc.mjs"), "utf8"), readFileSync(join(SAMPLE, "src", "calc.mjs"), "utf8"));
  } finally {
    service.close();
    tmp.cleanup();
  }
});

test("a folder that already has things in it is used as it is", () => {
  const tmp = tempDir();
  const work = join(tmp.dir, "Faraday");
  mkdirSync(work);
  writeFileSync(join(work, "mine.txt"), "keep me");
  try {
    assert.deepEqual(prepareWorkFolder(work, SAMPLE), { path: work });
    assert.deepEqual(readdirSync(work), ["mine.txt"]);
    assert.equal(readFileSync(join(work, "mine.txt"), "utf8"), "keep me");
  } finally {
    tmp.cleanup();
  }
});

test("the default folder is never Faraday's program, its records, another copy or a file", () => {
  const tmp = tempDir();
  const wanted = join(tmp.dir, "Faraday");
  try {
    // Downloaded into the home folder: ~/Faraday is the program itself, also by a link.
    mkdirSync(wanted);
    assert.equal(prepareWorkFolder(wanted, SAMPLE, wanted)?.path, `${wanted}-work`);
    symlinkSync(wanted, join(tmp.dir, "link"));
    assert.equal(prepareWorkFolder(join(tmp.dir, "link"), SAMPLE, wanted)?.path, join(tmp.dir, "link-work"));
    assert.equal(prepareWorkFolder(join(wanted, "inside"), SAMPLE, wanted), null);

    const copy = join(tmp.dir, "copy");
    mkdirSync(copy);
    writeFileSync(join(copy, "package.json"), JSON.stringify({ name: "faraday" }));
    assert.equal(prepareWorkFolder(copy, SAMPLE)?.path, `${copy}-work`);

    const file = join(tmp.dir, "file");
    writeFileSync(file, "x");
    assert.equal(prepareWorkFolder(file, SAMPLE)?.path, `${file}-work`);
    assert.equal(readFileSync(file, "utf8"), "x");
  } finally {
    tmp.cleanup();
  }
});

test("a folder that holds Faraday's records is not used", () => {
  const tmp = tempDir();
  const holds = join(tmp.dir, "holds");
  const service = start(join(holds, "data"), holds);
  try {
    assert.equal(service.store.listWorkspaces()[0]?.path, `${holds}-work`);
  } finally {
    service.close();
    tmp.cleanup();
  }
});

test("someone who already uses Faraday keeps their list, also when they emptied it", () => {
  const tmp = tempDir();
  const data = join(tmp.dir, "data");
  const work = join(tmp.dir, "Faraday");
  try {
    const before = new FaradayService({ dataDir: data, startScheduler: false });
    const old = before.store.listWorkspaces();
    assert.equal(old.length, 1);
    before.close();

    const after = start(data, work);
    assert.deepEqual(after.store.listWorkspaces(), old);
    after.sessions.removeWorkspace(old[0]!.id);
    after.close();

    const again = start(data, work);
    assert.deepEqual(again.store.listWorkspaces(), []);
    again.close();
    assert.equal(existsSync(work), false);
    assert.equal(existsSync(dirname(data)), true);
  } finally {
    tmp.cleanup();
  }
});

test("only tools that are here, or the two Faraday can hand work to, are offered", () => {
  assert.equal(isHandOffHelper({ id: "claude" }), true);
  assert.equal(isOffered({ id: "agy", installed: false }), true);
  assert.equal(isOffered({ id: "codex", installed: false }), false);
  assert.equal(isOffered({ id: "codex", installed: true }), true);
  assert.equal(canBeUsed({ id: "gemini" }), false);

  const app = (id: string, receipts: never[] = []) => ({ manifest: { id }, status: "needs-grant" as const, receipts });
  const none = [{ id: "claude", installed: false }];
  assert.equal(isAppOnThisComputer(app("claude-code"), none), false);
  assert.equal(isAppOnThisComputer(app("claude-code"), [{ id: "claude", installed: true }]), true);
  assert.equal(isAppOnThisComputer(app("gemini-web"), none), false);
  assert.equal(isAppOnThisComputer(app("terminal-handoff"), none), true);
});

test("AMD memory is read from Linux, and other graphics are named honestly", async () => {
  const tmp = tempDir();
  const card = (name: string, vendor: string, bytes?: number) => {
    const dir = join(tmp.dir, name, "card0", "device");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "vendor"), `${vendor}\n`);
    if (bytes) writeFileSync(join(dir, "mem_info_vram_total"), `${bytes}\n`);
    return join(tmp.dir, name);
  };
  const noNvidia = async () => {
    throw new Error("ENOENT");
  };
  const read = (drmPath: string, platform: NodeJS.Platform = "linux", arch = "x64") => readMachine({ queryGpu: noNvidia, drmPath, platform, arch, diskPath: tmp.dir });
  const GIB = 1024 ** 3;
  try {
    const amd = await read(card("amd", "0x1002", 16 * GIB));
    assert.deepEqual(amd.gpu, { name: "AMD graphics card", vendor: "amd", vramMb: 16384 });
    assert.match(graphicsLine(amd), /16\.0 GB of graphics memory.*not been tested with AMD/);

    const small = await read(card("apu", "0x1002", GIB));
    assert.deepEqual([small.gpu, small.otherGraphics], [null, "amd"]);
    assert.equal((await read(card("intel", "0x8086"))).otherGraphics, "intel");
    assert.equal((await read(card("nv", "0x10de"))).otherGraphics, "nvidia");
    assert.equal((await read(join(tmp.dir, "none"), "darwin", "arm64")).otherGraphics, "apple");

    const nothing = await read(join(tmp.dir, "none"), "win32");
    assert.equal(nothing.otherGraphics, undefined);
    assert.match(graphicsLine(nothing), /found no graphics card it can read/);
  } finally {
    tmp.cleanup();
  }
});
