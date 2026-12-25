import test, { type TestContext } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createBaton, watchBaton } from "../packages/kernel/src/baton.ts";

const ROOT = resolve(import.meta.dirname, "..");

function tempRoot(t: TestContext): string {
  const dir = mkdtempSync(join(tmpdir(), "baton-test-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function counterIds(prefix: string): () => string {
  let n = 0;
  return () => {
    n += 1;
    return `${prefix}${n}`;
  };
}

function delay(ms: number): Promise<void> {
  return new Promise((done) => setTimeout(done, ms));
}

test("create writes BRIEF.md, assets, an empty RESULT folder and baton.json", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1000, idFn: () => "job1" });
  const info = await baton.create({
    title: "Logo sketches",
    brief: "Draft three logo options.",
    target: "DeepAI Code",
    assets: [{ name: "style.txt", data: "flat colours" }],
  });

  assert.equal(info.id, "job1");
  assert.equal(info.path, join(root, "job1"));
  assert.equal(info.status, "waiting");
  assert.equal(info.createdAt, 1000);
  assert.equal(info.title, "Logo sketches");
  assert.equal(info.target, "DeepAI Code");

  const brief = readFileSync(join(root, "job1", "BRIEF.md"), "utf8");
  assert.ok(brief.includes("Logo sketches"));
  assert.ok(brief.includes("DeepAI Code"));
  assert.ok(brief.includes("Draft three logo options."));
  assert.ok(brief.includes("When you are done: save your output into the RESULT folder next to this file"));

  assert.equal(readFileSync(join(root, "job1", "assets", "style.txt"), "utf8"), "flat colours");
  assert.deepEqual(readdirSync(join(root, "job1", "RESULT")), []);

  const record = JSON.parse(readFileSync(join(root, "job1", "baton.json"), "utf8"));
  assert.deepEqual(record, {
    id: "job1",
    title: "Logo sketches",
    target: "DeepAI Code",
    createdAt: 1000,
    status: "waiting",
  });
});

test("asset names are sanitised, deduplicated and kept within 100 characters", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1, idFn: () => "names" });
  const longName = `${"a".repeat(300)}.txt`;
  const bytes = new Uint8Array([0, 1, 2, 255]);
  await baton.create({
    title: "t",
    brief: "b",
    target: "Freebuff CLI",
    assets: [
      { name: "../evil", data: "x" },
      { name: ".hidden", data: "y" },
      { name: longName, data: "z" },
      { name: "a.txt", data: "1" },
      { name: "a.txt", data: "2" },
      { name: "a.txt", data: "3" },
      { name: "pic.bin", data: bytes },
    ],
  });

  const names = readdirSync(join(root, "names", "assets")).sort();
  const expectedLong = `${"a".repeat(96)}.txt`;
  assert.equal(expectedLong.length, 100);
  assert.deepEqual(names, ["_evil", "a-2.txt", "a-3.txt", "a.txt", expectedLong, "hidden", "pic.bin"].sort());
  assert.equal(existsSync(join(root, "evil")), false, "no file escapes the assets folder");
  assert.deepEqual([...readFileSync(join(root, "names", "assets", "pic.bin"))], [0, 1, 2, 255]);
  assert.equal(readFileSync(join(root, "names", "assets", "a-3.txt"), "utf8"), "3");
});

test("list returns batons newest first and an empty array when the root is missing", async (t) => {
  const root = tempRoot(t);
  const missing = join(root, "nothing-here");
  assert.deepEqual(await createBaton({ root: missing }).list(), []);

  const ids = counterIds("r");
  let clock = 0;
  const baton = createBaton({ root, now: () => (clock += 1000), idFn: ids });
  await baton.create({ title: "first", brief: "b", target: "Freebuff CLI" });
  await baton.create({ title: "second", brief: "b", target: "Freebuff CLI" });
  await baton.create({ title: "third", brief: "b", target: "DeepAI Code" });

  const listed = await baton.list();
  assert.deepEqual(listed.map((info) => info.id), ["r3", "r2", "r1"]);
  assert.equal(listed[0].path, join(root, "r3"));
});

test("readResult is null while RESULT is empty and returns capped text once a file arrives", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1, idFn: () => "res" });
  const info = await baton.create({ title: "t", brief: "b", target: "DeepAI Code" });

  assert.equal(await baton.readResult("res"), null);

  writeFileSync(join(info.path, "RESULT", "notes.md"), "hello from the owner");
  const result = await baton.readResult("res");
  assert.ok(result);
  assert.deepEqual(result.files, [{ name: "notes.md", size: 20 }]);
  assert.ok(result.text.includes("notes.md"));
  assert.ok(result.text.includes("hello from the owner"));
  const status = JSON.parse(readFileSync(join(info.path, "baton.json"), "utf8")).status;
  assert.equal(status, "result_ready");
});

test("readResult caps text at 20 KB and never reads a binary file as text", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1, idFn: () => "big" });
  const info = await baton.create({ title: "t", brief: "b", target: "DeepAI Code" });

  writeFileSync(join(info.path, "RESULT", "long.txt"), "x".repeat(30000));
  writeFileSync(join(info.path, "RESULT", "image.md"), Buffer.from([0x89, 0x00, 0x41, 0x42]));
  const result = await baton.readResult("big");
  assert.ok(result);
  assert.ok(result.text.length <= 20 * 1024, `text is ${result.text.length} characters`);
  assert.ok(result.text.length > 0);
  assert.equal(result.text.includes("AB"), false, "binary bytes are not shown as text");
  assert.equal(result.files.length, 2);
});

test("readResult skips symlinks in RESULT and never reads their targets", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1, idFn: () => "lnk" });
  const info = await baton.create({ title: "t", brief: "b", target: "DeepAI Code" });

  const outside = join(root, "outside-secret.txt");
  writeFileSync(outside, "TOP SECRET");
  symlinkSync(outside, join(info.path, "RESULT", "link.md"));
  assert.equal(await baton.readResult("lnk"), null, "a symlink alone is not a result");

  writeFileSync(join(info.path, "RESULT", "real.md"), "real answer");
  const result = await baton.readResult("lnk");
  assert.ok(result);
  assert.deepEqual(result.files.map((file) => file.name), ["real.md"]);
  assert.equal(result.text.includes("TOP SECRET"), false);
});

test("ids containing path pieces are refused everywhere", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1, idFn: () => "../escape" });
  await assert.rejects(baton.create({ title: "t", brief: "b", target: "DeepAI Code" }));
  await assert.rejects(baton.readResult("../x"));
  await assert.rejects(baton.markDone("a/b"));
  await assert.rejects(baton.markDone(".."));
  assert.equal(existsSync(join(root, "..", "escape")), false);
});

test("markDone sets status done and a done baton keeps that status after a result arrives", async (t) => {
  const root = tempRoot(t);
  const baton = createBaton({ root, now: () => 1, idFn: () => "fin" });
  const info = await baton.create({ title: "t", brief: "b", target: "DeepAI Code" });

  await baton.markDone("fin");
  const after = await baton.list();
  assert.equal(after[0].status, "done");

  writeFileSync(join(info.path, "RESULT", "late.md"), "late");
  const result = await baton.readResult("fin");
  assert.ok(result);
  const status = JSON.parse(readFileSync(join(info.path, "baton.json"), "utf8")).status;
  assert.equal(status, "done");
});

test("watchBaton fires once per baton and stop() ends the watching", async (t) => {
  const root = tempRoot(t);
  const first = await createBaton({ root, now: () => 1, idFn: () => "w1" }).create({
    title: "t",
    brief: "b",
    target: "DeepAI Code",
  });
  const fired: string[] = [];
  const stop = watchBaton(root, (id) => {
    fired.push(id);
  }, 20);
  t.after(stop);

  await delay(60);
  assert.deepEqual(fired, []);

  writeFileSync(join(first.path, "RESULT", "one.md"), "one");
  await delay(150);
  assert.deepEqual(fired, ["w1"]);

  writeFileSync(join(first.path, "RESULT", "two.md"), "two");
  await delay(150);
  assert.deepEqual(fired, ["w1"]);

  stop();
  const second = await createBaton({ root, now: () => 2, idFn: () => "w2" }).create({
    title: "t",
    brief: "b",
    target: "DeepAI Code",
  });
  writeFileSync(join(second.path, "RESULT", "late.md"), "late");
  await delay(150);
  assert.deepEqual(fired, ["w1"]);
});

test("the baton module contains no process launching or raw stdin writes", () => {
  const source = readFileSync(join(ROOT, "packages", "kernel", "src", "baton.ts"), "utf8");
  for (const banned of ["child_process", "stdin.write(", "spawn(", "exec("]) {
    assert.equal(source.includes(banned), false, `baton.ts must not contain ${banned}`);
  }
});
