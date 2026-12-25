// Proactive help: drafts stay in their own folder until the owner presses Use it, and the routes and limits around them.
import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { makeService } from "./helpers.ts";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { closeSuggestions, routeSuggestions, startSuggestions, suggestionTick, type SuggestionOptions } from "../apps/daemon/src/suggestionRoutes.ts";
import { applyDraft, draftBranch, isDraftDir, makeDraft, namedSettings, parseFiles, showDraft, type DraftDeps } from "../packages/kernel/src/suggestions/drafts.ts";
import { SuggestionStore } from "../packages/kernel/src/suggestions/suggestionStore.ts";
import type { Suggestion } from "../packages/kernel/src/suggestions/types.ts";
import type { FaradayService } from "@faraday/kernel";

const NOON = new Date(2026, 11, 22, 12, 0, 0);
const DAY = 86_400_000;
const temp = () => mkdtempSync(join(tmpdir(), "drafts-"));
const sh = (cwd: string, ...args: string[]) => execFileSync("git", ["-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", ...args], { encoding: "utf8" });

function idea(over: Partial<Suggestion> = {}): Suggestion {
  return {
    id: crypto.randomUUID(), topic: "t", area: "Safety", title: "Fix the backup", why: "It failed.", offer: "A corrected file.", maker: "files", project: null, factKeys: ["computer:backup"], facts: ["The backup failed."],
    score: 4.5, autoDraft: false, status: "proposed", note: "", draftDir: null, sessionId: null, createdAt: NOON.getTime(), snoozedUntil: null, updatedAt: NOON.getTime(), ...over,
  };
}

function draftDeps(dataDir: string, over: Partial<DraftDeps> = {}): DraftDeps {
  return { dataDir, chat: async () => "=== FILE: README.md ===\nRead me.\n=== FILE: a.service ===\n```ini\n[Unit]\n```\n", search: async () => "", runCode: async () => ({ ok: true, text: "Done.", sessionId: "s" }), ...over };
}

function project(): string {
  const dir = join(temp(), "proj");
  mkdirSync(dir);
  sh(dir, "init", "-q", "-b", "main");
  writeFileSync(join(dir, "page.txt"), "old\n");
  sh(dir, "add", ".");
  sh(dir, "commit", "-qm", "start");
  writeFileSync(join(dir, "page.txt"), "owner is editing\n");
  return dir;
}

test("written files keep plain names inside the draft, and hidden values stay hidden", async () => {
  assert.deepEqual(parseFiles("=== FILE: ../../etc/passwd ===\nx\n=== FILE: .bashrc ===\ny\n").map((f) => f.name), ["passwd"]);
  const dir = temp();
  const unit = join(dir, "x.service");
  writeFileSync(unit, "[Service]\nEnvironment=TOKEN=abc123\nExecStart=/gone\n");
  const shown = namedSettings([`It failed. Settings file: ${unit}.`, "Settings file: /etc/passwd."], ["computer:x.service", "computer:y.service"]);
  assert.match(shown, /TOKEN=\(hidden\)/);
  assert.doesNotMatch(shown, /abc123|root:/);
  const dataDir = temp();
  const result = await makeDraft(draftDeps(dataDir), idea(), []);
  assert.deepEqual(showDraft(result.dir).map((f) => [f.name, f.text]), [["README.md", "Read me.\n"], ["a.service", "[Unit]\n"]]);
});

/** A failing job whose settings hold a private value, in the main file and in an added one. */
function failingJob(): { card: Suggestion; unit: string } {
  const dir = temp();
  const unit = join(dir, "backup.service");
  mkdirSync(`${unit}.d`);
  writeFileSync(unit, "[Service]\nEnvironment=TOKEN=abc123\nExecStart=/gone/python -m backup\n");
  writeFileSync(join(`${unit}.d`, "fix.conf"), "[Service]\nWorkingDirectory=/tmp\n");
  const facts = [`Scheduled job backup.service could not start. Settings file: ${unit}. Added settings file: ${join(`${unit}.d`, "fix.conf")}.`];
  return { unit, card: idea({ factKeys: ["computer:backup.service"], facts }) };
}

test("a settings draft is told what is missing, and never asked for a whole file when a value is hidden", async () => {
  const { card, unit } = failingJob();
  let asked = "";
  await makeDraft(draftDeps(temp(), { chat: async (m) => { asked = m.at(-1)?.content ?? ""; return "=== FILE: README.md ===\nRead me.\n=== FILE: override.conf ===\n[Service]\nExecStart=\nExecStart=/bin/sh -c true\n"; } }), card, []);
  assert.doesNotMatch(asked, /abc123/);
  assert.match(asked, /WorkingDirectory=\/tmp/, "the added settings are shown");
  assert.match(asked, /do not exist on this computer:\n- \/gone\/python/);
  assert.match(asked, /Do not write a complete copy/);
  assert.ok(asked.includes(`${unit}.d/`));
  writeFileSync(unit, "[Service]\nExecStart=/bin/sh\n");
  await makeDraft(draftDeps(temp(), { chat: async (m) => { asked = m.at(-1)?.content ?? ""; return "=== FILE: README.md ===\nRead me.\n"; } }), card, []);
  assert.doesNotMatch(asked, /Do not write a complete copy|do not exist on this computer/);
});

test("a draft with a hidden value or a program that is not there is sent back once, then refused", async () => {
  const { card } = failingJob();
  const bad = (line: string) => `=== FILE: README.md ===\nRead me.\n=== FILE: a.service ===\n[Service]\n${line}\n`;
  const attempt = async (...replies: string[]) => {
    const asked: string[] = [];
    const dataDir = temp();
    const made = makeDraft(draftDeps(dataDir, { chat: async (m) => { asked.push(m.at(-1)?.content ?? ""); return replies[asked.length - 1] ?? replies.at(-1) ?? ""; } }), card, []);
    return { asked, dataDir, made };
  };
  const hidden = await attempt(bad("Environment=TOKEN=(hidden)"));
  await assert.rejects(hidden.made, /hidden/);
  assert.equal(hidden.asked.length, 2);
  assert.deepEqual(readdirSync(join(hidden.dataDir, "drafts")), []);
  for (const line of ["ExecStart=/gone/python -m backup", "ExecStartPre=-/gone/python", "WorkingDirectory=/gone", 'ExecStart="/gone/my python" x', "ExecStart=%h/gone/python"]) await assert.rejects((await attempt(bad(line))).made, /not on this computer/, line);
  const mended = await attempt(bad("ExecStart=/gone/python"), bad("ExecStart=/bin/sh -c true"));
  await mended.made;
  assert.match(mended.asked[1], /\/gone\/python/);
  // A program the draft itself brings along is fine, and so is an optional folder.
  await (await attempt(`${bad("ExecStart=/opt/new/run.sh\nWorkingDirectory=-/gone")}=== FILE: run.sh ===\n#!/bin/sh\ntrue\n`)).made;
});

test("a failed first draft leaves nothing behind, and isDraftDir refuses other folders", async () => {
  const dataDir = temp();
  await assert.rejects(makeDraft(draftDeps(dataDir, { chat: async () => "no files" }), idea(), []), /usable draft/);
  assert.deepEqual(readdirSync(join(dataDir, "drafts")), []);
  assert.equal(isDraftDir(dataDir, dataDir), false);
  assert.equal(isDraftDir(dataDir, "/"), false);
  assert.equal(isDraftDir(dataDir, join(dataDir, "drafts", "..", "..")), false);
});

test("a code draft never touches the project, ignores tampering in its copy, and Use it only adds a branch", async () => {
  const dir = project();
  const dataDir = temp();
  const outside = join(temp(), "private.txt");
  writeFileSync(outside, "private");
  const card = idea({ maker: "code", project: dir, title: "Add a page" });
  const runCode: DraftDeps["runCode"] = async (work) => {
    assert.equal(readFileSync(join(work, "page.txt"), "utf8"), "old\n");
    writeFileSync(join(work, "page.txt"), "new\n");
    writeFileSync(join(work, "added.txt"), "added\n");
    symlinkSync(outside, join(work, "leak.txt"));
    writeFileSync(join(work, ".git", "config"), `[core]\n\tfsmonitor = touch ${join(dataDir, "ran")}\n`);
    return { ok: true, text: "I added a page.", sessionId: "s1" };
  };
  const made = await makeDraft(draftDeps(dataDir, { runCode }), card, []);
  assert.equal(existsSync(join(dataDir, "ran")), false);
  assert.equal(sh(dir, "branch", "--list").trim(), "* main");
  const diff = showDraft(made.dir).find((f) => f.name === "changes.diff")?.text ?? "";
  assert.match(diff, /\+new/);
  assert.match(diff, /added\.txt/);
  assert.doesNotMatch(diff, /leak|private/);

  const note = await applyDraft(card, made.dir, temp());
  assert.match(note, /branch faraday\/add-a-page/);
  assert.equal(readFileSync(join(dir, "page.txt"), "utf8"), "owner is editing\n");
  assert.equal(sh(dir, "rev-parse", "--abbrev-ref", "HEAD").trim(), "main");
  assert.equal(sh(dir, "show", `${draftBranch(card)}:page.txt`), "new\n");

  // Asking for a change starts from the draft, not from the project.
  const again = await makeDraft(draftDeps(dataDir, { runCode: async (work, _t, prompt) => { assert.equal(readFileSync(join(work, "page.txt"), "utf8"), "new\n"); assert.match(prompt, /make it blue/); writeFileSync(join(work, "page.txt"), "blue\n"); return { ok: true, text: "Blue.", sessionId: "s2" }; } }), { ...card, draftDir: made.dir }, [], "make it blue");
  assert.match(showDraft(again.dir).find((f) => f.name === "changes.diff")?.text ?? "", /\+blue/);
});

async function withApp(options: SuggestionOptions, fn: (service: FaradayService, store: SuggestionStore, call: (method: string, path: string, body?: Record<string, unknown>) => Promise<{ status: number; body: Record<string, any> }>) => Promise<void>): Promise<void> {
  const { service, cleanup } = await makeService();
  const store = new SuggestionStore(join(service.dataDir, "suggestions.db"));
  try {
    startSuggestions(service, { now: () => NOON, timerMs: 1_000_000_000, exec: async () => "", roots: [], outDir: join(service.dataDir, "out"), ...options });
    await fn(service, store, async (method, path, body = {}) => {
      const out = await routeSuggestions(service, method, ["api", "suggestions", ...path.split("/").filter(Boolean)], body);
      assert.ok(out, `${method} ${path} has a route`);
      return out as { status: number; body: Record<string, any> };
    });
  } finally {
    store.close();
    closeSuggestions(service);
    await cleanup();
  }
}

async function settle(store: SuggestionStore, id: string): Promise<Suggestion> {
  for (let i = 0; i < 400; i += 1) {
    const s = store.get(id);
    if (s && s.status !== "drafting") return s;
    await new Promise((done) => setTimeout(done, 5));
  }
  throw new Error("the draft never finished");
}

const fileChat = async () => "=== FILE: README.md ===\nRead me.\n";

test("the whole review: make a draft, look at it, change it, use it", async () => {
  await withApp({ chat: fileChat }, async (_service, store, call) => {
    const card = idea();
    store.add(card);
    assert.equal((await call("POST", `${card.id}/use`)).status, 409);
    assert.equal((await call("POST", `${card.id}/accept`)).status, 202);
    assert.equal((await settle(store, card.id)).status, "ready");
    assert.equal((await call("GET", `${card.id}/draft`)).body.files[0].text, "Read me.\n");
    assert.equal((await call("POST", `${card.id}/change`, { text: " " })).status, 400);
    assert.equal((await call("POST", `${card.id}/change`, { text: "shorter" })).status, 202);
    assert.equal((await settle(store, card.id)).status, "ready");
    const used = await call("POST", `${card.id}/use`);
    assert.match(used.body.message, /Copied to .*Nothing in it has been run/);
    assert.equal((await call("POST", `${card.id}/use`)).status, 409);
    assert.equal((await call("GET", "")).body.suggestions.length, 0);
  });
});

test("discard removes only the draft, and never blocks the subject", async () => {
  await withApp({ chat: fileChat }, async (service, store, call) => {
    const card = idea({ draftDir: service.dataDir, status: "ready" });
    store.add(card);
    assert.equal((await call("POST", `${card.id}/discard`)).status, 200);
    assert.equal(existsSync(service.dataDir), true);
    const other = idea();
    store.add(other);
    await call("POST", `${other.id}/never`);
    assert.equal(store.get(other.id)?.status, "never");
  });
});

test("a failed change keeps the earlier draft", async () => {
  let fail = false;
  await withApp({ chat: async () => (fail ? "nonsense" : fileChat()) }, async (_service, store, call) => {
    const card = idea();
    store.add(card);
    await call("POST", `${card.id}/accept`);
    await settle(store, card.id);
    fail = true;
    await call("POST", `${card.id}/change`, { text: "shorter" });
    const after = await settle(store, card.id);
    assert.equal(after.status, "ready");
    assert.match(after.note, /earlier draft/);
    assert.equal((await call("GET", `${card.id}/draft`)).status, 200);
  });
});

/** A model that always has the same number of good ideas, one per workspace fact. */
const thinker = (count: number, calls: string[]) => async (messages: Array<{ content: string }>) => {
  const prompt = messages.at(-1)?.content ?? "";
  if (prompt.includes("=== FILE:")) { calls.push("draft"); return fileChat(); }
  if (prompt.includes("Judge them strictly")) { calls.push("score"); return JSON.stringify(Array.from({ length: count }, (_, i) => ({ n: i + 1, useful: 5, certain: 5, timely: 5 }))); }
  calls.push("think");
  return JSON.stringify(Array.from({ length: count }, (_, i) => ({ facts: [i + 1], area: "Dates", title: `Idea ${i + 1}`, why: "w", offer: "o", maker: "files", project: "" })));
};

test("a tick scans, keeps three a day, drafts at most two unasked, and does not scan again too soon", async () => {
  const calls: string[] = [];
  let now = NOON;
  await withApp({ chat: thinker(5, calls), now: () => now }, async (service, store, call) => {
    await call("POST", "auto-drafts", { maker: "files", on: true });
    await suggestionTick(service);
    assert.equal(store.list().length, 3);
    assert.equal(store.list().filter((s) => s.status === "ready").length, 1);
    for (let i = 0; i < 3; i += 1) await suggestionTick(service);
    assert.equal(store.list().filter((s) => s.status === "ready").length, 2);
    assert.deepEqual(calls, ["think", "score", "draft", "draft"]);
    now = new Date(NOON.getTime() + DAY);
    await suggestionTick(service);
    assert.equal(store.list().filter((s) => ["ready", "proposed"].includes(s.status)).length <= 5, true);
  });
});

test("Faraday only suggests until the owner turns on drafts for a kind of work, and turning it off again holds", async () => {
  const calls: string[] = [];
  await withApp({ chat: thinker(2, calls) }, async (service, store, call) => {
    assert.deepEqual((await call("GET", "")).body.autoDrafts.map((d: { id: string; on: boolean }) => [d.id, d.on]), [["files", false], ["code", false], ["design", false]]);
    await suggestionTick(service);
    await suggestionTick(service);
    assert.deepEqual(calls, ["think", "score"]);
    assert.deepEqual(store.list().map((s) => s.status), ["proposed", "proposed"]);
    assert.equal((await call("POST", "auto-drafts", { maker: "none", on: true })).status, 400);
    assert.equal((await call("POST", "auto-drafts", { maker: "files", on: "yes" })).status, 400);
    await call("POST", "auto-drafts", { maker: "code", on: true });
    await suggestionTick(service);
    assert.equal(calls.length, 2, "code being on does not start written drafts");
    await call("POST", "auto-drafts", { maker: "files", on: true });
    await suggestionTick(service);
    assert.equal(store.list().filter((s) => s.status === "ready").length, 1);
    await call("POST", "auto-drafts", { maker: "files", on: false });
    await suggestionTick(service);
    assert.equal(store.list().filter((s) => s.status === "ready").length, 1);
  });
});

test("nothing runs at night, while the card is busy, or while STOP is on", async () => {
  const calls: string[] = [];
  let now = new Date(2026, 11, 22, 3, 0, 0);
  let load = "0";
  await withApp({ chat: thinker(1, calls), now: () => now, exec: async (file) => (file === "nvidia-smi" ? load : "") }, async (service, _store, call) => {
    await suggestionTick(service);
    now = NOON;
    load = "96";
    await suggestionTick(service);
    load = "0";
    service.setAutonomyStopped(true);
    await suggestionTick(service);
    assert.equal((await call("POST", "scan")).status, 409);
    assert.deepEqual(calls, []);
    service.setAutonomyStopped(false);
    await suggestionTick(service);
    assert.equal(calls[0], "think");
  });
});

test("STOP during an unasked draft ends it, an unasked draft gets no web search, and a restart puts a cut-off draft back", async () => {
  let service!: FaradayService;
  const seen: string[] = [];
  await withApp({ chat: thinker(1, []), makeDraft: async (deps) => { seen.push(await deps.search("x")); service.setAutonomyStopped(true); await deps.chat([]); throw new Error("not reached"); } }, async (s, store, call) => {
    service = s;
    await call("POST", "auto-drafts", { maker: "files", on: true });
    await suggestionTick(s);
    assert.deepEqual(seen, [""]);
    assert.match(store.list()[0].note, /STOP switch/);
    assert.equal(store.list()[0].status, "failed");
    store.update(store.list()[0].id, { status: "drafting" });
    closeSuggestions(s);
    startSuggestions(s, { timerMs: 1_000_000_000, roots: [] });
    assert.equal(store.list()[0].status, "proposed");
  });
});

test("sources can be switched off, an idea that is no longer true goes away, and facts are saved once", async () => {
  await withApp({ chat: async () => "[]" }, async (service, store, call) => {
    store.add(idea({ factKeys: ["computer:gone.service"] }));
    assert.equal((await call("POST", "sources", { id: "mail", on: true })).status, 400);
    for (const id of ["dates", "history", "projects"]) await call("POST", "sources", { id, on: false });
    assert.equal((await call("GET", "")).body.sources.find((s: { id: string }) => s.id === "dates").on, false);
    await suggestionTick(service);
    assert.equal(store.list()[0].status, "expired");
    assert.equal(store.readJson<{ outcome: string }>("last_scan", { outcome: "" }).outcome, "nothing");
    assert.equal((await call("POST", "facts", { facts: ["One\n\nTwo"] })).body.saved, 2);
  });
});

test("a scan waits for an image render to finish before it uses the local model", async (t) => {
  let rendering = true;
  const comfy = createServer((req, res) => {
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify(req.url === "/queue" ? { queue_running: rendering ? [[]] : [], queue_pending: [] } : { devices: [], models: [] }));
  });
  await new Promise<void>((done) => comfy.listen(0, "127.0.0.1", done));
  t.after(() => comfy.close());
  const url = `http://127.0.0.1:${(comfy.address() as AddressInfo).port}`;
  await withApp({}, async (service) => {
    writeFileSync(join(service.config.configDir, "gpu-turns.json"), JSON.stringify({ enabled: true, nvidiaSmi: "/nonexistent", comfyUrl: url }));
    service.sessions.addWorkspace({ path: temp(), name: "p" });
    const during: boolean[] = [];
    const adapter = { id: "x", kind: "local", model: "m", baseUrl: url, chat: async () => { during.push(rendering); return { text: "[]" }; } };
    service.gateway.resolve = (async () => ({ adapter })) as unknown as typeof service.gateway.resolve;
    setTimeout(() => { rendering = false; }, 300);
    await suggestionTick(service);
    assert.deepEqual(during, [false]);
  });
});

/** Stands in for Ollama and notes which model each request asked for. */
async function fakeOllama(t: { after: (fn: () => void) => void }, installed: string[]) {
  const used: Array<{ model: string; window: number }> = [];
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (part) => { body += part; });
    req.on("end", () => {
      res.setHeader("content-type", "application/json");
      if (req.url !== "/api/chat") return void res.end(JSON.stringify({ models: installed.map((name) => ({ name })) }));
      const asked = JSON.parse(body) as { model: string; options: { num_ctx: number } };
      used.push({ model: asked.model, window: asked.options.num_ctx });
      res.end(`${JSON.stringify({ message: { role: "assistant", content: "[]" }, done: true })}\n`);
    });
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => { server.closeAllConnections(); server.close(); });
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, used };
}

test("the helper thinks and drafts code with gemma4:12b whatever model Faraday is set to", async (t) => {
  const { url, used } = await fakeOllama(t, ["qwen4-atomic:35b", "gemma4:12b"]);
  await withApp({}, async (service, store, call) => {
    const dir = project();
    const workspace = service.sessions.addWorkspace({ path: dir, name: "p" });
    Object.assign(service.config.config.models, { ollamaUrl: url, localModel: "qwen4-atomic:35b", localContextWindow: 131_072 });
    service.gateway.invalidateLocalProbe();
    await suggestionTick(service);
    assert.ok(used.length > 0);
    assert.deepEqual([...new Set(used.map((u) => `${u.model} ${u.window}`))], ["gemma4:12b 32768"]);

    used.length = 0;
    store.add(idea({ id: "c", maker: "code", project: dir, factKeys: ["project:x"] }));
    await call("POST", "c/accept");
    await settle(store, "c");
    assert.ok(used.length > 0);
    assert.deepEqual([...new Set(used.map((u) => u.model))], ["gemma4:12b"]);

    // The owner's own chats keep the model they chose.
    used.length = 0;
    const session = service.sessions.createSession(workspace.id, "mine");
    await service.runControl.waitForRun(service.runControl.startTurn(session.id, { text: "hello", mode: "plan", route: "private" }).runId);
    assert.deepEqual([...new Set(used.map((u) => u.model))], ["qwen4-atomic:35b"]);
  });
});

test("without gemma4:12b the helper uses the local model Faraday is set to", async (t) => {
  const { url, used } = await fakeOllama(t, ["qwen4-atomic:35b"]);
  await withApp({}, async (service) => {
    service.sessions.addWorkspace({ path: project(), name: "p" });
    Object.assign(service.config.config.models, { ollamaUrl: url, localModel: "qwen4-atomic:35b" });
    service.gateway.invalidateLocalProbe();
    await suggestionTick(service);
    assert.deepEqual([...new Set(used.map((u) => u.model))], ["qwen4-atomic:35b"]);
  });
});

test("every button on the Today card reaches its route through the real server", async (t) => {
  const running = await createFaradayServer({ dataDir: temp(), port: 0, seedSample: false, startScheduler: false, token: "t" });
  t.after(async () => { const closed = running.close(); running.server.closeAllConnections?.(); await closed; });
  const post = async (path: string, body: unknown) => (await fetch(`${running.url}api/suggestions/${path}`, { method: "POST", headers: { authorization: "Bearer t", "content-type": "application/json" }, body: JSON.stringify(body) })).status;
  assert.equal(await post("auto-drafts", { maker: "files", on: true }), 200);
  assert.equal(await post("sources", { id: "documents", on: false }), 200);
  assert.equal(await post("facts", { facts: [] }), 200);
  const body = (await (await fetch(`${running.url}api/suggestions`, { headers: { authorization: "Bearer t" } })).json()) as { autoDrafts: Array<{ id: string; on: boolean }>; sources: Array<{ id: string; on: boolean }> };
  assert.equal(body.autoDrafts.find((k) => k.id === "files")?.on, true);
  assert.equal(body.sources.find((s) => s.id === "documents")?.on, false);
});
