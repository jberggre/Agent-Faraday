// What the first try on a real computer found: workflows without checkpoints, refusals the model argued with, claims of
// pictures that were never made, and private chats that kept copies and could not be deleted.
import assert from "node:assert/strict";
import { existsSync, mkdirSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { DEFAULT_PICTURE_SETTINGS, pictureDirFor, writePictureSettings } from "../packages/kernel/src/pictureComfy.ts";
import { falsePictureClaim, NO_PICTURE_LINE } from "../packages/kernel/src/pictureClaims.ts";
import { startFakeComfy, type FakeComfyOptions } from "./helpers/fakeComfy.ts";
import { scriptedRun, type Reply } from "./helpers/scriptedRun.ts";
import { tempDir } from "./helpers.ts";

const workflow = JSON.stringify({
  "1": { class_type: "CLIPTextEncode", inputs: { text: "x" } },
  "2": { class_type: "SaveImage", inputs: { images: ["1", 0] } },
});
const draw = (workflowName?: string): Reply => ({ calls: [{ name: "make_picture", arguments: { prompt: "a red bicycle", ...(workflowName ? { workflow: workflowName } : {}) } }] });

async function chatWithPictures(t: Parameters<typeof scriptedRun>[0], options: FakeComfyOptions = {}) {
  const comfy = await startFakeComfy(options);
  t.after(() => comfy.close());
  const chat = await scriptedRun(t);
  const configDir = chat.service.config.configDir;
  writePictureSettings(configDir, { ...DEFAULT_PICTURE_SETTINGS, enabled: true, confirmed: true, url: comfy.url });
  mkdirSync(join(pictureDirFor(configDir), "workflows"), { recursive: true });
  const saved = (name: string, text: string) => writeFileSync(join(pictureDirFor(configDir), "workflows", `${name}.json`), text);
  saved("mine", workflow);
  saved("odd", workflow.replace("SaveImage", "SaveImage").replace('"2":', '"3":{"class_type":"Odd","inputs":{}},"2":'));
  const record = (sessionId: string) => JSON.parse(chat.service.store.listArtifacts(sessionId).find((a) => (a.kind as string) === "picture")!.body) as { state: string; error?: string; note?: string; id: string };
  return { comfy, chat, configDir, record };
}

test("a workflow of the owner's own needs no checkpoint; the default picture says it does", async (t) => {
  const { chat, comfy, record } = await chatWithPictures(t, { checkpoints: [] });
  const own = await chat.run([draw("mine"), { text: "Done." }], { route: "private" });
  assert.equal(record(own.sessionId).state, "done", record(own.sessionId).error);
  const plain = await chat.run([draw()], { route: "private" });
  assert.match(plain.result.text, /^No picture was made\. ComfyUI has no checkpoint/);
  assert.equal(comfy.submitted.length, 1);
});

test("a refused workflow ends the run with a plain line, so the model cannot go round it", async (t) => {
  const { chat } = await chatWithPictures(t);
  const out = await chat.run([draw("odd"), { calls: [{ name: "fs_list", arguments: {} }] }], { route: "private" });
  assert.equal(out.requests.length, 1);
  assert.match(out.result.text, /^No picture was made\. The workflow uses the node Odd/);
});

test("a claim of a picture that was not made does not stand", async (t) => {
  const { chat } = await chatWithPictures(t);
  const out = await chat.run([{ text: "The picture is made and shown in the chat." }], { mode: "ask", text: "Draw me a red bicycle" });
  assert.equal(out.result.text, `The picture is made and shown in the chat.\n\n${NO_PICTURE_LINE}`);
  const honest = await chat.run([{ text: "No picture has been made yet. What should it show?" }], { mode: "ask", text: "Draw something" });
  assert.match(honest.result.text, /What should it show/);
  for (const claim of ["Here is your picture!", "I've created a new image of the bicycle.", "The updated picture is ready."]) assert.ok(falsePictureClaim(claim, "", true), claim);
  assert.equal(falsePictureClaim("The Docker image is ready.", "Build the container", false), false);
});

test("an answer that only talks about images is left as it is", async (t) => {
  const { chat } = await chatWithPictures(t);
  const answers = [
    "Here is how to resize an image with Pillow:\n```python\nfrom PIL import Image\nImage.open('a.png').resize((10, 10)).save('b.png')\n```",
    "An image is created with `docker build`. A container is a running copy of it.",
    "Here is the image processing code. The image is created by the Image.new call.",
    "I created the image class in picture.py.\n```\n# Here is your picture\n```",
  ];
  for (const text of answers) {
    const out = await chat.run([{ text }], { mode: "ask", text: "How do I resize an image in Python?" });
    assert.equal(out.result.text, text);
  }
});

test("with pictures off, no answer gets the picture note", async (t) => {
  const chat = await scriptedRun(t);
  const out = await chat.run([{ text: "Here is your picture!" }], { mode: "ask", text: "Draw me a red bicycle" });
  assert.equal(out.result.text, "Here is your picture!");
});

test("a private chat leaves no temporary copy in ComfyUI, and can be deleted with its pictures", async (t) => {
  const comfyRoot = tempDir();
  t.after(comfyRoot.cleanup);
  const temp = join(comfyRoot.dir, "temp");
  mkdirSync(temp);
  const { chat, configDir, record } = await chatWithPictures(t, { tempDir: temp, argv: ["main.py", "--base-directory", comfyRoot.dir] });
  const out = await chat.run([draw(), { text: "Done." }], { route: "private" });
  assert.equal(record(out.sessionId).note, undefined);
  assert.deepEqual(readdirSync(temp), []);
  const file = join(pictureDirFor(configDir), `${record(out.sessionId).id}.png`);
  assert.ok(existsSync(file));

  const server = await createFaradayServer({ dataDir: chat.dataDir, port: 0, token: "t", startScheduler: false, allowSharedDataDir: true });
  t.after(() => server.close());
  const call = (method: string, path: string, body?: unknown) =>
    fetch(`${server.url.replace(/\/$/, "")}/api${path}`, { method, headers: { authorization: "Bearer t" }, ...(body ? { body: JSON.stringify(body) } : {}) });
  assert.equal((await call("DELETE", `/sessions/${out.sessionId}`)).status, 409, "tidying up never removes a chat with something in it");

  // The card's button renders without asking a model.
  const before = out.requests.length;
  assert.equal((await call("POST", "/pictures/make", { sessionId: out.sessionId, prompt: "a blue bicycle" })).status, 202);
  const pictures = async () => ((await (await call("GET", `/sessions/${out.sessionId}`)).json()) as { artifacts: Array<{ kind: string }> }).artifacts.filter((a) => a.kind === "picture").length;
  for (let i = 0; i < 100 && (await pictures()) < 2; i++) await new Promise((r) => setTimeout(r, 100));
  assert.equal(await pictures(), 2);
  assert.equal(out.requests.length, before);

  // "Change it", twice over: each starts from the description of the picture before it, and no model is asked.
  const prompts = () => chat.service.store.listArtifacts(out.sessionId).filter((a) => (a.kind as string) === "picture").map((a) => (JSON.parse(a.body) as { prompt: string }).prompt);
  let previous = "a teapot on a windowsill.";
  for (const [count, change] of [[3, "make the teapot blue"], [4, "add steam"]] as const) {
    assert.equal((await call("POST", "/pictures/make", { sessionId: out.sessionId, prompt: previous, change })).status, 202);
    for (let i = 0; i < 100 && (await pictures()) < count; i++) await new Promise((r) => setTimeout(r, 100));
    previous = prompts().find((prompt) => prompt.endsWith(change))!;
  }
  assert.equal(previous, "a teapot on a windowsill. make the teapot blue. add steam");
  assert.equal(out.requests.length, before);
  assert.equal((await call("POST", "/pictures/make", { sessionId: out.sessionId, prompt: "x".repeat(995), change: "bluer" })).status, 400);

  assert.equal((await call("DELETE", `/sessions/${out.sessionId}?everything=1`)).status, 200);
  assert.equal(existsSync(file), false);
  assert.equal(readdirSync(pictureDirFor(configDir)).filter((name) => name.startsWith("pic-")).length, 0);
  assert.equal((await call("GET", `/sessions/${out.sessionId}`)).status, 404);
});
