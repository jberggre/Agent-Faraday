import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { lookAtImage, IMAGE_MAX_BYTES, VERDICT_MAX_CHARS } from "../packages/kernel/src/imageCheck.ts";
import type { LookDeps, VisionClient, ModelSwap } from "../packages/kernel/src/imageCheck.ts";
import { createTools } from "../packages/kernel/src/tools.ts";
import type { ToolContext } from "../packages/kernel/src/tools.ts";
import { tempDir } from "./helpers.ts";

const PNG_HEADER = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const JPG_HEADER = Buffer.from([0xff, 0xd8, 0xff, 0xe0]);
const WEBP_HEADER = Buffer.concat([Buffer.from("RIFF"), Buffer.from([0x24, 0, 0, 0]), Buffer.from("WEBP")]);

function pngFile(size = 1024): Buffer {
  return Buffer.concat([PNG_HEADER, Buffer.alloc(size - PNG_HEADER.length, 0x11)]);
}

interface FakeCall {
  events: string[];
  images: number[];
  questions: string[];
}

function fakeClient(reply: string | Error, calls: FakeCall): VisionClient {
  return {
    async describe(image, question) {
      calls.events.push("describe");
      calls.images.push(Buffer.from(image.base64, "base64").length);
      calls.questions.push(question);
      if (reply instanceof Error) throw reply;
      return reply;
    },
  };
}

function fakeSwap(fits: boolean, calls: FakeCall, resident: string[] = ["qwen4:35b-a3b"]): ModelSwap {
  return {
    async fits(bytes) {
      calls.events.push(`fits:${bytes > 0}`);
      return fits;
    },
    async unloadMain() {
      calls.events.push("unload");
      return resident;
    },
    async reloadMain(names) {
      calls.events.push(`reload:${names.join(",")}`);
    },
  };
}

function depsFor(reply: string | Error, fits: boolean, resident?: string[]): { deps: LookDeps; calls: FakeCall } {
  const calls: FakeCall = { events: [], images: [], questions: [] };
  return {
    calls,
    deps: { client: fakeClient(reply, calls), swap: fakeSwap(fits, calls, resident) },
  };
}

function workspace(): { dir: string; cleanup: () => void } {
  return tempDir("faraday-imgcheck-test-");
}

test("look_at_image refuses a path that climbs out of the workspace", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  const outside = mkdtempSync(join(tmpdir(), "faraday-imgcheck-outside-"));
  t.after(() => rmSync(outside, { recursive: true, force: true }));
  writeFileSync(join(outside, "secret.png"), pngFile());
  const { deps, calls } = depsFor("looks fine", true);
  await assert.rejects(
    lookAtImage({ path: `../${outside.split("/").pop()}/secret.png`, question: "What is this?" }, tmp.dir, deps),
    /outside the workspace/i,
  );
  assert.deepEqual(calls.events, [], "the model is never called for a refused path");
});

test("look_at_image refuses an absolute path and a home-relative path", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  const { deps, calls } = depsFor("ok", true);
  await assert.rejects(lookAtImage({ path: "/etc/passwd.png", question: "q" }, tmp.dir, deps), /relative to the workspace/);
  await assert.rejects(lookAtImage({ path: "~/pic.png", question: "q" }, tmp.dir, deps), /relative to the workspace/);
  assert.deepEqual(calls.events, []);
});

test("look_at_image refuses a symlink inside the workspace that points outside it", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  const outside = mkdtempSync(join(tmpdir(), "faraday-imgcheck-outside-"));
  writeFileSync(join(outside, "real.png"), pngFile());
  symlinkSync(join(outside, "real.png"), join(tmp.dir, "link.png"));
  const { deps, calls } = depsFor("ok", true);
  await assert.rejects(lookAtImage({ path: "link.png", question: "q" }, tmp.dir, deps), /outside the workspace/);
  assert.deepEqual(calls.events, []);
});

test("look_at_image refuses a file over 10 MB before reading it", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "huge.png"), pngFile(IMAGE_MAX_BYTES + 1));
  const { deps, calls } = depsFor("ok", true);
  await assert.rejects(lookAtImage({ path: "huge.png", question: "q" }, tmp.dir, deps), /larger than 10 MB/);
  assert.deepEqual(calls.events, []);
});

test("look_at_image accepts a file of exactly 10 MB", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "edge.png"), pngFile(IMAGE_MAX_BYTES));
  const { deps, calls } = depsFor("an oval", true);
  const result = await lookAtImage({ path: "edge.png", question: "q" }, tmp.dir, deps);
  assert.equal(result.verdict, "an oval");
  assert.deepEqual(calls.images, [IMAGE_MAX_BYTES]);
});

test("look_at_image refuses a file that is not png, jpg or webp", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), "hello");
  writeFileSync(join(tmp.dir, "fake.png"), "this is plain text named like a picture");
  writeFileSync(join(tmp.dir, "clip.gif"), Buffer.from("GIF89a....", "ascii"));
  const { deps, calls } = depsFor("ok", true);
  await assert.rejects(lookAtImage({ path: "notes.txt", question: "q" }, tmp.dir, deps), /png, jpg or webp/);
  await assert.rejects(lookAtImage({ path: "fake.png", question: "q" }, tmp.dir, deps), /not a png, jpg or webp/);
  await assert.rejects(lookAtImage({ path: "clip.gif", question: "q" }, tmp.dir, deps), /png, jpg or webp/);
  assert.deepEqual(calls.events, []);
});

test("look_at_image accepts jpg and webp files with the right header", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "a.jpg"), Buffer.concat([JPG_HEADER, Buffer.alloc(64)]));
  writeFileSync(join(tmp.dir, "b.webp"), Buffer.concat([WEBP_HEADER, Buffer.alloc(64)]));
  const { deps } = depsFor("fine", true);
  assert.equal((await lookAtImage({ path: "a.jpg", question: "q" }, tmp.dir, deps)).verdict, "fine");
  assert.equal((await lookAtImage({ path: "b.webp", question: "q" }, tmp.dir, deps)).verdict, "fine");
});

test("look_at_image refuses a missing file and a directory", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  mkdirSync(join(tmp.dir, "folder.png"));
  const { deps, calls } = depsFor("ok", true);
  await assert.rejects(lookAtImage({ path: "nothere.png", question: "q" }, tmp.dir, deps));
  await assert.rejects(lookAtImage({ path: "folder.png", question: "q" }, tmp.dir, deps), /not a file/);
  assert.deepEqual(calls.events, []);
});

test("look_at_image refuses an empty question", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const { deps, calls } = depsFor("ok", true);
  await assert.rejects(lookAtImage({ path: "p.png", question: "   " }, tmp.dir, deps), /question/);
  assert.deepEqual(calls.events, []);
});

test("look_at_image caps the verdict at 600 characters", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const long = "The oval is clearly visible. ".repeat(100);
  const { deps } = depsFor(long, true);
  const result = await lookAtImage({ path: "p.png", question: "Does this show an oval?" }, tmp.dir, deps);
  assert.equal(VERDICT_MAX_CHARS, 600);
  assert.ok(result.verdict.length <= 600, `verdict is ${result.verdict.length} characters`);
  assert.ok(result.verdict.endsWith("…"), "a cut verdict ends with an ellipsis");
});

test("look_at_image leaves a short verdict unchanged", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const { deps } = depsFor("Yes, an oval with SD inside.", true);
  const result = await lookAtImage({ path: "p.png", question: "q" }, tmp.dir, deps);
  assert.equal(result.verdict, "Yes, an oval with SD inside.");
});

test("look_at_image sends the image as base64 with the question", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  const bytes = pngFile(2048);
  writeFileSync(join(tmp.dir, "p.png"), bytes);
  const { deps, calls } = depsFor("ok", true);
  await lookAtImage({ path: "p.png", question: "Does this show an oval with the letters SD?" }, tmp.dir, deps);
  assert.deepEqual(calls.images, [2048]);
  assert.deepEqual(calls.questions, ["Does this show an oval with the letters SD?"]);
});

test("look_at_image does not swap the main model when both fit", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const { deps, calls } = depsFor("ok", true);
  const result = await lookAtImage({ path: "p.png", question: "q" }, tmp.dir, deps);
  assert.deepEqual(calls.events, ["fits:true", "describe"]);
  assert.equal(result.timings.swapped, false);
  assert.equal(result.timings.swapOutMs, 0);
  assert.equal(result.timings.swapInMs, 0);
});

test("look_at_image unloads the main model, calls, then reloads it when both do not fit", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const { deps, calls } = depsFor("an oval with SD", false, ["qwen4:35b-a3b"]);
  const result = await lookAtImage({ path: "p.png", question: "q" }, tmp.dir, deps);
  assert.deepEqual(calls.events, ["fits:true", "unload", "describe", "reload:qwen4:35b-a3b"]);
  assert.equal(result.timings.swapped, true);
  assert.equal(typeof result.timings.swapOutMs, "number");
  assert.equal(typeof result.timings.callMs, "number");
  assert.equal(typeof result.timings.swapInMs, "number");
});

test("look_at_image reloads the main model even when the vision call fails", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const { deps, calls } = depsFor(new Error("Ollama is busy"), false, ["qwen4:35b-a3b"]);
  await assert.rejects(lookAtImage({ path: "p.png", question: "q" }, tmp.dir, deps), /busy/);
  assert.deepEqual(calls.events, ["fits:true", "unload", "describe", "reload:qwen4:35b-a3b"]);
});

test("look_at_image passes an empty list to reload when nothing was resident", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "p.png"), pngFile());
  const { deps, calls } = depsFor("ok", false, []);
  await lookAtImage({ path: "p.png", question: "q" }, tmp.dir, deps);
  assert.deepEqual(calls.events, ["fits:true", "unload", "describe", "reload:"]);
});

test("look_at_image is registered as a read-only tool", () => {
  const tool = createTools().find((candidate) => candidate.name === "look_at_image");
  assert.ok(tool, "look_at_image is registered");
  assert.equal(tool.sideEffect, "none");
  const action = tool.action({ path: "p.png", question: "q" }, {} as ToolContext);
  assert.equal(action.kind, "read");
  assert.equal(action.risk, "low");
  assert.equal(action.ownerAct, false);
  assert.deepEqual(action.effects.files, ["p.png"]);
});

test("look_at_image tool run refuses an outside path before any model call", async (t) => {
  const tmp = workspace();
  t.after(tmp.cleanup);
  const tool = createTools().find((candidate) => candidate.name === "look_at_image");
  assert.ok(tool);
  const ctx = {
    workspace: { id: "w", name: "w", path: tmp.dir, isGit: false, private: false, createdAt: 0 },
    sessionId: "s",
    runId: "r",
    privateMode: false,
    callbacks: {} as ToolContext["callbacks"],
  } as ToolContext;
  await assert.rejects(tool.run({ path: "../x.png", question: "q" }, ctx), /relative to the workspace|outside the workspace/);
});
