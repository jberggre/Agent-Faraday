// Choosing your own workflow in the Pictures card: what is refused, that nothing is allowed without a yes, and the test picture.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { applyPrompt, readPictureSettings, type ApiWorkflow } from "../packages/kernel/src/pictureComfy.ts";
import { reviewWorkflow, workflowNameFrom } from "../packages/kernel/src/pictureWorkflow.ts";
import { startFakeComfy } from "./helpers/fakeComfy.ts";

const extraNodes = {
  UnetLoaderGGUF: { python_module: "custom_nodes.ComfyUI-GGUF" },
  TextEncodeQwenImageEditPlus: { python_module: "comfy_extras.nodes_qwen" },
  FluxKontextMultiReferenceLatentMethod: { python_module: "comfy_extras.nodes_flux" },
  Online: { api_node: true, python_module: "comfy_api_nodes.x" },
};
const qwen: ApiWorkflow = {
  "1": { class_type: "UnetLoaderGGUF", inputs: { unet_name: "qwen.gguf" } },
  "2": { class_type: "TextEncodeQwenImageEditPlus", inputs: { prompt: "old" } },
  "3": { class_type: "TextEncodeQwenImageEditPlus", inputs: { prompt: "" } },
  "4": { class_type: "FluxKontextMultiReferenceLatentMethod", inputs: { conditioning: ["2", 0] } },
  "5": { class_type: "KSampler", inputs: { model: ["1", 0], positive: ["4", 0], negative: ["3", 0], seed: 1 } },
  "6": { class_type: "SaveImage", inputs: { images: ["5", 0] } },
};

test("a file that can't be used is refused in plain words, and names are made safe", () => {
  const info = { ...extraNodes, SaveImage: {}, CLIPTextEncode: {} };
  assert.match(reviewWorkflow("not json", info).problem!, /could not be read/);
  assert.match(reviewWorkflow(JSON.stringify({ nodes: [] }), info).problem!, /API format/);
  assert.match(reviewWorkflow(JSON.stringify({ ...qwen, "9": { class_type: "Online", inputs: {} } }), { ...info, KSampler: {} }).problem!, /online service/);
  assert.equal(workflowNameFrom("../../My Qwen edit (1).json"), "My-Qwen-edit-1");
  assert.equal(workflowNameFrom("default.json"), "my-workflow");
  assert.equal(applyPrompt(qwen, "a teapot")["2"]!.inputs.prompt, "a teapot");
  assert.equal(applyPrompt(qwen, "a teapot")["3"]!.inputs.prompt, "");
});

test("nodes are allowed only by the owner's yes, then the test picture works", async (t) => {
  const comfy = await startFakeComfy({ checkpoints: [], extraNodes });
  const root = mkdtempSync(join(tmpdir(), "faraday-wf-"));
  const server = await createFaradayServer({ dataDir: root, port: 0, token: "t", startScheduler: false });
  t.after(async () => {
    await server.close();
    await comfy.close();
    rmSync(root, { recursive: true, force: true });
  });
  const configDir = server.service.config.configDir;
  const call = async (path: string, body?: unknown, key = "t") => {
    const res = await fetch(`${server.url.replace(/\/$/, "")}/api/pictures/${path}`, { method: body ? "POST" : "GET", headers: { authorization: `Bearer ${key}` }, ...(body ? { body: JSON.stringify(body) } : {}) });
    return { status: res.status, body: (await res.json()) as Record<string, any> };
  };
  assert.equal((await call("settings", { url: comfy.url, enabled: true })).status, 200);
  const file = { fileName: "qwen.json", text: JSON.stringify(qwen) };

  const first = await call("workflow", file);
  assert.deepEqual(first.body.needed.map((n: { name: string }) => n.name).sort(), ["FluxKontextMultiReferenceLatentMethod", "TextEncodeQwenImageEditPlus", "UnetLoaderGGUF"]);
  assert.equal(readPictureSettings(configDir).allowedNodes, undefined);
  assert.equal(readPictureSettings(configDir).workflow, "default");
  assert.ok((await call("workflow", { ...file, allow: ["UnetLoaderGGUF"] })).body.needed, "a yes to some is not a yes to all");
  assert.equal(readPictureSettings(configDir).allowedNodes, undefined);
  // Neither the settings route nor a paired device can allow a node.
  await call("settings", { allowedNodes: ["Online"] });
  assert.equal(readPictureSettings(configDir).allowedNodes, undefined);
  assert.equal((await call("workflow", file, server.service.registry.createPairing("phone").token)).status, 403);
  assert.equal((await call("settings", { workflow: "default" }, server.service.registry.createPairing("tablet").token)).status, 403);

  const done = await call("workflow", { ...file, allow: first.body.needed.map((n: { name: string }) => n.name) });
  assert.equal(done.body.saved, "qwen");
  assert.equal(readPictureSettings(configDir).workflow, "qwen");
  assert.equal(readPictureSettings(configDir).allowedNodes?.length, 3);

  assert.equal((await call("test", {})).status, 202);
  let status = await call("status");
  for (let i = 0; i < 100 && status.body.test?.state === "running"; i++) {
    await new Promise((r) => setTimeout(r, 100));
    status = await call("status");
  }
  assert.equal(status.body.test.state, "done", status.body.test.error);
});
