// The main model on llama-swap: Faraday uses one engine at a time, and Ollama takes over when the other can't be used.
import assert from "node:assert/strict";
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { OllamaAdapter, PERSONAL_MARK, isLocalModel, mainLocalAdapter } from "@faraday/kernel";
import { FAST_ENGINE_TIMINGS } from "../packages/kernel/src/fastEngine.ts";
import { lookWithOllama } from "../packages/kernel/src/imageCheck.ts";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { asksForNotes, notesOn } from "./helpers/scriptedRun.ts";
import { FAST, MAIN, twoEngines } from "./helpers/twoEngines.ts";
import { tempDir } from "./helpers.ts";

const read = (path: string) => ({ name: "fs_read", arguments: { path } });
const hello = (workspace: never, extra = {}) => ({ messages: [{ role: "user" as const, content: "Hi" }], tools: [], workspace, mode: "ask", privateMode: true, ...extra });

test("switched off, everything goes to Ollama and llama-swap is left alone", async (t) => {
  const { run, card } = await twoEngines(t, { on: false });
  const { result, engines } = await run(() => ({ text: "Hello." }));
  assert.equal(result.text, "Hello.");
  assert.deepEqual(engines, ["ollama"]);
  assert.deepEqual(card.unloads, []);
});

test("switched on, a task with tool calls runs on llama-swap as a local model", async (t) => {
  const { service, run, card } = await twoEngines(t);
  let step = 0;
  const { result, engines, sent, events } = await run(() => (step++ === 0 ? { text: "Looking.", calls: [read("package.json"), read("src/calc.mjs")] } : { text: "All read." }));
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "All read.");
  assert.deepEqual(engines, ["swap", "swap"]);
  assert.equal(events.filter((e) => e.type === "tool.finished" && e.data.ok !== false).length, 2, "both calls arrived whole");
  const [first, second] = sent.map((one) => one.body);
  assert.equal(second.model, FAST);
  assert.deepEqual(second.messages.slice(0, first.messages.length), first.messages, "the start of the request stays the same");
  assert.deepEqual(second.tools, first.tools);
  const results = second.messages.filter((m) => m.role === "tool").map((m) => m.tool_call_id);
  assert.deepEqual(results, second.messages.flatMap((m) => m.tool_calls ?? []).map((call) => call.id), "each result names its call");
  assert.equal(first.chat_template_kwargs?.enable_thinking, false);
  const { adapter, explanation } = await service.gateway.resolve("private", true);
  assert.equal(explanation.kind, "local");
  assert.ok(isLocalModel(adapter), "your own files may be read with it");
  const metric = service.store.listMetrics(20).find((m) => m.kind === "model_call");
  assert.equal(metric?.name, FAST);
  assert.equal(metric?.costUsd, 0);
  assert.equal(metric?.meta?.readMs, 100);
  assert.equal(card.both, 0);
});

test("when the model can't load, the same task goes on in Ollama, and later tasks try again", async (t) => {
  const { run, card } = await twoEngines(t);
  let step = 0;
  const failed = await run(({ engine }) => (engine === "swap" ? { status: 500 } : step++ === 0 ? { calls: [read("package.json")] } : { text: "Finished." }));
  assert.equal(failed.result.status, "done", failed.result.error);
  assert.equal(failed.result.text, "Finished.");
  assert.deepEqual(failed.engines, ["swap", "ollama", "ollama"], "it is not tried again at every step");
  assert.ok(failed.events.some((e) => e.type === "note" && /faster engine can't be used now: HTTP 500.*Going on with main:35b in Ollama/.test(String(e.data.text))));
  assert.deepEqual((await run(() => ({ text: "Hi." }))).engines, ["ollama"]);

  const real = Date.now;
  t.after(() => { Date.now = real; });
  Date.now = () => real() + FAST_ENGINE_TIMINGS.restMs + 1000;
  assert.deepEqual((await run(() => ({ text: "Hi." }))).engines, ["swap"]);
  assert.deepEqual(card.unloads, [`ollama ${MAIN}`], "Ollama let go before the faster one came back");
  assert.equal(card.both, 0);
});

test("a server that stops halfway a reply is replaced by Ollama", async (t) => {
  const { run } = await twoEngines(t);
  const { result, engines } = await run(({ engine }) => (engine === "swap" ? { text: "Half an ans", breaks: true } : { text: "The whole answer." }));
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "The whole answer.");
  assert.deepEqual(engines, ["swap", "ollama"]);
});

test("another program's model is never pushed out", async (t) => {
  const inOllama = await twoEngines(t);
  inOllama.card.ollama.add("hermes:12b");
  assert.deepEqual((await inOllama.run(() => ({ text: "Hi." }))).engines, ["ollama"]);
  assert.deepEqual(inOllama.card.unloads, []);
});

test("another program's model in llama-swap is left there too", async (t) => {
  const { run, card } = await twoEngines(t);
  card.swap.add("other:7b");
  assert.deepEqual((await run(() => ({ text: "Hi." }))).engines, ["ollama"]);
  assert.deepEqual([...card.swap], ["other:7b"]);
  assert.deepEqual(card.unloads, []);
});

test("without enough free memory on the card it does not even try", async (t) => {
  const tmp = tempDir();
  t.after(() => tmp.cleanup());
  const { run } = await twoEngines(t);
  process.env.FARADAY_NVIDIA_SMI = join(tmp.dir, "smi");
  writeFileSync(process.env.FARADAY_NVIDIA_SMI, "#!/bin/sh\necho 6000\n");
  chmodSync(process.env.FARADAY_NVIDIA_SMI, 0o755);
  const { engines, events } = await run(() => ({ text: "Hi." }));
  assert.deepEqual(engines, ["ollama"]);
  assert.ok(events.some((e) => /6000 MB free and it needs 13000/.test(String(e.data.text))));
});

test("the helper's model, the picture check and the main model take turns, also when they come at once", async (t) => {
  const { service, card, answerWith, workspace, ollamaUrl, seen } = await twoEngines(t);
  answerWith(() => ({ text: "Hi.", wait: 30 }));
  const helper = new OllamaAdapter(ollamaUrl, "helper:12b");
  const main = mainLocalAdapter(service.config.config.models);
  const ask = hello(workspace as never);
  await Promise.all([main.chat(ask), helper.chat(ask), main.chat(ask), helper.chat(ask), main.chat(ask)]);
  assert.equal(seen.length, 5);
  assert.equal(card.both, 0);
  assert.ok(card.unloads.every((one) => one === `swap ${FAST}` || one === "ollama helper:12b"), card.unloads.join(", "));

  await main.chat(ask);
  assert.equal(card.swap.size, 1);
  await lookWithOllama({ path: "missing.png", question: "?" }, workspace.path).catch(() => undefined);
  assert.equal(card.swap.size, 0, "a picture check goes to Ollama, so the faster engine lets go");
});

test("after changing the setting, the entry used before still lets go", async (t) => {
  const { service, run, card } = await twoEngines(t);
  await run(() => ({ text: "Hi." }));
  assert.deepEqual([...card.swap], [FAST]);
  await service.connections.setLocalModel({ fastEngine: { model: "missing:1b" } });
  assert.deepEqual((await run(({ engine }) => (engine === "swap" ? { status: 404 } : { text: "Hi." }))).engines, ["swap", "ollama"]);
  assert.equal(card.both, 0);
  await service.connections.setLocalModel({ fastEngine: { enabled: false } });
  assert.deepEqual((await run(() => ({ text: "Hi." }))).engines, ["ollama"]);
  assert.deepEqual(card.unloads, [`swap ${FAST}`]);
});

test("stopping a task that waits for the other engine ends the wait", async (t) => {
  const { service, answerWith, workspace, ollamaUrl } = await twoEngines(t);
  answerWith(({ engine }) => ({ text: "Hi.", wait: engine === "ollama" ? 300 : 0 }));
  const busy = new OllamaAdapter(ollamaUrl, "helper:12b").chat(hello(workspace as never));
  const stop = new AbortController();
  const waiting = mainLocalAdapter(service.config.config.models).chat(hello(workspace as never, { signal: stop.signal }));
  setTimeout(() => stop.abort(), 30);
  await assert.rejects(waiting, /cancelled/);
  await busy;
  assert.equal((await mainLocalAdapter(service.config.config.models).chat(hello(workspace as never))).model, FAST, "and the next one gets its turn");
});

test("running out of time is not a reason to change engines", async (t) => {
  const { service, answerWith, workspace, seen } = await twoEngines(t);
  answerWith(() => ({ text: "Late.", wait: 400 }));
  await assert.rejects(mainLocalAdapter(service.config.config.models).chat(hello(workspace as never, { timeoutMs: 100 })), /timeout/);
  assert.deepEqual(seen.map((one) => one.engine), ["swap"]);
});

test("thinking follows the main model's setting, and notes go without", async (t) => {
  const tmp = tempDir();
  t.after(() => tmp.cleanup());
  mkdirSync(join(tmp.dir, "src"));
  for (let i = 0; i < 12; i++) writeFileSync(join(tmp.dir, "src", `f${i}.ts`), `export const v${i} = [\n${`  "some words that fill the file number ${i}",\n`.repeat(90)}];\n`);
  const { service, run } = await twoEngines(t, { window: 16_384 });
  await service.connections.setLocalModel({ localThinking: { [MAIN]: ["review"] } });
  let next = 0;
  let lost = 0;
  const { result, sent, engines } = await run(({ body }) => {
    if (asksForNotes(body as never)) return { text: notesOn(body as never) };
    if (next === 3 && lost++ === 0) return { cut: true };
    return next < 12 ? { calls: [read(`src/f${next++}.ts`)] } : { text: "All read." };
  }, { mode: "review", dir: tmp.dir });
  assert.equal(result.status, "done", result.error);
  assert.ok(engines.every((engine) => engine === "swap"));
  const notes = sent.filter((one) => asksForNotes(one.body as never));
  assert.ok(notes.length > 0, "the smaller window of the faster engine counts");
  assert.ok(notes.every(({ body }) => body.chat_template_kwargs?.enable_thinking === false && body.max_tokens === 900));
  const steps = sent.filter((one) => !asksForNotes(one.body as never)).map(({ body }) => body.chat_template_kwargs?.enable_thinking);
  assert.deepEqual(steps.slice(0, 5), [true, true, true, true, false], "the lost step is asked again without thinking");
  assert.ok(steps.slice(5).every(Boolean));
  assert.ok(sent.every(({ body }) => body.messages.slice(1).every((m) => m.role !== "system")), "Qwen's template takes a system message only at the start");
});

test("a request that turns out too long for the window is shortened, not failed", async (t) => {
  const { run } = await twoEngines(t);
  let step = 0;
  const { result, engines } = await run(() => {
    step++;
    if (step <= 5) return { calls: [read(["package.json", "src/calc.mjs", "README.md", "src/calc.mjs", "package.json"][step - 1])] };
    if (step === 6) return { status: 400, error: { type: "exceed_context_size_error", message: "too long", n_prompt_tokens: 33_000 } };
    return { text: "Done after all." };
  });
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Done after all.");
  assert.ok(engines.every((engine) => engine === "swap"));
});

test("a broken tool call is reported back, not run", async (t) => {
  const { service, answerWith, workspace } = await twoEngines(t);
  answerWith(() => ({ calls: [{ name: "fs_read", arguments: "nonsense" as never }] }));
  const reply = await mainLocalAdapter(service.config.config.models).chat(hello(workspace as never));
  assert.match(reply.toolCalls[0].parseError ?? "", /JSON/);
});

test("it is only for the model it was set up for, and only on this computer", async (t) => {
  const { service, run } = await twoEngines(t);
  await assert.rejects(service.connections.setLocalModel({ fastEngine: { url: "http://10.0.2.5:8080/v1" } }), /on this computer/);
  await assert.rejects(service.connections.setLocalModel({ fastEngine: { model: "" } }), /name in llama-swap/);
  await service.connections.setLocalModel({ localModel: "helper:12b" });
  assert.deepEqual((await run(() => ({ text: "Hi." }))).engines, ["ollama"]);
  const doctored = { ...service.config.config.models, localModel: MAIN, fastEngine: { ...service.config.config.models.fastEngine, url: "http://10.0.2.5:8080/v1" } };
  assert.equal(mainLocalAdapter(doctored).id, "ollama", "also when someone edits the file");
});

test("personal text stays on this computer when Ollama runs elsewhere and has to take over", async (t) => {
  const { service, answerWith, workspace, seen } = await twoEngines(t);
  answerWith(({ engine }) => (engine === "swap" ? { status: 500 } : { text: "Leaked." }));
  const adapter = mainLocalAdapter({ ...service.config.config.models, ollamaUrl: "http://192.0.2.1:11434" });
  await assert.rejects(adapter.chat({ ...hello(workspace as never), messages: [{ role: "user", content: `${PERSONAL_MARK} a letter` }] }), /Not sent/);
  // The faster engine would hand back to that Ollama, so it is not used either, and nothing is sent at all.
  assert.deepEqual(seen.map((one) => one.engine), []);
});

test("a render goes first, also when the task then has to move to Ollama", async (t) => {
  const { service, run } = await twoEngines(t);
  let rendering = 0;
  let asked = 0;
  const comfy = createFakeServer((req, res) => {
    if (req.url === "/queue") asked++;
    res.end(JSON.stringify(req.url === "/queue" ? { queue_running: rendering-- > 0 ? [1] : [], queue_pending: [] } : { devices: [] }));
  });
  await new Promise<void>((ready) => comfy.listen(0, "127.0.0.1", () => ready()));
  t.after(() => { comfy.closeAllConnections?.(); comfy.close(); });
  const address = comfy.address();
  writeFileSync(join(service.config.configDir, "gpu-turns.json"), JSON.stringify({ enabled: true, comfyUrl: `http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}`, nvidiaSmi: "/nowhere" }));
  let before = 0;
  const { result, engines, events } = await run(({ engine }) => {
    if (engine === "ollama") { assert.ok(asked > before, "the queue was checked again"); assert.ok(rendering <= 0, "the render was over"); return { text: "After the render." }; }
    before = asked;
    rendering = 2;
    return { status: 500 };
  });
  assert.equal(result.text, "After the render.", result.error);
  assert.deepEqual(engines, ["swap", "ollama"]);
  assert.ok(events.some((e) => /Waiting for a render/.test(String(e.data.text))));
});
