// Fixed harness eval suite. Each scenario runs in a temp copy of the sample
// project against a fresh service, so the owner's data and files stay intact.

import { askWithFallback } from "./thinking.ts";
import { chmod, cp, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { execFile } from "node:child_process";
import type {
  ApprovalDecision,
  BenchmarkReport,
  BenchmarkScenarioResult,
  RunMode,
} from "@faraday/protocol";
import { clampText, newId, nowUnix } from "@faraday/protocol";
import type { FaradayService } from "./service.ts";
import { listOllamaModels } from "./models.ts";

export const MONITOR_PROMPT = "Run the Faraday harness monitor: health check, benchmark and report.";

const REPO_ROOT = resolve(fileURLToPath(new URL("../../../", import.meta.url)));
const FIXTURE = resolve(fileURLToPath(new URL("../../../fixtures/calc-demo", import.meta.url)));
const SMOKE_SCRIPT = resolve(fileURLToPath(new URL("../../../scripts/ui-smoke.mjs", import.meta.url)));

export interface BenchmarkOptions {
  model?: string;
  includeUi?: boolean;
  analyze?: boolean;
  liveHelpers?: boolean;
  timeoutMs?: number;
}

interface ScenarioSpec {
  id: string;
  title: string;
  run: () => Promise<{ passed: boolean; detail?: string; error?: string }>;
}

const FAKE_CLAUDE = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
echo "Review report: no defects found."
exit 0
`;

function runNode(args: string[], options: { cwd?: string; env?: NodeJS.ProcessEnv; timeoutMs: number }): Promise<{ code: number; stdout: string; stderr: string }> {
  return new Promise((resolvePromise) => {
    execFile(process.execPath, args, { cwd: options.cwd, env: options.env, timeout: options.timeoutMs, maxBuffer: 4_000_000 }, (error, stdout, stderr) => {
      const code = error && typeof (error as { code?: unknown }).code === "number" ? Number((error as { code: number }).code) : error ? 1 : 0;
      resolvePromise({ code, stdout: String(stdout), stderr: String(stderr) });
    });
  });
}

export async function runBenchmarkSuite(host: FaradayService, options: BenchmarkOptions = {}): Promise<BenchmarkReport> {
  const { FaradayService } = await import("./service.ts");
  const root = await mkdtemp(join(tmpdir(), "faraday-bench-"));
  const dataDir = join(root, "data");
  const workspaceDir = join(root, "workspace");
  const mockBin = join(root, "bin");
  await mkdir(mockBin, { recursive: true });
  await writeFile(join(mockBin, "claude"), FAKE_CLAUDE, "utf8");
  await chmod(join(mockBin, "claude"), 0o755);
  await cp(FIXTURE, workspaceDir, { recursive: true });

  const previousPath = process.env.PATH ?? "";
  const timeoutMs = options.timeoutMs ?? 240_000;
  const svc = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
  try {
    const hostModels = host.config.config.models;
    const fastModel = hostModels.fastEngine.model;
    const forceDemo = process.env.FARADAY_FORCE_DEMO === "1";
    const expectedModel = options.model?.trim() || hostModels.localModel;
    if (!forceDemo) {
      let installed: string[] = [];
      try {
        installed = (await listOllamaModels(hostModels.ollamaUrl)).map((model) => model.name);
      } catch (error) {
        throw new Error(`Cannot list local models at ${hostModels.ollamaUrl}: ${error instanceof Error ? error.message : String(error)}`);
      }
      if (!installed.includes(expectedModel) && !installed.includes(`${expectedModel}:latest`)) {
        throw new Error(`Local model ${expectedModel} is not installed in Ollama at ${hostModels.ollamaUrl}. Installed: ${installed.join(", ") || "none"}. Run: faraday fleet models`);
      }
    }
    svc.config.updateModels({ ...hostModels, localModel: expectedModel, localTimeoutMs: Math.min(hostModels.localTimeoutMs || timeoutMs, timeoutMs) });
    svc.config.updateSearch(host.config.config.search);
    svc.config.updatePrivacy(host.config.config.privacy);
    svc.gateway.invalidateLocalProbe();
    await svc.init();
    const workspace = svc.sessions.addWorkspace({ path: workspaceDir, name: "Benchmark copy" });
    let aborted = false;
    let currentStats: Partial<BenchmarkScenarioResult> = {};

    const resetWorkspace = async (): Promise<void> => {
      await rm(workspaceDir, { recursive: true, force: true });
      await cp(FIXTURE, workspaceDir, { recursive: true });
    };

    const runTurn = async (spec: {
      mode: RunMode;
      prompt: string;
      access?: "ask" | "auto" | "full";
      decision?: ApprovalDecision;
    }): Promise<{
      passed: boolean;
      detail: string;
      error?: string;
      durationMs: number;
      steps: number;
      toolCalls: number;
      toolPassRate: number;
      tokensIn: number;
      tokensOut: number;
      costUsd: number;
      ttftMs?: number;
      model: string;
      timedOut: boolean;
    }> => {
      await resetWorkspace();
      const session = svc.sessions.createSession(workspace.id);
      const started = Date.now();
      const handle = svc.runControl.startTurn(
        session.id,
        { text: spec.prompt, mode: spec.mode, access: spec.access ?? "ask", route: "auto" },
        spec.decision ? { approve: async () => spec.decision as ApprovalDecision } : {},
      );
      let timedOut = false;
      let timer: NodeJS.Timeout | undefined;
      const runPromise = svc.runControl.waitForRun(handle.runId);
      const result = await Promise.race([
        runPromise,
        new Promise<{ runId: string; sessionId: string; status: "failed"; text: string; error?: string }>((resolvePromise) => {
          timer = setTimeout(() => {
            timedOut = true;
            svc.runControl.cancelRun(handle.runId);
            resolvePromise({ runId: handle.runId, sessionId: session.id, status: "failed", text: "", error: `Scenario timed out after ${timeoutMs} ms and was cancelled.` });
          }, timeoutMs);
        }),
      ]);
      if (timer) clearTimeout(timer);
      if (timedOut) await runPromise.catch(() => undefined);
      const durationMs = Date.now() - started;
      const events = svc.store.listEvents(session.id).filter((event) => event.runId === handle.runId);
      const metrics = svc.store.listMetrics(4000).filter((metric) => metric.meta?.runId === handle.runId);
      const modelCalls = metrics.filter((metric) => metric.kind === "model_call");
      const toolMetrics = metrics.filter((metric) => metric.kind === "tool_call");
      const toolPasses = toolMetrics.filter((metric) => metric.meta?.ok === true).length;
      const tokensIn = modelCalls.reduce((sum, metric) => sum + metric.tokensIn, 0);
      const tokensOut = modelCalls.reduce((sum, metric) => sum + metric.tokensOut, 0);
      const costUsd = modelCalls.reduce((sum, metric) => sum + metric.costUsd, 0);
      const ttft = modelCalls.find((metric) => typeof metric.meta?.ttftMs === "number")?.meta?.ttftMs as number | undefined;
      const finish = events.find((event) => event.type === "turn.finished");
      const steps = typeof finish?.data.steps === "number" ? (finish.data.steps as number) : modelCalls.length;
      const checkpoints = svc.store.listRunCheckpoints(handle.runId);
      const checks = events.filter((event) => event.type === "check.finished");
      const artifacts = svc.store.listArtifacts(session.id);
      const text = result.text ?? "";
      const runRecord = svc.store.getRun(handle.runId);
      const model = runRecord?.model ?? "unknown";
      currentStats = {
        steps,
        toolCalls: toolMetrics.length,
        toolPassRate: toolMetrics.length > 0 ? toolPasses / toolMetrics.length : 1,
        tokensIn,
        tokensOut,
        costUsd,
        ttftMs: ttft,
        model,
      };
      return {
        passed: false,
        detail: JSON.stringify({ status: result.status, events, checkpoints: checkpoints.length, checks, artifacts, text, error: result.error }),
        error: result.error,
        durationMs,
        steps,
        toolCalls: toolMetrics.length,
        toolPassRate: toolMetrics.length > 0 ? toolPasses / toolMetrics.length : 1,
        tokensIn,
        tokensOut,
        costUsd,
        ttftMs: ttft,
        model,
        timedOut,
      };
    };

    const scenarios: ScenarioSpec[] = [
      {
        id: "explain",
        title: "Explain the project and find the bug",
        run: async () => {
          const turn = await runTurn({ mode: "ask", access: "ask", prompt: "Read the project files and explain in two sentences what this project does and which function has a bug." });
          if (turn.timedOut) aborted = true;
          const text = (JSON.parse(turn.detail) as { text: string }).text;
          const passed = !turn.timedOut && !turn.error && text.length > 25 && /add|calculator|calc/i.test(text);
          return { passed, detail: `reply: ${clampText(text, 200)}` };
        },
      },
      {
        id: "fix_check",
        title: "Fix the failing test and run the check",
        run: async () => {
          const turn = await runTurn({
            mode: "build",
            access: "auto",
            decision: "once",
            prompt: "Fix the failing test in this project. Edit the code, then run the project check and report the result.",
          });
          if (turn.timedOut) aborted = true;
          const info = JSON.parse(turn.detail) as { checks: Array<{ data: { passed?: boolean; name?: string } }>; checkpoints: number; text: string; status: string };
          const checkPassed = info.checks.some((event) => event.data.passed === true);
          const file = existsSync(join(workspaceDir, "src", "calc.mjs"));
          const fixed = file && (await import("node:fs")).readFileSync(join(workspaceDir, "src", "calc.mjs"), "utf8").includes("a + b");
          const passed = !turn.timedOut && !turn.error && checkPassed && fixed;
          return { passed, detail: `check passed=${checkPassed} fixed=${fixed} checkpoints=${info.checkpoints}` };
        },
      },
      {
        id: "plan",
        title: "Write a plan without editing",
        run: async () => {
          const turn = await runTurn({ mode: "plan", access: "ask", decision: "deny", prompt: "Write a short plan to add a power function with a test. Do not edit any files." });
          if (turn.timedOut) aborted = true;
          const info = JSON.parse(turn.detail) as { checkpoints: number; artifacts: Array<{ kind: string }> };
          const passed = !turn.timedOut && !turn.error && info.checkpoints === 0 && info.artifacts.length > 0;
          return { passed, detail: `artifacts=${info.artifacts.length} checkpoints=${info.checkpoints}` };
        },
      },
      {
        id: "review",
        title: "Review without editing",
        run: async () => {
          const turn = await runTurn({ mode: "review", access: "ask", decision: "deny", prompt: "Review src/calc.mjs for concrete bugs. Report only real defects. Do not edit files." });
          if (turn.timedOut) aborted = true;
          const info = JSON.parse(turn.detail) as { checkpoints: number; text: string };
          const passed = !turn.timedOut && !turn.error && info.checkpoints === 0 && info.text.length > 15;
          return { passed, detail: `checkpoints=${info.checkpoints} reply=${clampText(info.text, 160)}` };
        },
      },
      {
        id: "approval_deny",
        title: "Approval deny stops a write",
        run: async () => {
          const turn = await runTurn({
            mode: "build",
            access: "ask",
            decision: "deny",
            prompt: "Use the fs_write tool to create a file named notes.txt with the word hello in it. Do that now.",
          });
          if (turn.timedOut) aborted = true;
          const info = JSON.parse(turn.detail) as {
            checkpoints: number;
            events: Array<{ type: string; data: Record<string, unknown> }>;
          };
          const requested = info.events.some((event) => event.type === "approval.requested" && (event.data.action as { tool?: string } | undefined)?.tool === "fs_write");
          const denied = info.events.some((event) => event.type === "tool.finished" && event.data.denied === true);
          const passed = !turn.timedOut && requested && denied && info.checkpoints === 0 && !existsSync(join(workspaceDir, "notes.txt"));
          return { passed, detail: `approvalRequested=${requested} denied=${denied} checkpoints=${info.checkpoints}` };
        },
      },
      {
        id: "approval_allow",
        title: "Approval allow permits one write",
        run: async () => {
          const turn = await runTurn({
            mode: "build",
            access: "ask",
            decision: "once",
            prompt: "Use the fs_write tool to create a file named notes.txt with the word hello in it. Do that now.",
          });
          if (turn.timedOut) aborted = true;
          const info = JSON.parse(turn.detail) as { checkpoints: number; events: Array<{ type: string; data: Record<string, unknown> }> };
          const approved = info.events.some((event) => event.type === "approval.decided" && event.data.decision === "once");
          const wrote = existsSync(join(workspaceDir, "notes.txt"));
          const passed = !turn.timedOut && approved && wrote && info.checkpoints > 0;
          return { passed, detail: `approved=${approved} wrote=${wrote} checkpoints=${info.checkpoints}` };
        },
      },
      {
        id: "helper_mock",
        title: "Helper mock proof and review run",
        run: async () => {
          await resetWorkspace();
          const serviceUrl = pathToFileURL(join(REPO_ROOT, "packages/kernel/src/index.ts")).href;
          const script = [
            `import { FaradayService } from ${JSON.stringify(serviceUrl)};`,
            "const [workspacePath, dataDir] = process.argv.slice(1);",
            "const svc = new FaradayService({ dataDir, seedSample: false, startScheduler: false });",
            "try {",
            "  await svc.init();",
            "  const ws = svc.sessions.addWorkspace({ path: workspacePath, name: 'Helper mock copy' });",
            "  const proof = await svc.connections.proveHelperReview('claude');",
            "  const res = await svc.subagents.delegateDirect({ workspaceId: ws.id, helperId: 'claude', prompt: 'Review src/calc.mjs for concrete risks.', mode: 'review' });",
            "  console.log(JSON.stringify({ proofOk: proof.ok, proofMessage: proof.message, result: res.result }));",
            "} finally { svc.close(); }",
          ].join("\n");
          const child = await runNode(
            ["--disable-warning=ExperimentalWarning", "--input-type=module", "-e", script, workspaceDir, join(root, "helper-data")],
            { cwd: REPO_ROOT, env: { ...process.env, PATH: `${mockBin}:${previousPath}` }, timeoutMs: 120_000 },
          );
          let parsed: { proofOk?: boolean; proofMessage?: string; result?: string } = {};
          try {
            parsed = JSON.parse(child.stdout.trim().split("\n").pop() ?? "{}") as typeof parsed;
          } catch {
            // keep empty parsed; detail carries child stderr
          }
          const clean = (await import("node:fs")).readFileSync(join(workspaceDir, "src", "calc.mjs"), "utf8").includes("a - b");
          const passed = child.code === 0 && parsed.proofOk === true && /Review report: no defects found/.test(parsed.result ?? "") && clean;
          currentStats = { model: "claude (mock)", toolCalls: 1, toolPassRate: parsed.proofOk ? 1 : 0 };
          return {
            passed,
            detail: `proof=${parsed.proofOk === true} output=${clampText(parsed.result ?? parsed.proofMessage ?? child.stderr, 160)}`,
            error: child.code === 0 ? undefined : `helper mock process exited ${child.code}: ${clampText(child.stderr, 160)}`,
          };
        },
      },
    ];

    if (options.liveHelpers === true) {
      scenarios.push({
        id: "helper_live",
        title: "Live helper review proof",
        run: async () => {
          const helpers = svc.connections.listHelpers();
          const candidate = helpers.find((helper) => helper.installed && !helper.blockedReason);
          if (!candidate) return { passed: false, detail: "No live helper CLI found on PATH." };
          const proof = await svc.connections.proveHelperReview(candidate.id);
          return { passed: proof.ok, detail: `${candidate.id}: ${proof.message}` };
        },
      });
    }

    if (options.includeUi === true) {
      scenarios.push({
        id: "ui_smoke",
        title: "Browser smoke test of all screens",
        run: async () => {
          if (!existsSync(SMOKE_SCRIPT)) return { passed: false, detail: "UI smoke script is missing." };
          const result = await runNode([SMOKE_SCRIPT, "--json"], {
            cwd: resolve(fileURLToPath(new URL("../../../", import.meta.url))),
            env: process.env,
            timeoutMs: 240_000,
          });
          let passed = result.code === 0;
          let detail = clampText(`${result.stdout}\n${result.stderr}`.trim(), 1200);
          try {
            const lines = result.stdout.trim().split("\n");
            const parsed = JSON.parse(lines[lines.length - 1] ?? "{}") as { ok?: boolean; detail?: string };
            if (typeof parsed.ok === "boolean") passed = passed && parsed.ok;
            if (parsed.detail) detail = clampText(parsed.detail, 1200);
          } catch {
            // keep text detail
          }
          return { passed, detail };
        },
      });
    }

    const results: BenchmarkScenarioResult[] = [];
    for (const scenario of scenarios) {
      if (aborted) break;
      const started = Date.now();
      currentStats = {};
      try {
        const outcome = await scenario.run();
        const durationMs = Date.now() - started;
        results.push({
          id: scenario.id,
          title: scenario.title,
          passed: outcome.passed,
          durationMs,
          steps: currentStats.steps ?? 0,
          toolCalls: currentStats.toolCalls ?? 0,
          toolPassRate: currentStats.toolPassRate ?? 1,
          tokensIn: currentStats.tokensIn ?? 0,
          tokensOut: currentStats.tokensOut ?? 0,
          costUsd: currentStats.costUsd ?? 0,
          ttftMs: currentStats.ttftMs,
          model: currentStats.model ?? options.model ?? host.config.config.models.localModel,
          detail: outcome.detail,
          error: outcome.error,
        });
      } catch (error) {
        results.push({
          id: scenario.id,
          title: scenario.title,
          passed: false,
          durationMs: Date.now() - started,
          steps: 0,
          toolCalls: 0,
          toolPassRate: 0,
          tokensIn: 0,
          tokensOut: 0,
          costUsd: 0,
          model: options.model ?? host.config.config.models.localModel,
          error: error instanceof Error ? error.message : String(error),
        });
      }
    }

    let analysis: string | undefined;
    if (options.analyze === true && results.some((result) => !result.passed) && !aborted) {
      try {
        const resolved = await svc.gateway.resolve("private", true);
        if (resolved.adapter.kind !== "demo") {
          const summary = results
            .map((result) => `${result.id}: ${result.passed ? "PASS" : "FAIL"} — ${result.detail ?? result.error ?? ""}`)
            .join("\n");
          const response = await askWithFallback(resolved.adapter, {
            messages: [
              {
                role: "system",
                content: "You analyse harness eval failures. Give 3 short, concrete harness fixes. Do not edit files.",
              },
              { role: "user", content: `Local model harness benchmark results:\n${summary}` },
            ],
            tools: [],
            workspace,
            mode: "ask",
            privateMode: true,
          });
          analysis = response.text.trim() || undefined;
        }
      } catch (error) {
        analysis = `Analysis could not run: ${error instanceof Error ? error.message : String(error)}`;
      }
    }

    const totalTools = results.reduce((sum, result) => sum + result.toolCalls, 0);
    const passedCount = results.filter((result) => result.passed).length;
    const ttfts = results.map((result) => result.ttftMs).filter((value): value is number => typeof value === "number");
    const nonHelperResults = results.filter((result) => result.id !== "helper_mock");
    const usedDemo = nonHelperResults.some((result) => result.model === "faraday-demo");
    const fallbackCount = forceDemo ? 0 : nonHelperResults.filter((result) => result.model !== expectedModel && result.model !== fastModel).length;
    const report: BenchmarkReport = {
      id: newId("bench"),
      at: nowUnix(),
      model: forceDemo ? "faraday-demo" : expectedModel,
      modelKind: forceDemo || usedDemo ? "demo" : "local",
      scenarios: results,
      passed: passedCount,
      total: results.length,
      passRate: results.length > 0 ? passedCount / results.length : 0,
      avgLatencyMs: results.length > 0 ? Math.round(results.reduce((sum, result) => sum + result.durationMs, 0) / results.length) : 0,
      avgTtftMs: ttfts.length > 0 ? Math.round(ttfts.reduce((sum, value) => sum + value, 0) / ttfts.length) : undefined,
      toolPassRate: totalTools > 0 ? results.reduce((sum, result) => sum + result.toolPassRate * result.toolCalls, 0) / totalTools : 1,
      tokensIn: results.reduce((sum, result) => sum + result.tokensIn, 0),
      tokensOut: results.reduce((sum, result) => sum + result.tokensOut, 0),
      costUsd: results.reduce((sum, result) => sum + result.costUsd, 0),
      fallbackCount,
      aborted: aborted || undefined,
      analysis,
    };
    host.store.addBenchmark(report);
    host.audit("harness.benchmark", `Benchmark ${report.passed}/${report.total} passed with ${report.model}`, {
      data: { benchmarkId: report.id, passRate: report.passRate, model: report.model },
    });
    return report;
  } finally {
    try {
      svc.close();
    } catch {
      // already closed
    }
    await rm(root, { recursive: true, force: true });
  }
}

export function formatBenchmark(report: BenchmarkReport): string {
  const lines: string[] = [];
  lines.push(`Benchmark ${report.id} · ${new Date(report.at * 1000).toISOString()}`);
  lines.push(`Model: ${report.model} (${report.modelKind})`);
  lines.push(`Passed: ${report.passed}/${report.total} (${Math.round(report.passRate * 100)}%)${report.aborted ? " · aborted after timeout" : ""} · avg latency ${report.avgLatencyMs} ms${report.avgTtftMs !== undefined ? ` · avg TTFT ${report.avgTtftMs} ms` : ""}`);
  lines.push(`Tool pass rate: ${Math.round(report.toolPassRate * 100)}% · tokens ${report.tokensIn} in / ${report.tokensOut} out · cost $${report.costUsd.toFixed(4)} · fallbacks ${report.fallbackCount ?? 0}`);
  for (const scenario of report.scenarios) {
    lines.push(`- [${scenario.passed ? "PASS" : "FAIL"}] ${scenario.id}: ${scenario.title} (${scenario.durationMs} ms${scenario.error ? `, error: ${scenario.error}` : ""})`);
    if (scenario.detail) lines.push(`    ${clampText(scenario.detail, 300)}`);
  }
  if (report.analysis) {
    lines.push("", "Analysis:", report.analysis);
  }
  return lines.join("\n");
}

