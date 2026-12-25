#!/usr/bin/env node
// Live owner-path browser check. Separate from the fast Demo smoke test.
// Starts a temp daemon with real Ollama (gemma4:12b), runs one Work task and
// one Fleet benchmark through the UI, and writes only under a temp folder.

import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { cp, mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const jsonMode = process.argv.includes("--json");
const fixture = join(root, "fixtures", "calc-demo");
const MODEL = "gemma4:12b";
const OLLAMA_URL = "http://127.0.0.1:11434";
const WORK_TIMEOUT_MS = Number(process.env.FARADAY_LIVE_WORK_TIMEOUT_MS ?? 420_000);
const BENCH_TIMEOUT_MS = Number(process.env.FARADAY_LIVE_BENCH_TIMEOUT_MS ?? 600_000);
const PROMPT = "Fix the failing test in this project. Edit src/calc.mjs, run the check, and report the result.";

function freePort() {
  return new Promise((resolvePromise, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close(() => resolvePromise(port));
    });
  });
}

function chromePath() {
  const candidates = [
    process.env.FARADAY_CHROME_PATH,
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ].filter(Boolean);
  return candidates.find((candidate) => existsSync(candidate));
}

async function waitFor(fn, timeoutMs, label) {
  const started = Date.now();
  let lastError;
  while (Date.now() - started < timeoutMs) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 250));
  }
  throw new Error(`Timed out waiting for ${label}${lastError ? `: ${lastError.message}` : ""}`);
}

async function checkOllama() {
  let res;
  try {
    res = await fetch(`${OLLAMA_URL}/api/tags`, { signal: AbortSignal.timeout(5000) });
  } catch (error) {
    throw new Error(`Ollama is not reachable at ${OLLAMA_URL}: ${error instanceof Error ? error.message : String(error)}`);
  }
  if (!res.ok) throw new Error(`Ollama at ${OLLAMA_URL} returned HTTP ${res.status}.`);
  const data = await res.json();
  const model = (data.models ?? []).find((entry) => entry.name === MODEL);
  if (!model) throw new Error(`Ollama model ${MODEL} is not installed at ${OLLAMA_URL}. Run: faraday fleet models`);
  if (Array.isArray(model.capabilities) && !model.capabilities.includes("tools")) {
    throw new Error(`Ollama model ${MODEL} does not report the tools capability.`);
  }
}

async function main() {
  let browser;
  let daemon;
  let temp;
  const logs = [];
  const steps = [];
  try {
    const chrome = chromePath();
    if (!chrome) throw new Error("No Chrome or Chromium binary found. Set FARADAY_CHROME_PATH.");
    let chromium;
    try {
      ({ chromium } = await import("playwright-core"));
    } catch {
      throw new Error("playwright-core is not installed. Run npm install in the v2 folder.");
    }
    await checkOllama();

    temp = await mkdtemp(join(tmpdir(), "faraday-live-check-"));
    const dataDir = join(temp, "data");
    const workspaceDir = join(temp, "workspace");
    await cp(fixture, workspaceDir, { recursive: true });
    const port = await freePort();
    const env = {
      ...process.env,
      FARADAY_HOME: dataDir,
      FARADAY_WORK_DIR: join(temp, "work"),
      FARADAY_PORT: String(port),
      FARADAY_HOST: "127.0.0.1",
      FARADAY_NO_OPEN: "1",
    };
    delete env.FARADAY_FORCE_DEMO;
    daemon = spawn(process.execPath, ["--disable-warning=ExperimentalWarning", join(root, "apps/daemon/src/main.ts")], {
      cwd: root,
      env,
      stdio: ["ignore", "pipe", "pipe"],
    });
    daemon.stdout.on("data", (chunk) => logs.push(String(chunk)));
    daemon.stderr.on("data", (chunk) => logs.push(String(chunk)));
    const control = await waitFor(
      () => {
        const path = join(dataDir, "control.json");
        if (!existsSync(path)) return null;
        const parsed = JSON.parse(readFileSync(path, "utf8"));
        return parsed?.port === port ? parsed : null;
      },
      20_000,
      "daemon control.json",
    );
    const token = readFileSync(join(dataDir, "control.token"), "utf8").trim();
    const baseUrl = control.url;
    const api = async (path, init = {}) => {
      const res = await fetch(`${baseUrl}api${path}`, {
        ...init,
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json", ...(init.headers ?? {}) },
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(`${init.method ?? "GET"} ${path} failed: ${body.error ?? res.status}`);
      return body;
    };
    await waitFor(async () => (await api("/health")).ok !== undefined, 15_000, "daemon health");
    const boot = await api("/bootstrap");
    const chosen = boot.routes?.find((route) => route.route === "auto")?.chosen;
    if (chosen !== MODEL) {
      throw new Error(`Auto route resolves to ${chosen ?? "unknown"}, expected ${MODEL}. Set the local model to ${MODEL} first.`);
    }

    browser = await chromium.launch({ executablePath: chrome, headless: true, args: ["--no-sandbox", "--disable-dev-shm-usage"] });
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    await page.addInitScript((key) => window.localStorage.setItem("faraday.key", key), token);
    await page.goto(baseUrl, { waitUntil: "domcontentloaded", timeout: 20_000 });
    await page.locator(".fa-app").waitFor({ timeout: 20_000 });

    const nav = async (label) => {
      await page.locator(".fa-nav-item").filter({ hasText: label }).first().click();
      await page.locator(".fa-crumb").filter({ hasText: label }).first().waitFor({ timeout: 10_000 });
    };

    // 1. Work task with gemma4:12b through the real UI.
    await nav("Work");
    await page.getByRole("heading", { name: /What should we build today/i }).waitFor({ timeout: 10_000 });
    await page.locator(".fa-ws-chip-add").click();
    await page.locator('input[aria-label="Workspace path"]').fill(workspaceDir);
    await page.locator('input[aria-label="Workspace name"]').fill("Live check copy");
    await page.getByRole("button", { name: "Add", exact: true }).click();
    const wsChip = page.locator(".fa-ws-chip").filter({ hasText: "Live check copy" }).first();
    await wsChip.waitFor({ timeout: 10_000 });
    await wsChip.click();
    const addedWorkspace = (await api("/bootstrap")).workspaces.find((entry) => entry.path === workspaceDir);
    if (!addedWorkspace) throw new Error("Added workspace was not found in the daemon state.");
    const workspaceId = addedWorkspace.id;
    await page.getByRole("textbox", { name: "Message Faraday" }).fill(PROMPT);
    await page.keyboard.press("Enter");
    await page.locator(".fa-session-view").waitFor({ timeout: 15_000 });
    const workStarted = Date.now();
    let approvals = 0;
    let run;
    const workDeadline = Date.now() + WORK_TIMEOUT_MS;
    while (Date.now() < workDeadline) {
      const allow = page.locator(".fa-approval.is-pending").getByRole("button", { name: "Allow once" });
      if ((await allow.count()) > 0) {
        await allow.first().click();
        approvals++;
        await page.waitForTimeout(300);
        continue;
      }
      if ((await page.locator(".fa-receipt").count()) > 0) break;
      const current = await api("/bootstrap");
      run = current.runs.find((entry) => entry.workspaceId === workspaceId);
      if (run && ["failed", "cancelled"].includes(run.status)) {
        throw new Error(`Work run ${run.status}: ${run.error ?? "unknown error"}`);
      }
      await page.waitForTimeout(500);
    }
    if ((await page.locator(".fa-receipt").count()) === 0) {
      const current = await api("/bootstrap");
      const latest = current.runs.find((entry) => entry.workspaceId === workspaceId);
      throw new Error(`Work run did not finish within ${WORK_TIMEOUT_MS} ms (status ${latest?.status ?? "missing"}${latest?.error ? `: ${latest.error}` : ""}).`);
    }
    const workDurationMs = Date.now() - workStarted;
    const afterWork = await api("/bootstrap");
    run = afterWork.runs.find((entry) => entry.workspaceId === workspaceId);
    if (!run || run.status !== "done") throw new Error(`Work run did not finish: ${run?.status ?? "missing"} ${run?.error ?? ""}`);
    if (run.model !== MODEL) throw new Error(`Work run used ${run.model}, expected ${MODEL}.`);
    const receiptText = (await page.locator(".fa-receipt").first().innerText()).replace(/\s+/g, " ").trim();
    if (!receiptText.includes(MODEL)) throw new Error(`Receipt did not name ${MODEL}: ${receiptText}`);
    const fixed = (await readFile(join(workspaceDir, "src", "calc.mjs"), "utf8")).includes("return a + b;");
    if (!fixed) throw new Error("Work run did not fix src/calc.mjs.");
    const runChecks = afterWork.checks.filter((check) => check.runId === run.id && check.passed === true);
    if (runChecks.length === 0) throw new Error("Work run did not record a passing check.");
    const runMetrics = afterWork.metrics.filter((metric) => metric.meta?.runId === run.id);
    const modelCalls = runMetrics.filter((metric) => metric.kind === "model_call");
    const finishEvent = afterWork.events.find((event) => event.runId === run.id && event.type === "turn.finished");
    const stepsCount = typeof finishEvent?.data?.steps === "number" ? finishEvent.data.steps : modelCalls.length;
    const work = {
      runId: run.id,
      model: run.model,
      status: run.status,
      steps: stepsCount,
      approvals,
      toolCalls: runMetrics.filter((metric) => metric.kind === "tool_call").length,
      tokensIn: modelCalls.reduce((sum, metric) => sum + metric.tokensIn, 0),
      tokensOut: modelCalls.reduce((sum, metric) => sum + metric.tokensOut, 0),
      ttftMs: modelCalls.find((metric) => typeof metric.meta?.ttftMs === "number")?.meta?.ttftMs,
      checkPassed: true,
      fileFixed: fixed,
      durationMs: workDurationMs,
      receipt: receiptText,
    };
    steps.push(`Work ${MODEL} finished in ${stepsCount} steps with ${approvals} approvals; check passed`);

    // 2. Fleet benchmark with gemma4:12b through the real UI.
    await nav("Fleet");
    await page.getByRole("heading", { name: "Local model", exact: true }).waitFor({ timeout: 10_000 });
    await page.getByText(`Configured: ${MODEL}`, { exact: false }).first().waitFor({ timeout: 10_000 });
    const modelChip = page.locator(".fa-ws-chip").filter({ hasText: MODEL }).first();
    if ((await modelChip.count()) > 0) await modelChip.click();
    await page.getByRole("button", { name: "Run benchmark" }).click();
    await page.getByRole("button", { name: "Running benchmark…" }).waitFor({ timeout: 5000 }).catch(() => {});
    const benchStarted = Date.now();
    let report;
    let benchError = "";
    const benchDeadline = Date.now() + BENCH_TIMEOUT_MS;
    while (Date.now() < benchDeadline) {
      const list = await api("/benchmarks");
      if (Array.isArray(list) && list.length > 0) {
        report = list[0];
        break;
      }
      const errorToast = page.locator(".fa-toast-error").last();
      if ((await errorToast.count()) > 0) {
        benchError = (await errorToast.innerText()).replace(/\s+/g, " ").trim();
        if (benchError) break;
      }
      const runButton = page.getByRole("button", { name: "Run benchmark" });
      if ((await runButton.count()) > 0 && (await runButton.isEnabled())) {
        await page.waitForTimeout(500);
        const after = await api("/benchmarks");
        if (Array.isArray(after) && after.length > 0) {
          report = after[0];
          break;
        }
        const lateToast = page.locator(".fa-toast-error").last();
        if ((await lateToast.count()) > 0) {
          benchError = (await lateToast.innerText()).replace(/\s+/g, " ").trim();
          if (benchError) break;
        }
        benchError = "Benchmark request finished without a report.";
        break;
      }
      await page.waitForTimeout(1000);
    }
    if (!report) throw new Error(benchError ? `Fleet benchmark failed: ${benchError}` : "Timed out waiting for the Fleet benchmark report.");
    const benchDurationMs = Date.now() - benchStarted;
    await page.getByText(`${report.passed}/${report.total} passed`, { exact: false }).first().waitFor({ timeout: 15_000 });
    if (report.model !== MODEL) throw new Error(`Benchmark used ${report.model}, expected ${MODEL}.`);
    if (report.modelKind !== "local") throw new Error(`Benchmark model kind was ${report.modelKind}, expected local.`);
    if ((report.fallbackCount ?? 0) !== 0) throw new Error(`Benchmark recorded ${report.fallbackCount} fallback(s).`);
    if (report.aborted) throw new Error("Benchmark stopped after a timeout.");
    if (report.passed !== report.total || report.total !== 7) {
      const failed = report.scenarios.filter((scenario) => !scenario.passed).map((scenario) => `${scenario.id}: ${scenario.error ?? scenario.detail ?? "failed"}`);
      throw new Error(`Benchmark passed ${report.passed}/${report.total}: ${failed.join("; ")}`);
    }
    const benchmark = {
      id: report.id,
      model: report.model,
      modelKind: report.modelKind,
      passed: report.passed,
      total: report.total,
      passRate: report.passRate,
      avgLatencyMs: report.avgLatencyMs,
      avgTtftMs: report.avgTtftMs,
      toolPassRate: report.toolPassRate,
      tokensIn: report.tokensIn,
      tokensOut: report.tokensOut,
      costUsd: report.costUsd,
      fallbackCount: report.fallbackCount ?? 0,
      durationMs: benchDurationMs,
      scenarios: report.scenarios.map((scenario) => ({ id: scenario.id, passed: scenario.passed, durationMs: scenario.durationMs })),
    };
    steps.push(`Fleet benchmark ${report.passed}/${report.total} passed with ${MODEL}; 0 fallbacks`);

    if (pageErrors.length > 0) throw new Error(`Page errors: ${pageErrors.join("; ")}`);
    const detail = `Live UI check passed with ${MODEL}: Work ${work.steps} steps, ${work.approvals} approvals, check passed; Fleet benchmark ${benchmark.passed}/${benchmark.total} (${Math.round(benchmark.passRate * 100)}%), avg ${benchmark.avgLatencyMs} ms, TTFT ${benchmark.avgTtftMs ?? "n/a"} ms, tool pass ${Math.round(benchmark.toolPassRate * 100)}%, tokens ${benchmark.tokensIn}/${benchmark.tokensOut}, fallbacks ${benchmark.fallbackCount}.`;
    const result = { ok: true, detail, steps, work, benchmark };
    if (jsonMode) console.log(JSON.stringify(result));
    else {
      console.log("Live UI check passed.");
      for (const step of steps) console.log(`- ${step}`);
      console.log(`Work: ${work.steps} steps, ${work.approvals} approvals, ${work.tokensIn}/${work.tokensOut} tokens, TTFT ${work.ttftMs ?? "n/a"} ms, ${work.durationMs} ms`);
      console.log(`Benchmark: ${benchmark.passed}/${benchmark.total} passed, avg ${benchmark.avgLatencyMs} ms, TTFT ${benchmark.avgTtftMs ?? "n/a"} ms, tool pass ${Math.round(benchmark.toolPassRate * 100)}%, tokens ${benchmark.tokensIn}/${benchmark.tokensOut}, fallbacks ${benchmark.fallbackCount}, ${benchmark.durationMs} ms`);
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    const tail = logs.join("").trim().split("\n").slice(-8).join("\n");
    if (jsonMode) console.log(JSON.stringify({ ok: false, detail: `${message}${tail ? ` | daemon: ${tail}` : ""}`, steps }));
    else console.error(`Live UI check failed: ${message}${tail ? `\nDaemon log:\n${tail}` : ""}`);
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (daemon) {
      try {
        daemon.kill("SIGTERM");
      } catch {
        // already gone
      }
      await new Promise((resolvePromise) => setTimeout(resolvePromise, 300));
      try {
        daemon.kill("SIGKILL");
      } catch {
        // already gone
      }
    }
    if (temp) await rm(temp, { recursive: true, force: true });
  }
}

await main();
