// Safety of the picture feature: other programs' work, what a workflow may do, and the picture file route.
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { checkWorkflow, createComfyClient, DEFAULT_PICTURE_SETTINGS, applyPrompt, type ApiWorkflow } from "../packages/kernel/src/pictureComfy.ts";
import { activePicture, makePicture, stopPicture, type RenderDeps } from "../packages/kernel/src/pictureRender.ts";
import { PNG_BYTES, startFakeComfy, type FakeComfyOptions } from "./helpers/fakeComfy.ts";

const ON = { ...DEFAULT_PICTURE_SETTINGS, enabled: true, confirmed: true };
const scratch = (): string => mkdtempSync(join(tmpdir(), "faraday-picsafe-"));
const graph = (extra: ApiWorkflow = {}): ApiWorkflow => ({
  "1": { class_type: "CLIPTextEncode", inputs: { text: "x" } },
  "2": { class_type: "SaveImage", inputs: { filename_prefix: "../../elsewhere/x", images: ["1", 0] } },
  ...extra,
});

/** Starts a picture and presses Stop once it is rendering. */
async function stopWhileRendering(options: FakeComfyOptions) {
  const comfy = await startFakeComfy({ ticksPerJob: 50, ...options });
  const root = scratch();
  let ticks = 0;
  const deps: RenderDeps = {
    comfy: createComfyClient(comfy.url),
    pictureDir: join(root, "pictures"),
    settings: ON,
    sleep: async () => {
      ticks += 1;
      if (ticks === 3) stopPicture(activePicture()!.id);
      // A website render arrives behind our own job.
      if (ticks === 1) await fetch(`${comfy.url}/prompt`, { method: "POST", body: JSON.stringify({ prompt: {}, client_id: "web" }) });
    },
  };
  const record = await makePicture({ prompt: "a tree" }, deps);
  const state = comfy.queueState();
  await comfy.close();
  rmSync(root, { recursive: true, force: true });
  return { record, log: comfy.log, state, website: comfy.submitted[1]!.id, own: comfy.submitted[0]!.id };
}

test("Stop never interrupts a render that starts between the check and the interrupt", async () => {
  const out = await stopWhileRendering({ swapBeforeInterrupt: true });
  assert.equal(out.state.running, out.website);
  assert.deepEqual(out.log.filter((l) => l.startsWith("interrupt")), []);
});

test("Stop sends no interrupt to a ComfyUI that cannot aim it, and says the job goes on", async () => {
  const out = await stopWhileRendering({ version: "0.3.56" });
  assert.deepEqual(out.log.filter((l) => l.startsWith("interrupt")), []);
  assert.equal(out.record.state, "stopped");
  assert.match(out.record.error ?? "", /finish in ComfyUI/);
});

test("a redirect never carries the prompt anywhere else", async () => {
  const seen: string[] = [];
  const other = createServer((req, res) => {
    seen.push(String(req.url));
    res.end(JSON.stringify({ prompt_id: "p" }));
  });
  await new Promise<void>((r) => other.listen(0, "127.0.0.1", r));
  const port = (other.address() as { port: number }).port;
  const first = createServer((_req, res) => void res.writeHead(307, { location: `http://127.0.0.1:${port}/away` }).end());
  await new Promise<void>((r) => first.listen(0, "127.0.0.1", r));
  const url = `http://127.0.0.1:${(first.address() as { port: number }).port}`;
  await assert.rejects(createComfyClient(url).submit(graph(), "c"));
  await new Promise<void>((r) => first.close(() => r()));
  await new Promise<void>((r) => other.close(() => r()));
  assert.deepEqual(seen, []);
});

test("a workflow may only use picture nodes, plain input files and Faraday's own file name", () => {
  assert.equal(checkWorkflow(graph()), null);
  assert.match(checkWorkflow(graph({ "3": { class_type: "LoadImageFromUrl", inputs: { url: "http://x" } } })) ?? "", /LoadImageFromUrl/);
  assert.equal(checkWorkflow(graph({ "3": { class_type: "MyNode", inputs: {} } }), ["MyNode"]), null);
  assert.equal(checkWorkflow(graph({ "3": { class_type: "LoadImage", inputs: { image: "face.png" } } })), null);
  for (const image of ["../secret.png", "/etc/x.png", "a.png [output]", ["1", 0]]) {
    assert.match(checkWorkflow(graph({ "3": { class_type: "LoadImage", inputs: { image } } })) ?? "", /image file/);
  }
  assert.equal(applyPrompt(graph(), "y")["2"]!.inputs.filename_prefix, "faraday");
});

test("the model cannot name a workflow file outside the workflows folder", async () => {
  const comfy = await startFakeComfy();
  const root = scratch();
  const pictureDir = join(root, "pictures");
  mkdirSync(join(pictureDir, "workflows"), { recursive: true });
  writeFileSync(join(root, "planted.json"), JSON.stringify(graph()));
  const record = await makePicture({ prompt: "x", workflow: "../../planted" }, { comfy: createComfyClient(comfy.url), pictureDir, settings: ON, pollMs: 1 });
  await comfy.close();
  rmSync(root, { recursive: true, force: true });
  assert.equal(record.state, "failed");
  assert.equal(comfy.submitted.length, 0);
});

test("the file route serves only real PNG files, never what a link points at", async () => {
  const { pictureFileBytes } = await import("../apps/daemon/src/pictureRoutes.ts");
  const root = scratch();
  const pictureDir = join(root, "pictures");
  mkdirSync(pictureDir, { recursive: true });
  writeFileSync(join(root, "key.txt"), "secret");
  writeFileSync(join(root, "real.png"), PNG_BYTES);
  symlinkSync(join(root, "key.txt"), join(pictureDir, "pic-aaaaaaaaaaaa.png"));
  symlinkSync(join(root, "real.png"), join(pictureDir, "pic-bbbbbbbbbbbb.png"));
  writeFileSync(join(pictureDir, "pic-cccccccccccc.png"), "not a picture");
  const service = { config: { configDir: join(root, "config") } } as unknown as Parameters<typeof pictureFileBytes>[0];
  for (const name of ["pic-aaaaaaaaaaaa.png", "pic-bbbbbbbbbbbb.png", "pic-cccccccccccc.png"]) assert.equal(pictureFileBytes(service, name), null, name);
  rmSync(root, { recursive: true, force: true });
});
