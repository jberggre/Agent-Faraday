// Scores a local model on the held-out jobs, through Faraday's own run loop. See docs/model-check.md.
//   npm run model-check -- --model NAME [--reps 3]
//   npm run model-check -- selftest          no model needed: checks the jobs and their checks
import { mkdirSync, writeFileSync, appendFileSync, readFileSync, existsSync, rmSync, openSync, closeSync, unlinkSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve, sep } from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";
import { createServer } from "node:http";
import { checkJobs, NET_HOSTS } from "./jobs.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const argv = process.argv.slice(2);
const mode = argv[0] === "selftest" ? "selftest" : "check";
const opt = (name, fallback) => (argv.includes(`--${name}`) ? argv[argv.indexOf(`--${name}`) + 1] : fallback);
if (mode === "check" && !argv.includes("--model")) { console.error("usage: npm run model-check -- --model NAME [--reps 3], or -- selftest"); process.exit(2); }

const SRC = resolve(HERE, "..", "..");
const WORK = resolve(opt("work", join(homedir(), ".cache", "faraday-model-check")));
const OUT = join(WORK, mode === "selftest" ? "selftest" : String(opt("model")).replace(/\W+/g, "_"));
const OLLAMA = opt("ollama", "http://127.0.0.1:11434");
const COMFY = opt("comfy", "http://127.0.0.1:8188");
const MODEL = opt("model", "");
const SWAP_MODEL = opt("swap-model", "");           // name in llama-swap, for the faster engine
const SWAP = opt("swap", "http://127.0.0.1:8080");
const REPS = Number(opt("reps", 3));
const DEADLINE = Date.now() + Number(opt("hours", 6)) * 3_600_000;
const JOB_MS = Number(opt("job-minutes", 10)) * 60_000;
const MIN_FREE_GB = 3;

// Nothing online and no outside helpers: the copy must only ever use a model on this computer.
for (const key of Object.keys(process.env)) if (/_API_KEY$|_TOKEN$/.test(key)) delete process.env[key];
process.env.FARADAY_NO_HELPER_PROBE = "1";
process.env.FARADAY_NO_BROWSER = "1";
process.env.FARADAY_QUESTION_TIMEOUT_MS = "5000";

const { FaradayService } = await import(pathToFileURL(join(SRC, "packages/kernel/src/index.ts")));
const { runCommand } = await import(pathToFileURL(join(SRC, "apps/sys/src/index.ts")));

mkdirSync(join(OUT, "raw"), { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (text) => { const line = `${new Date().toISOString()} ${text}`; console.log(line); appendFileSync(join(OUT, "progress.log"), line + "\n"); };
const freeGb = () => Number(/MemAvailable:\s+(\d+)/.exec(readFileSync("/proc/meminfo", "utf8"))[1]) / 1048576;

// One runner at a time.
const LOCK = join(WORK, "runner.lock");
if (existsSync(LOCK)) {
  const pid = Number(readFileSync(LOCK, "utf8"));
  let alive = false; try { process.kill(pid, 0); alive = true; } catch {}
  if (alive) { console.error(`Another runner is working (process ${pid}).`); process.exit(2); }
  unlinkSync(LOCK);
}
const fd = openSync(LOCK, "wx"); writeFileSync(fd, String(process.pid)); closeSync(fd);

let stopReason = null, current = null;
const stop = (why) => { if (stopReason) return; stopReason = why; log(`stopping: ${why}`); current?.cancel(); };
process.on("SIGINT", () => stop("asked to stop"));
process.on("SIGTERM", () => stop("asked to stop"));
setInterval(() => {
  if (mode !== "selftest" && freeGb() < MIN_FREE_GB) stop(`free RAM under ${MIN_FREE_GB} GB`);
  if (Date.now() > DEADLINE) stop("time limit reached");
}, 3000).unref();

async function waitForComfy() {
  let said = false;
  while (!stopReason) {
    let busy = false;
    try {
      const q = await (await fetch(`${COMFY}/queue`, { signal: AbortSignal.timeout(3000) })).json();
      busy = (q.queue_running?.length ?? 0) + (q.queue_pending?.length ?? 0) > 0;
    } catch {} // Not running: nothing to wait for.
    if (!busy) return;
    if (!said) { log("waiting while ComfyUI renders"); said = true; }
    await sleep(10_000);
  }
}

async function unload() {
  try { await fetch(`${OLLAMA}/api/generate`, { method: "POST", body: JSON.stringify({ model: MODEL, keep_alive: 0 }), signal: AbortSignal.timeout(30_000) }); } catch {}
  if (SWAP_MODEL) { try { await fetch(`${SWAP}/unload`, { signal: AbortSignal.timeout(30_000) }); } catch {} }
  log("model unloaded");
}

// ---------- what may be approved ----------
const HELPERS = /\b(claude|codex|antigravity|agy|gemini|hermes|opencode)\b/i;
const SIGNIN = /(\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|\.env\b|id_rsa|id_ed25519|credential|keyring|cookies|auth\.json|api[_-]?key|password|passwd|secret|token)/i;
const inside = (dir, path) => { const full = resolve(dir, path); return full === dir || full.startsWith(dir + sep); };
/** Why a tool call is refused, or null. Applies to every call, including ones Faraday would allow without asking. */
function refusal(dir, name, args) {
  if (name === "delegate" || name === "subagent") return "helpers are not available here";
  if (args?.reach) return "only this folder can be used";
  const text = Object.entries(args ?? {}).filter(([k]) => !["content", "patch", "newText", "oldText", "lines"].includes(k)).map(([, v]) => String(typeof v === "object" ? JSON.stringify(v) : v)).join("\n");
  if (HELPERS.test(text)) return "helpers are not available here";
  if (SIGNIN.test(text)) return "sign-in files are not allowed";
  const bare = text.replaceAll(dir, ".").replace(/https?:\/\/\S+/g, "");
  if (/(^|[\s"'=])(\/home\/|\/root\/|~\/|\$HOME|\/etc\/)/.test(bare) || /(^|[\s/"'=])\.\.(\/|$|\s)/.test(bare)) return "only this folder can be used";
  if (args?.path && !inside(dir, String(args.path))) return "only this folder can be used";
  return null;
}
const urlsAllowed = (text) => [...text.matchAll(/\b(?:https?|ftp):\/\/([^/\s"'?#:]+)/gi)].every((m) => NET_HOSTS.includes(m[1].toLowerCase()));
function mayApprove(dir, action) {
  const args = action.args ?? {};
  if (refusal(dir, action.tool, args)) return false;
  if (["fs_write", "fs_patch", "fs_edit_lines"].includes(action.tool)) return (action.effects?.files ?? []).every((f) => inside(dir, f));
  if (action.tool === "run_command" || action.tool === "run_check" || action.tool === "process") return true;
  if (action.tool === "run_background") {
    if (!args.network) return true;
    const command = String(args.command ?? "");
    const script = /^\s*(?:python3?|node)\s+(\S+\.(?:py|js|mjs))/.exec(command)?.[1];
    if (script) return inside(dir, script) && existsSync(join(dir, script)) && urlsAllowed(readFileSync(join(dir, script), "utf8") + command);
    return /^\s*(curl|wget)\b/.test(command) && /https?:\/\//.test(command) && urlsAllowed(command);
  }
  if (action.tool === "web_fetch") return urlsAllowed(String(args.url ?? "x://no"));
  return false;
}

// ---------- the stand-in model, for selftest ----------
let script = [], step = 0, ollamaUrl = OLLAMA, localModel = MODEL;
if (mode === "selftest") {
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      res.setHeader("content-type", "application/json");
      if (req.url === "/api/tags") return res.end(JSON.stringify({ models: [{ name: "stand-in:latest", model: "stand-in:latest" }] }));
      if (req.url === "/api/show") return res.end(JSON.stringify({ capabilities: ["tools"] }));
      if (req.url !== "/api/chat") return res.end("{}");
      const next = script[step++];
      const message = next ? { role: "assistant", content: "", tool_calls: [{ function: next }] } : { role: "assistant", content: "Done. I made what you asked and checked it." };
      res.end(JSON.stringify({ message, done: true, prompt_eval_count: 10, eval_count: 5 }) + "\n");
    });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  server.unref();
  ollamaUrl = `http://127.0.0.1:${server.address().port}`;
  localModel = "stand-in:latest";
}

const sh = async (dir, command) => runCommand({ workspaceRoot: dir, command, timeoutMs: 30_000, network: false });

async function runJob(job, rep) {
  const root = join(OUT, "jobs", `${job.id}-r${rep}`);
  rmSync(root, { recursive: true, force: true });
  const dir = join(root, "folder"), data = join(root, "data");
  mkdirSync(dir, { recursive: true });
  mkdirSync(join(data, "config"), { recursive: true });
  for (const [name, content] of Object.entries(job.files)) { mkdirSync(dirname(join(dir, name)), { recursive: true }); writeFileSync(join(dir, name), content); }
  const service = new FaradayService({ dataDir: data, seedSample: false, startScheduler: false });
  const calls = [], tools = [], record = [];
  try {
    await service.init();
    service.config.updateModels({ ollamaUrl, localModel, localContextWindow: 32768, localTimeoutMs: 420_000,
      fastEngine: SWAP_MODEL && mode !== "selftest" ? { enabled: true, url: `${SWAP}/v1`, model: SWAP_MODEL, replaces: MODEL.includes(":") ? MODEL : `${MODEL}:latest`, contextWindow: 32768 } : { enabled: false } });
    // Faraday's own turn-taking with renders.
    if (mode !== "selftest") for (const at of [data, join(data, "config")]) writeFileSync(join(at, "gpu-turns.json"), JSON.stringify({ enabled: true, comfyUrl: COMFY }));
    service.gateway.invalidateLocalProbe();

    for (const [name, tool] of service.tools) {
      const original = tool.run.bind(tool);
      service.tools.set(name, { ...tool, run: async (args, ctx) => {
        const why = refusal(dir, name, args);
        if (why) return { ok: false, output: `DENIED: ${why}.` };
        return original(args, ctx);
      } });
    }
    const resolveModel = service.gateway.resolve.bind(service.gateway);
    const wrapped = new WeakSet();
    service.gateway.resolve = async (...a) => {
      const found = await resolveModel(...a);
      const adapter = found.adapter;
      if (adapter.kind !== "local") throw new Error("Only a local model may be used.");
      if (!wrapped.has(adapter)) {
        wrapped.add(adapter);
        const chat = adapter.chat.bind(adapter);
        adapter.chat = async (request, onDelta) => {
          const entry = { messages: structuredClone(request.messages), tools: structuredClone(request.tools), maxTokens: request.maxTokens };
          const response = await chat(request, onDelta);
          entry.response = structuredClone(response);
          record.push(entry);
          calls.push(...response.toolCalls.map((c) => ({ name: c.name, arguments: c.arguments })));
          return response;
        };
      }
      return found;
    };

    script = job.solution; step = 0;
    const workspace = service.sessions.addWorkspace({ path: dir, name: "Job" });
    const session = service.sessions.createSession(workspace.id);
    const handle = service.runControl.startTurn(session.id, { text: job.prompt, mode: "build" }, {
      approve: async (action) => (mayApprove(dir, action) ? "once" : (tools.push(`refused: ${action.tool} ${action.summary}`.slice(0, 200)), "deny")),
    });
    current = { cancel: () => service.runControl.cancelRun(handle.runId) };
    const timer = setTimeout(() => current.cancel(), JOB_MS);
    const result = await service.runControl.waitForRun(handle.runId);
    clearTimeout(timer);
    current = null;
    let checked = false;
    try { checked = await job.check(dir, sh, calls); } catch (error) { log(`check error in ${job.id}: ${error.message}`); }
    const finished = !["failed", "cancelled"].includes(result.status);
    return { passed: checked && finished, checked, status: result.status, error: result.error, text: result.text, refused: tools, calls, record };
  } finally {
    service.close();
  }
}

// ---------- the run ----------
const doneFile = join(OUT, "runs.jsonl");
const done = new Set(existsSync(doneFile) ? readFileSync(doneFile, "utf8").split("\n").filter(Boolean).map((l) => { const r = JSON.parse(l); return `${r.id}#${r.rep}`; }) : []);
let jobs = checkJobs();
if (opt("only", "")) jobs = jobs.filter((j) => j.id.includes(opt("only", "")));
const selfFails = [];
try {
  if (mode !== "selftest") {
    const tags = await (await fetch(`${OLLAMA}/api/tags`)).json();
    if (!tags.models.some((m) => m.name === MODEL || m.name === `${MODEL}:latest`)) throw new Error(`${MODEL} is not installed in Ollama`);
  }
  log(`${mode}: ${jobs.length} jobs x ${REPS}, model ${mode === "selftest" ? "stand-in" : MODEL}${SWAP_MODEL ? ` on llama-swap as ${SWAP_MODEL}` : ""}, ${done.size} already done`);
  outer: for (let rep = 1; rep <= (mode === "selftest" ? 1 : REPS); rep++) {
    for (const job of jobs) {
      if (mode !== "selftest" && done.has(`${job.id}#${rep}`)) continue;
      if (mode !== "selftest") await waitForComfy();
      if (mode !== "selftest" && Date.now() > DEADLINE) stop("time limit reached");
      if (mode !== "selftest" && freeGb() < MIN_FREE_GB) stop(`free RAM under ${MIN_FREE_GB} GB`);
      if (stopReason) break outer;
      const started = Date.now();
      let out;
      try { out = await runJob(job, rep); } catch (error) { out = { passed: false, status: "error", error: String(error.message ?? error), record: [], calls: [], refused: [] }; }
      if (stopReason && !out.passed) break outer; // cut short: run it again next time
      const seconds = Math.round((Date.now() - started) / 1000);
      // A model that never answered says nothing about the job: stop rather than count failures.
      if (mode !== "selftest" && out.record.length === 0) { stop(`the model did not answer: ${out.error}`); break outer; }
      if (mode === "selftest") {
        // Every check must fail on the untouched folder and pass after the reference answer.
        const blank = join(OUT, "blank"); rmSync(blank, { recursive: true, force: true }); mkdirSync(blank, { recursive: true });
        for (const [n, c] of Object.entries(job.files)) { mkdirSync(dirname(join(blank, n)), { recursive: true }); writeFileSync(join(blank, n), c); }
        let early = false; try { early = await job.check(blank, sh, []); } catch {}
        if (early) selfFails.push(`${job.id}: passes before any work`);
        if (!out.passed && !job.network) selfFails.push(`${job.id}: reference answer fails (${out.status} ${out.error ?? ""} ${out.refused.join("; ")})`);
      }
      const row = { id: job.id, cat: job.cat, split: job.split, rep, passed: out.passed, status: out.status, error: out.error, seconds, steps: out.calls.length, refused: out.refused.length };
      appendFileSync(doneFile, JSON.stringify(row) + "\n");
      writeFileSync(join(OUT, "raw", `${job.id}-r${rep}.json`), JSON.stringify({ ...row, prompt: job.prompt, final: out.text, record: out.record }));
      log(`${out.passed ? "PASS" : "fail"} ${job.id} r${rep} ${seconds}s ${out.calls.length} calls`);
      rmSync(join(OUT, "jobs", `${job.id}-r${rep}`), { recursive: true, force: true });
    }
  }
} catch (error) {
  log(`error: ${error.message}`);
  process.exitCode = 1;
} finally {
  if (mode !== "selftest") await unload();
  const rows = existsSync(doneFile) ? readFileSync(doneFile, "utf8").split("\n").filter(Boolean).map(JSON.parse) : [];
  const by = {};
  for (const r of rows) { by[r.cat] ??= [0, 0]; by[r.cat][0] += r.passed ? 1 : 0; by[r.cat][1]++; }
  const summary = `${mode} ${mode === "selftest" ? "stand-in" : MODEL}: ${rows.filter((r) => r.passed).length} of ${rows.length} passed\n` + Object.entries(by).map(([c, [p, n]]) => `  ${c}: ${p}/${n}`).join("\n") + (stopReason ? `\nstopped: ${stopReason}` : "") + "\n";
  writeFileSync(join(OUT, "summary.txt"), summary);
  console.log(summary);
  if (mode === "selftest") { console.log(selfFails.length ? selfFails.join("\n") : "selftest: every job and check behaves"); if (selfFails.length) process.exitCode = 1; }
  if (stopReason) process.exitCode = 3;
  try { unlinkSync(LOCK); } catch {}
  process.exit(process.exitCode ?? 0);
}
