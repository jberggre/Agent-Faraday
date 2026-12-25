#!/usr/bin/env node
// Browser smoke test: starts a temp daemon with the Demo model, visits all
// seven screens and runs the main owner flows. Writes only under a temp folder.

import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const jsonMode = process.argv.includes("--json");
const fixture = join(root, "fixtures", "calc-demo");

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
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 200));
  }
  throw new Error(`Timed out waiting for ${label}${lastError ? `: ${lastError.message}` : ""}`);
}

async function main() {
  const chrome = chromePath();
  if (!chrome) throw new Error("No Chrome or Chromium binary found. Set FARADAY_CHROME_PATH.");
  let chromium;
  try {
    ({ chromium } = await import("playwright-core"));
  } catch {
    throw new Error("playwright-core is not installed. Run npm install in the v2 folder.");
  }
  const temp = await mkdtemp(join(tmpdir(), "faraday-smoke-"));
  const dataDir = join(temp, "data");
  const workspaceDir = join(temp, "workspace");
  await cp(fixture, workspaceDir, { recursive: true });
  const port = await freePort();
  // Point Ollama at a port nothing listens on, so the wizard sees "Ollama not running" and no real models are used.
  const deadOllamaPort = await freePort();
  await mkdir(join(dataDir, "config"), { recursive: true });
  await writeFile(join(dataDir, "config", "faraday.json"), "{}\n");
  await writeFile(join(dataDir, "config", "models.json"), JSON.stringify({ ollamaUrl: `http://127.0.0.1:${deadOllamaPort}` }, null, 2));
  const logs = [];
  const daemon = spawn(process.execPath, ["--disable-warning=ExperimentalWarning", join(root, "apps/daemon/src/main.ts")], {
    cwd: root,
    env: {
      ...process.env,
      FARADAY_HOME: dataDir,
      FARADAY_WORK_DIR: join(temp, "work"),
      FARADAY_PORT: String(port),
      FARADAY_HOST: "127.0.0.1",
      FARADAY_FORCE_DEMO: "1",
      FARADAY_NO_OPEN: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  daemon.stdout.on("data", (chunk) => logs.push(String(chunk)));
  daemon.stderr.on("data", (chunk) => logs.push(String(chunk)));
  let browser;
  const steps = [];
  try {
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
    const workspace = await api("/workspaces", {
      method: "POST",
      body: JSON.stringify({ path: workspaceDir, name: "Smoke copy" }),
    });

    browser = await chromium.launch({ executablePath: chrome, headless: true, args: ["--no-sandbox", "--disable-dev-shm-usage"] });
    const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    await page.addInitScript((key) => window.localStorage.setItem("faraday.key", key), token);
    await page.goto(baseUrl, { waitUntil: "domcontentloaded", timeout: 20_000 });
    await page.locator(".fa-app").waitFor({ timeout: 20_000 });

    // 0. Setup wizard opens on a first run. Machine facts come from the daemon; Ollama is down here.
    const wizard = page.getByRole("dialog", { name: "Set up Faraday" });
    await wizard.waitFor({ timeout: 15_000 });
    await wizard.getByText(/\d+\.\d GB RAM/).waitFor({ timeout: 10_000 });
    await wizard.getByText(/graphics memory|Faraday found no graphics card|graphics found/).waitFor({ timeout: 10_000 });
    await wizard.getByRole("button", { name: "Next" }).click();
    await wizard.getByText("Ollama is not running", { exact: false }).waitFor({ timeout: 15_000 });
    await wizard.getByRole("button", { name: "Retry" }).waitFor({ timeout: 10_000 });
    await wizard.getByRole("button", { name: "Next" }).click();
    await wizard.getByRole("button", { name: /Search Hugging Face for more/ }).waitFor({ timeout: 10_000 });
    await wizard.getByRole("button", { name: "Next" }).click();
    await wizard.getByText("No installed model can be tested yet", { exact: false }).waitFor({ timeout: 10_000 });
    await wizard.getByRole("button", { name: "Continue" }).click();
    await wizard.getByRole("heading", { name: "Results", exact: true }).waitFor({ timeout: 10_000 });
    await wizard.getByRole("button", { name: "Skip setup" }).click();
    await wizard.waitFor({ state: "detached", timeout: 10_000 });
    const afterSkip = await api("/setup");
    if (afterSkip.dismissed !== true) throw new Error("Skipping the wizard did not record dismissed.");
    steps.push("Setup wizard opened on first run, showed machine facts and Ollama retry, then Skip dismissed it");

    const nav = async (label) => {
      await page.locator(".fa-nav-item").filter({ hasText: label }).first().click();
      await page.locator(".fa-crumb").filter({ hasText: label }).first().waitFor({ timeout: 10_000 });
    };

    // 1. Today
    await page.locator(".fa-crumb").filter({ hasText: "Today" }).waitFor({ timeout: 10_000 });
    await page.getByText("Brief", { exact: false }).first().waitFor({ timeout: 10_000 });
    await page.locator(".fa-nebula").first().waitFor({ timeout: 10_000 });
    steps.push("Today screen loaded with the shared Nebula mark");

    // 2. Work: Demo run, approvals, check, revert
    await nav("Work");
    await page.getByRole("heading", { name: /What can I help with/i }).waitFor({ timeout: 10_000 });
    await page.locator(".fa-landing-nebula").waitFor({ timeout: 10_000 });
    await page.locator(".fa-ws-chip").filter({ hasText: "Smoke copy" }).click();
    await page.getByLabel("Mode", { exact: true }).selectOption("build");
    await page.getByRole("textbox", { name: "Message Faraday" }).fill("Fix the failing test in this project.");
    await page.getByRole("button", { name: /^Send/ }).click();
    await page.locator(".fa-session-view").waitFor({ timeout: 15_000 });
    let approvals = 0;
    for (let i = 0; i < 5; i++) {
      if ((await page.locator(".fa-receipt").count()) > 0) break;
      const allow = page.locator(".fa-approval.is-pending").getByRole("button", { name: "Allow once" });
      try {
        await allow.waitFor({ state: "visible", timeout: i === 0 ? 20_000 : 10_000 });
        await allow.click();
        approvals++;
        await page.waitForTimeout(350);
      } catch {
        await page.waitForTimeout(400);
      }
    }
    await page.locator(".fa-receipt").waitFor({ timeout: 30_000 });
    await page.locator(".fa-msg-assistant").filter({ hasText: "Fixed src/calc.mjs" }).waitFor({ timeout: 15_000 });
    const fixed = (await readFile(join(workspaceDir, "src", "calc.mjs"), "utf8")).includes("return a + b;");
    if (!fixed) throw new Error("Demo run did not fix src/calc.mjs.");
    if (approvals < 2) throw new Error(`Expected at least 2 approvals in the Demo run, saw ${approvals}.`);
    steps.push(`Work Demo run finished with ${approvals} approvals and a passing check`);

    const revertButton = page.getByRole("button", { name: /Revert run/i }).first();
    await revertButton.waitFor({ state: "visible", timeout: 10_000 });
    await revertButton.click();
    await waitFor(async () => (await readFile(join(workspaceDir, "src", "calc.mjs"), "utf8")).includes("return a - b;"), 10_000, "revert to restore src/calc.mjs");
    steps.push("Work revert restored the file");

    // 3. Fleet: chain of command org chart. Tool cards moved to Connect as accordion rows.
    await nav("Fleet");
    await page.getByRole("heading", { name: "Org chart", exact: true }).waitFor({ timeout: 10_000 });
    steps.push("Fleet showed the org chart");

    // Connect: local model card, benchmark card, parallel runs and helper check refresh, opened from their accordion rows.
    await nav("Connect");
    const advanced = page.locator("details.fa-connect-advanced");
    await advanced.locator("summary").click();
    await page.getByRole("button", { name: /Local model connection/i }).click();
    await page.getByRole("heading", { name: "Local model", exact: true }).waitFor({ timeout: 10_000 });
    await page.getByRole("button", { name: /Built-in self-test/i }).click();
    await page.getByRole("heading", { name: /Built-in self-test/i }).waitFor({ timeout: 10_000 });
    await page.getByRole("button", { name: /Parallel helper runs/i }).click();
    await page.getByRole("heading", { name: "Parallel helper runs" }).waitFor({ timeout: 10_000 });
    await page.getByRole("button", { name: /Helper checks/i }).click();
    await page.getByRole("button", { name: /Refresh checks/i }).click();
    await page.getByText(/Helper checks refreshed/i).first().waitFor({ timeout: 15_000 });
    await page.getByText("Helper checks", { exact: false }).first().waitFor({ timeout: 10_000 });
    steps.push("Connect loaded local model, benchmark card and refreshed helper checks");

    // 4. Library: add a fact
    await nav("Library");
    await page.getByRole("heading", { name: "Library", exact: true }).waitFor({ timeout: 10_000 });
    const factBox = page.getByPlaceholder("e.g. I prefer small pull requests with tests.");
    await factBox.fill("Smoke fact: prefer small diffs with checks.");
    await page.getByRole("button", { name: "Save fact" }).click();
    await page.getByText("Smoke fact: prefer small diffs with checks.").waitFor({ timeout: 10_000 });
    await page.getByRole("tab", { name: /Skills/ }).click();
    await page.getByRole("heading", { name: "Import Markdown" }).waitFor({ timeout: 10_000 });
    steps.push("Library saved a memory fact and loaded skill settings");

    // 5. Automate: create a job
    await nav("Automate");
    await page.getByRole("heading", { name: "Automate", exact: true }).waitFor({ timeout: 10_000 });
    await page.getByRole("heading", { name: "Missions and loops" }).waitFor({ timeout: 10_000 });
    await page.getByRole("button", { name: /New job/i }).first().click();
    await page.getByPlaceholder("Nightly review").fill("Smoke job");
    await page.getByPlaceholder("Review the repo for risks and write a short report. Do not edit files.").fill("Plan a small change in this project.");
    await page.getByRole("button", { name: "Create job" }).click();
    await page.getByText("Smoke job").first().waitFor({ timeout: 10_000 });
    steps.push("Automate created a job");

    // 6. Connect: marketplace tab and advanced section (declaration records were removed)
    await nav("Connect");
    await page.getByRole("heading", { name: "Connect", exact: true }).waitFor({ timeout: 10_000 });
    await page.getByRole("tab", { name: /Marketplace/ }).click();
    await page.getByText(/Install shows a command|Everything here is connected/).first().waitFor({ timeout: 10_000 });
    await page.getByRole("tab", { name: /Connected/ }).click();
    const advancedSection = page.locator("details.fa-connect-advanced");
    if (await advancedSection.evaluate((el) => !el.open)) await advancedSection.locator("summary").click();
    await page.getByRole("heading", { name: "Outside apps" }).waitFor({ timeout: 10_000 });
    await page.getByRole("button", { name: /Built-in self-test/i }).waitFor({ timeout: 10_000 });
    steps.push("Connect showed the marketplace and the advanced section");

    // 7. Settings: Agent tab, health check, sandbox test and Cloud Fence safety test
    await nav("Settings");
    await page.getByRole("heading", { name: "Settings", exact: true }).waitFor({ timeout: 10_000 });
    await page.getByRole("tab", { name: "Agent" }).click();
    await page.getByRole("heading", { name: "Agent settings" }).waitFor({ timeout: 10_000 });
    await page.getByRole("tab", { name: "Models", exact: true }).click();
    await page.getByRole("heading", { name: "Test results", exact: true }).waitFor({ timeout: 10_000 });
    await page.getByText("Ollama is not running", { exact: false }).first().waitFor({ timeout: 10_000 });
    await page.getByRole("button", { name: "Open setup wizard" }).waitFor({ timeout: 10_000 });
    steps.push("Settings Models tab showed machine facts, Ollama status and the results table");
    await page.getByRole("tab", { name: "Advanced" }).click();
    await page.getByRole("button", { name: /Health check/i }).click();
    await page.getByText(/Health check:/).first().waitFor({ timeout: 15_000 });
    await page.getByRole("tab", { name: "Safety" }).click();
    await page.getByRole("button", { name: /Test sandbox now/i }).click();
    await page.locator(".fa-result-panel").filter({ hasText: /passed/i }).first().waitFor({ timeout: 20_000 });
    await page.getByRole("button", { name: /Run safety test/i }).click();
    await page.getByText(/Safety test passed/i).waitFor({ timeout: 10_000 });
    steps.push("Settings ran the health check, sandbox test and Cloud Fence safety test");

    if (pageErrors.length > 0) throw new Error(`Page errors: ${pageErrors.join("; ")}`);
    const detail = `${steps.join("; ")}. Workspace ${workspace.id}.`;
    if (jsonMode) console.log(JSON.stringify({ ok: true, detail, steps }));
    else console.log(`UI smoke passed.\n- ${steps.join("\n- ")}`);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    const tail = logs.join("").trim().split("\n").slice(-8).join("\n");
    if (jsonMode) console.log(JSON.stringify({ ok: false, detail: `${message}${tail ? ` | daemon: ${tail}` : ""}`, steps }));
    else console.error(`UI smoke failed: ${message}${tail ? `\nDaemon log:\n${tail}` : ""}`);
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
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
    await rm(temp, { recursive: true, force: true });
  }
}

await main();
