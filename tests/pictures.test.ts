// Pictures with ComfyUI: settings, workflows, the queue wait, Stop and the time limit, against a stand-in ComfyUI.
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import {
  applyPrompt,
  checkWorkflow,
  createComfyClient,
  defaultWorkflow,
  isLoopbackUrl,
  listCheckpoints,
  listWorkflowFiles,
  readPictureSettings,
  writePictureSettings,
  DEFAULT_PICTURE_SETTINGS,
  type ApiWorkflow,
} from "../packages/kernel/src/pictureComfy.ts";
import { activePicture, makePicture, stopPicture, type RenderDeps } from "../packages/kernel/src/pictureRender.ts";
import { DEFAULT_FAST_ENGINE, FastLocalAdapter, releaseForRender, withOllama } from "../packages/kernel/src/fastEngine.ts";
import { PNG_BYTES, startFakeComfy } from "./helpers/fakeComfy.ts";

function scratch(): { root: string; configDir: string; pictureDir: string } {
  const root = mkdtempSync(join(tmpdir(), "faraday-pictures-"));
  const configDir = join(root, "config");
  mkdirSync(configDir, { recursive: true });
  return { root, configDir, pictureDir: join(root, "pictures") };
}

/** A fake clock: each wait moves it on, so the time limit can be tested without waiting. */
function clock(): { now: () => number; sleep: (ms: number) => Promise<void> } {
  let t = 1_000_000;
  return { now: () => t, sleep: async (ms) => void (t += Math.max(ms, 1000)) };
}

const ON = { ...DEFAULT_PICTURE_SETTINGS, enabled: true, confirmed: true };

test("only a loopback address is accepted", () => {
  assert.equal(isLoopbackUrl("http://127.0.0.1:8188"), true);
  assert.equal(isLoopbackUrl("http://localhost:8188"), true);
  assert.equal(isLoopbackUrl("http://[::1]:8188"), true);
  assert.equal(isLoopbackUrl("http://10.0.1.34:8188"), false);
  assert.equal(isLoopbackUrl("https://example.com"), false);
  assert.equal(isLoopbackUrl("not a url"), false);
});

test("pictures are off until the address has been confirmed", () => {
  const { configDir, root } = scratch();
  try {
    assert.equal(readPictureSettings(configDir).enabled, false);
    // Enabled on disk but never confirmed: still off.
    writeFileSync(join(configDir, "pictures.json"), JSON.stringify({ enabled: true, url: "http://127.0.0.1:8188" }));
    assert.equal(readPictureSettings(configDir).enabled, false);
    // A remote address on disk is replaced with the default.
    writeFileSync(join(configDir, "pictures.json"), JSON.stringify({ enabled: true, confirmed: true, url: "http://10.0.0.5:8188", timeLimitMinutes: 999 }));
    const read = readPictureSettings(configDir);
    assert.equal(read.url, "http://127.0.0.1:8188");
    assert.equal(read.enabled, true);
    assert.equal(read.timeLimitMinutes, 30);
    writePictureSettings(configDir, { ...read, enabled: false });
    assert.equal(readPictureSettings(configDir).enabled, false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the default workflow uses only nodes that ComfyUI lists, and the first checkpoint", async () => {
  const comfy = await startFakeComfy({ checkpoints: ["a.safetensors"], omitSamplerChoices: true });
  try {
    const info = await createComfyClient(comfy.url).objectInfo();
    assert.deepEqual(listCheckpoints(info), ["a.safetensors"]);
    const wf = defaultWorkflow({ objectInfo: info, checkpoint: "a.safetensors", prompt: "a red bicycle" });
    assert.ok(wf);
    assert.equal(wf["1"]!.inputs.ckpt_name, "a.safetensors");
    // The sampler is picked from what this ComfyUI lists, not assumed.
    assert.equal(wf["5"]!.inputs.sampler_name, "ddim");
    assert.equal(wf["2"]!.inputs.text, "a red bicycle");
    assert.equal(defaultWorkflow({ objectInfo: {}, checkpoint: "x", prompt: "x" }), null);
  } finally {
    await comfy.close();
  }
});

test("a workflow file must be API format with a prompt and a save node", () => {
  assert.match(checkWorkflow({ "1": { class_type: "SaveImage", inputs: {} } }) ?? "", /prompt node/);
  assert.match(checkWorkflow({ "1": { class_type: "CLIPTextEncode", inputs: {} } }) ?? "", /Save Image/);
  assert.match(checkWorkflow({ nodes: [] }) ?? "", /API format/);
  assert.equal(checkWorkflow({ "1": { class_type: "CLIPTextEncode", inputs: {} }, "2": { class_type: "SaveImage", inputs: {} } }), null);
});

test("the prompt goes into the text node that feeds the sampler's positive input", () => {
  const wf: ApiWorkflow = {
    "1": { class_type: "CLIPTextEncode", inputs: { text: "old positive" } },
    "2": { class_type: "CLIPTextEncode", inputs: { text: "negative words" } },
    "3": { class_type: "KSampler", inputs: { positive: ["1", 0], negative: ["2", 0], seed: 1 } },
  };
  const next = applyPrompt(wf, "new prompt");
  assert.equal(next["1"]!.inputs.text, "new prompt");
  assert.equal(next["2"]!.inputs.text, "negative words");
  assert.equal(wf["1"]!.inputs.text, "old positive", "the saved workflow is not changed");
});

test("off means no call to ComfyUI at all", async () => {
  const comfy = await startFakeComfy();
  const { pictureDir, root } = scratch();
  try {
    const c = clock();
    const record = await makePicture({ prompt: "a cat" }, { comfy: createComfyClient(comfy.url), pictureDir, settings: DEFAULT_PICTURE_SETTINGS, now: c.now, sleep: c.sleep });
    assert.equal(record.state, "failed");
    assert.match(record.error ?? "", /Pictures are off/);
    assert.equal(comfy.submitted.length, 0);
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("a picture waits behind another job, then is saved and shown", async () => {
  const comfy = await startFakeComfy({ initial: [["web-1", "running", "other"], ["web-2", "pending", "other"]], ticksPerJob: 2 });
  const { pictureDir, root } = scratch();
  const stages: string[] = [];
  try {
    const c = clock();
    const deps: RenderDeps = { comfy: createComfyClient(comfy.url), pictureDir, settings: ON, now: c.now, sleep: async (ms) => { stages.push(activePicture()?.stage ?? "none"); await c.sleep(ms); } };
    const record = await makePicture({ prompt: "a red bicycle" }, deps);
    assert.equal(record.state, "done", record.error);
    assert.ok(record.file?.endsWith(".png"));
    assert.ok(stages.some((s) => s.includes("waiting")), `saw stages: ${stages.join(" | ")}`);
    const saved = readFileSync(join(pictureDir, record.file!));
    assert.deepEqual(saved, PNG_BYTES);
    assert.equal(JSON.parse(readFileSync(join(pictureDir, `${record.id}.json`), "utf8")).prompt, "a red bicycle");
    // Other people's jobs were never touched.
    assert.deepEqual(comfy.log.filter((l) => /interrupt|delete/.test(l)), []);
    assert.equal(activePicture(), null);
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("Stop removes only Faraday's own waiting job", async () => {
  const comfy = await startFakeComfy({ initial: [["web-1", "running", "other"]], ticksPerJob: 50 });
  const { pictureDir, root } = scratch();
  try {
    const c = clock();
    let stopped = false;
    const deps: RenderDeps = {
      comfy: createComfyClient(comfy.url),
      pictureDir,
      settings: ON,
      now: c.now,
      sleep: async (ms) => {
        const active = activePicture();
        if (active && !stopped) {
          stopped = true;
          assert.equal(stopPicture("pic-000000000000"), false, "an id that is not running cannot be stopped");
          assert.equal(stopPicture(active.id), true);
        }
        await c.sleep(ms);
      },
    };
    const record = await makePicture({ prompt: "a tree" }, deps);
    assert.equal(record.state, "stopped");
    assert.equal(comfy.log.filter((l) => l.startsWith("delete")).length, 1);
    assert.equal(comfy.log.filter((l) => l.startsWith("interrupt")).length, 0);
    assert.equal(comfy.queueState().running, "web-1", "the website's render keeps running");
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("Stop interrupts only when Faraday's own job is the one running", async () => {
  const comfy = await startFakeComfy({ ticksPerJob: 50 });
  const { pictureDir, root } = scratch();
  try {
    const c = clock();
    let ticks = 0;
    const deps: RenderDeps = {
      comfy: createComfyClient(comfy.url),
      pictureDir,
      settings: ON,
      now: c.now,
      sleep: async (ms) => {
        ticks += 1;
        if (ticks === 3) stopPicture(activePicture()!.id);
        await c.sleep(ms);
      },
    };
    const record = await makePicture({ prompt: "a tree" }, deps);
    assert.equal(record.state, "stopped");
    assert.equal(comfy.log.filter((l) => l.startsWith("interrupt")).length, 1);
    assert.equal(comfy.log.filter((l) => l.startsWith("delete")).length, 0);
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("the time limit cancels the picture and says so", async () => {
  const comfy = await startFakeComfy({ ticksPerJob: 500 });
  const { pictureDir, root } = scratch();
  try {
    const c = clock();
    const record = await makePicture({ prompt: "a tree" }, { comfy: createComfyClient(comfy.url), pictureDir, settings: { ...ON, timeLimitMinutes: 1 }, now: c.now, sleep: c.sleep });
    assert.equal(record.state, "failed");
    assert.match(record.error ?? "", /1-minute limit/);
    assert.equal(comfy.log.filter((l) => l.startsWith("interrupt")).length, 1);
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("clear errors: not answering, no models, a failed render", async () => {
  const { pictureDir, root } = scratch();
  try {
    const c = clock();
    const closed = await makePicture({ prompt: "x" }, { comfy: createComfyClient("http://127.0.0.1:9"), pictureDir, settings: ON, now: c.now, sleep: c.sleep });
    assert.match(closed.error ?? "", /not answering at http:\/\/127\.0\.0\.1:9/);

    const none = await startFakeComfy({ checkpoints: [] });
    const noModels = await makePicture({ prompt: "x" }, { comfy: createComfyClient(none.url), pictureDir, settings: ON, now: c.now, sleep: c.sleep });
    assert.match(noModels.error ?? "", /no checkpoint for the default picture/);
    await none.close();

    const bad = await startFakeComfy({ failNext: true });
    const failed = await makePicture({ prompt: "x" }, { comfy: createComfyClient(bad.url), pictureDir, settings: ON, now: c.now, sleep: c.sleep });
    assert.equal(failed.state, "failed");
    assert.match(failed.error ?? "", /reported an error/);
    await bad.close();
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a second picture is refused while one is being made", async () => {
  const comfy = await startFakeComfy({ ticksPerJob: 500 });
  const { pictureDir, root } = scratch();
  try {
    const deps: RenderDeps = { comfy: createComfyClient(comfy.url), pictureDir, settings: ON, pollMs: 5 };
    const first = makePicture({ prompt: "first" }, deps);
    await new Promise((r) => setTimeout(r, 50));
    const second = await makePicture({ prompt: "second" }, deps);
    assert.match(second.error ?? "", /already being made/);
    stopPicture(activePicture()!.id);
    assert.equal((await first).state, "stopped");
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("a workflow file the owner saved is used with the new prompt", async () => {
  const comfy = await startFakeComfy();
  const { pictureDir, root } = scratch();
  try {
    mkdirSync(join(pictureDir, "workflows"), { recursive: true });
    writeFileSync(
      join(pictureDir, "workflows", "mine.json"),
      JSON.stringify({
        "1": { class_type: "CheckpointLoaderSimple", inputs: { ckpt_name: "other.safetensors" } },
        "2": { class_type: "CLIPTextEncode", inputs: { text: "stand-in words", clip: ["1", 1] } },
        "3": { class_type: "KSampler", inputs: { positive: ["2", 0], seed: 5 } },
        "4": { class_type: "SaveImage", inputs: { images: ["3", 0] } },
      }),
    );
    assert.deepEqual(listWorkflowFiles(pictureDir), ["mine"]);
    const c = clock();
    const record = await makePicture({ prompt: "a lighthouse", workflow: "mine" }, { comfy: createComfyClient(comfy.url), pictureDir, settings: ON, now: c.now, sleep: c.sleep });
    assert.equal(record.state, "done", record.error);
    assert.equal((comfy.submitted[0]!.workflow["2"] as { inputs: { text: string } }).inputs.text, "a lighthouse");
    assert.equal(record.workflow, "mine");
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("the daemon routes: status, confirm once, refuse a remote address, stop only Faraday's own", async () => {
  const { routePictures, pictureFileBytes } = await import("../apps/daemon/src/pictureRoutes.ts");
  const comfy = await startFakeComfy();
  const { configDir, pictureDir, root } = scratch();
  const service = { config: { configDir } } as unknown as Parameters<typeof routePictures>[0];
  try {
    const off = await routePictures(service, "GET", ["api", "pictures", "status"], {});
    assert.equal(off?.body.enabled, false);
    assert.equal(off?.body.comfyOnline, false);

    const remote = await routePictures(service, "POST", ["api", "pictures", "settings"], { url: "http://10.0.1.34:8188", enabled: true });
    assert.equal(remote?.status, 400);

    const noAnswer = await routePictures(service, "POST", ["api", "pictures", "settings"], { url: "http://127.0.0.1:9", enabled: true });
    assert.equal(noAnswer?.status, 400);
    assert.match(String(noAnswer?.body.error), /not answering/);

    const on = await routePictures(service, "POST", ["api", "pictures", "settings"], { url: comfy.url, enabled: true });
    assert.equal(on?.status, 200);
    assert.equal(on?.body.enabled, true);
    assert.deepEqual(on?.body.checkpoints, ["sd15-basic.safetensors", "other.safetensors"]);

    const stop = await routePictures(service, "POST", ["api", "pictures", "stop"], { id: "pic-aaaaaaaaaaaa" });
    assert.deepEqual(stop?.body, { stopped: false });

    // A picture on disk is served by its id only; anything else is refused.
    mkdirSync(pictureDir, { recursive: true });
    writeFileSync(join(pictureDir, "pic-abcdef123456.png"), PNG_BYTES);
    assert.deepEqual(pictureFileBytes(service, "pic-abcdef123456.png"), PNG_BYTES);
    assert.equal(pictureFileBytes(service, "../config.json"), null);
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test("the make_picture tool returns a picture card, and shows the setup card when pictures are off", async () => {
  const { createTools } = await import("../packages/kernel/src/tools.ts");
  const tool = createTools().find((t) => t.name === "make_picture");
  assert.ok(tool, "make_picture is in the tool list");
  const off = await tool.run({ prompt: "a boat" }, { callbacks: { makePicture: async () => ({ id: "pic-111111", prompt: "a boat", workflow: "default", width: 0, height: 0, seconds: 0, state: "failed", error: "Pictures are off." }) } } as never);
  assert.equal(off.ok, false);
  assert.equal(off.artifact?.kind, "picture");
  assert.equal(JSON.parse(off.artifact!.body).state, "failed");
});

const workflow = (extra: ApiWorkflow = {}): string =>
  JSON.stringify({
    "1": { class_type: "CheckpointLoaderSimple", inputs: { ckpt_name: "a.safetensors" } },
    "2": { class_type: "CLIPTextEncode", inputs: { text: "x", clip: ["1", 1] } },
    "3": { class_type: "SaveImage", inputs: { images: ["2", 0], filename_prefix: "mine" } },
    ...extra,
  });

async function run(options: Parameters<typeof startFakeComfy>[0], input: { prompt: string; workflow?: string }, more: Partial<RenderDeps>, files: Record<string, string> = {}) {
  const comfy = await startFakeComfy(options);
  const { pictureDir, root } = scratch();
  mkdirSync(join(pictureDir, "workflows"), { recursive: true });
  for (const [name, text] of Object.entries(files)) writeFileSync(join(pictureDir, name), text);
  try {
    const c = clock();
    const record = await makePicture(input, { comfy: createComfyClient(comfy.url), pictureDir, settings: ON, now: c.now, sleep: c.sleep, ...more });
    return { record, comfy };
  } finally {
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  }
}

test("a workflow name cannot reach a file outside the workflows folder, and no file text is passed on", async () => {
  const outside = await run({}, { prompt: "x", workflow: "../../outside" }, {}, { "../outside.json": workflow() });
  assert.match(outside.record.error ?? "", /no workflow file named/);
  assert.equal(outside.comfy.submitted.length, 0);
  const broken = await run({}, { prompt: "x", workflow: "bad" }, {}, { "workflows/bad.json": "hunter2-secret {" });
  assert.equal(broken.record.state, "failed");
  assert.doesNotMatch(broken.record.error ?? "", /hunter2/);
});

test("online nodes are never run, and a private chat runs only the nodes that come with ComfyUI", async () => {
  const extraNodes = { Online: { api_node: true, python_module: "comfy_api_nodes.x" }, Added: { python_module: "custom_nodes.x" } };
  const files = {
    "workflows/online.json": workflow({ "9": { class_type: "Online", inputs: {} } }),
    "workflows/added.json": workflow({ "9": { class_type: "Added", inputs: {} } }),
  };
  const allowed = { ...ON, allowedNodes: ["Online", "Added"] };
  const online = await run({ extraNodes }, { prompt: "x", workflow: "online" }, { settings: allowed }, files);
  assert.match(online.record.error ?? "", /online service/);
  assert.equal((await run({ extraNodes }, { prompt: "x", workflow: "added" }, { settings: allowed }, files)).record.state, "done");
  const closed = await run({ extraNodes }, { prompt: "x", workflow: "added" }, { privateChat: true, settings: allowed }, files);
  assert.match(closed.record.error ?? "", /does not come with ComfyUI/);
  assert.equal(closed.comfy.submitted.length, 0);
});

test("a private chat's picture is a temporary file, and its job is taken out of ComfyUI's history", async () => {
  const { record, comfy } = await run({}, { prompt: "my house" }, { privateChat: true });
  assert.equal(record.state, "done", record.error);
  const types = Object.values(comfy.submitted[0]!.workflow as ApiWorkflow).map((node) => node.class_type);
  assert.ok(types.includes("PreviewImage") && !types.includes("SaveImage"));
  assert.ok(comfy.log.includes(`forget ${comfy.submitted[0]!.id}`));
  const open = await run({}, { prompt: "a boat" }, {});
  assert.ok(!open.comfy.log.some((line) => line.startsWith("forget")));
});

test("the run's own Stop stops the picture, also while the card is being freed", async () => {
  const early = new AbortController();
  const before = await run({}, { prompt: "x" }, { signal: early.signal, letGo: async () => early.abort() });
  assert.equal(before.record.state, "stopped");
  assert.equal(before.comfy.submitted.length, 0);
  const later = new AbortController();
  let polls = 0;
  const during = await run({ ticksPerJob: 500 }, { prompt: "x" }, { signal: later.signal, sleep: async () => void (++polls === 3 && later.abort()) });
  assert.equal(during.record.state, "stopped");
  assert.equal(during.comfy.log.filter((line) => line.startsWith("interrupt")).length, 1);
});

test("a website render that starts just before the interrupt is left running", async () => {
  const comfy = await startFakeComfy({ initial: [["web-1", "running", "other"]], ticksPerJob: 500 });
  try {
    // Older knowledge of the queue: Faraday asks to stop its own job after ComfyUI has moved on to another one.
    await createComfyClient(comfy.url).interrupt("faraday-finished-job");
    assert.equal(comfy.queueState().running, "web-1");
  } finally {
    await comfy.close();
  }
});

test("freeing the card leaves alone what another program loaded or is using", async () => {
  const state = { ready: true, busy: false, loaded: true };
  const seen: string[] = [];
  const fake = createServer((req, res) => {
    const send = (body: unknown): void => void res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(body));
    if (req.url === "/running") return send({ running: state.loaded ? [{ model: "main", state: state.ready ? "ready" : "starting" }] : [] });
    if (req.url === "/upstream/main/slots") return send([{ is_processing: false }, { is_processing: state.busy }]);
    if (req.url === "/api/ps") return send({ models: [{ name: "mine:latest" }, { name: "website:latest" }] });
    let body = "";
    req.on("data", (chunk) => (body += String(chunk)));
    req.on("end", () => {
      seen.push(req.url === "/api/generate" ? `unload ${(JSON.parse(body) as { model: string }).model}` : `${req.method} ${req.url}`);
      if (req.url === "/api/models/unload/main") state.loaded = false;
      send({});
    });
  });
  await new Promise<void>((r) => fake.listen(0, "127.0.0.1", r));
  const url = `http://127.0.0.1:${(fake.address() as { port: number }).port}`;
  try {
    const slow = { baseUrl: url, id: "ollama", model: "mine:latest" } as unknown as ConstructorParameters<typeof FastLocalAdapter>[1];
    new FastLocalAdapter({ ...DEFAULT_FAST_ENGINE, enabled: true, url: `${url}/v1`, model: "main", replaces: "mine:latest" }, slow, 1000);
    await withOllama(undefined, async () => undefined, "mine:latest");
    state.loaded = true;
    seen.length = 0;
    state.busy = true;
    await releaseForRender(url);
    assert.deepEqual(seen, ["unload mine:latest"], "a model in the middle of a reply stays");
    state.busy = false;
    state.ready = false;
    seen.length = 0;
    await releaseForRender(url);
    assert.deepEqual(seen, ["unload mine:latest"], "a model that is still loading stays");
    state.ready = true;
    seen.length = 0;
    await releaseForRender(url);
    assert.deepEqual(seen, ["POST /api/models/unload/main", "unload mine:latest"]);
  } finally {
    await new Promise<void>((r) => fake.close(() => r()));
  }
});
