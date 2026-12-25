#!/usr/bin/env node
// Faraday CLI: six command groups and aliases for several old commands.

import { createInterface } from "node:readline/promises";
import { spawn } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { stdin as input, stdout as output } from "node:process";
import { join } from "node:path";
import { FULL_ACCESS_PHRASE, RUN_MODES, ROUTES, ACCESS_MODES, resolveRunDefaults } from "@faraday/protocol";
import type { AccessMode, ApprovalDecision, Fact, HarnessSettings, RouteName, RunMode } from "@faraday/protocol";
import { FaradayService, checkOutbound, defaultDataDir, defaultWorkDir, fenceCanaryResults, formatBenchmark, policyOf , NO_MODEL_MESSAGE } from "@faraday/kernel";
import { probeSandbox } from "@faraday/sys";
import { createFaradayServer } from "../../daemon/src/server.ts";
import { runConsole } from "./tui/console.ts";
import type { ConsoleFlags } from "./tui/console.ts";
import { runLineRepl } from "./tui/line.ts";

const args = process.argv.slice(2);

function dataDir(): string {
  return defaultDataDir();
}

function service(): FaradayService {
  return new FaradayService({ dataDir: dataDir(), seedSample: true, workDir: defaultWorkDir(), startScheduler: true });
}

interface Flags {
  positional: string[];
  values: Record<string, string>;
  booleans: Set<string>;
}

function parseFlags(argv: string[]): Flags {
  const positional: string[] = [];
  const values: Record<string, string> = {};
  const booleans = new Set<string>();
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg.startsWith("--")) {
      const key = arg.slice(2);
      const next = argv[i + 1];
      if (next !== undefined && !next.startsWith("--") && !["yes", "deny", "json", "force", "all", "demo"].includes(key)) {
        values[key] = next;
        i++;
      } else {
        booleans.add(key);
      }
    } else {
      positional.push(arg);
    }
  }
  return { positional, values, booleans };
}

function printHelp(): void {
  console.log(`Faraday 2 — the local-first command center for AI agents

Usage:
  faraday [--workspace dir] [--mode m] [--route r] [--access a] [--resume id] [--no-tui]
                                  open the CLI console (starts/reuses the daemon, no browser)
  faraday app [--port N] [--no-open]  start the daemon and open the web app (aliases: start, serve, dashboard, workbench)
  faraday open [--no-open]       let a browser into the web app (once per browser)
  faraday menu add|remove        "Open Faraday" in the Linux apps menu
  faraday autostart add|remove   start Faraday when you log in (Linux)
  faraday status                  show the running daemon URL and pid
  faraday stop                    stop the local daemon
  faraday brief                   print the owner's Today digest
  faraday work run "<text>"      one agent turn (--workspace, --mode, --access, --route, --yes, --deny, --demo)
  faraday work build [--session id]  build the latest plan artifact in a session
  faraday work chat              interactive terminal chat
  faraday work sessions          recent sessions
  faraday work events <id>       show a session event record
  faraday work revert <runId>    undo a run's file changes (--force)
  faraday missions ...           list | create <objective> | start <id> | pause <id> | resume <id> | stop <id> | steer <id> <note> | show <id> | delete <id>
  faraday loops ...              list | create <objective> | start <id> | pause <id> | resume <id> | stop <id> | steer <id> <note> | show <id> | delete <id>
  faraday settings [set <key> <value>]  show or change harness settings
  faraday apps ...               list | manifests | grant <app> [--actions a,b] [--minutes N] | revoke <grant> | handoff <app> [--url URL] [--command CMD] | input <handoff> <text> | close <handoff> | prove <app>
  faraday fleet agents           team roles
  faraday fleet helpers          detected external helpers and proof status
  faraday fleet models           routes, local model settings and installed Ollama models
  faraday fleet set-local <model> [--think off|all|review,plan,...] [--context N] [--timeout ms] [--url URL]
  faraday fleet fast-engine [on --model NAME [--url URL] [--context N] | off]  run the main model in llama-swap when it is free
  faraday fleet test-local [model]  run a real tool-call proof against the local model
  faraday fleet benchmark        run the harness eval suite [--model m] [--ui] [--analyze] [--live-helpers]
  faraday fleet probe            refresh capability passports
  faraday fleet prove <helper>   run the review-state proof for a helper
  faraday fleet delegate <helper> "<prompt>" --workspace <dir> [--mode review|build|plan|research]
  faraday fleet lanes [--diff <id>] [--merge <id>] [--reject <id>] [--revert <id> [--force]]
  faraday fleet run "<prompt>" --workspace <dir> [--helpers a,b] [--mode build] [--title t]
  faraday fleet scoreboard       helper health, quota and measured results
  faraday library memory ...     list | search <q> | add <text> [--scope s] | delete <id> | export
  faraday library knowledge ...  list | add <title> <body> | delete <id>
  faraday library skills ...     list | create <name> <body> | edit <id> ... | import <file|-> | export <id> [--out file] | test <id> | activate <id> | retire <id>
  faraday library learn          learning proposals
  faraday automate jobs ...      list | create <title> <prompt> | pause <id> | resume <id> | run <id> | delete <id>
  faraday automate outbox ...    list | draft <to> <subject> <body> | delete <id> | send <id> --confirm SEND
  faraday automate goals         show the owner's goals file
  faraday automate monitor       run the harness monitor [--run] and install it [--install] [--every N] [--ui] [--analyze]
  faraday automate stop|resume   turn the STOP switch on or off
  faraday automate status        show daemon state and the STOP switch
  faraday automate daemon ...    status | stop | resume
  faraday connect packs ...      list | enable <id> | disable <id>
  faraday connect connectors ... list | add <name> --kind <kind> [--note t] | enable <id> | disable <id>
  faraday connect devices ...    list | pair <name> [--kind phone] | revoke <id>
  faraday control doctor         health checks
  faraday control grants ...     list | revoke <id>
  faraday control init           choose a depth
  faraday control sandbox prove  run the real sandbox proof
  faraday control fence ...      check <text> | prove
  faraday control policy         the rulebook summary
  faraday control audit          recent audit entries
  faraday control ops ...        check | backup | watchman
  faraday control config         show the four config files

Old commands mapped: doctor, init, run, review, rollback, models, probe, offload, memory, skills,
learn, connectors, packs, devices, daemon, goals, outbox, box, stop, resume.
`);
}

function stringFlag(flags: Flags, name: string, fallback?: string): string | undefined {
  return flags.values[name] ?? fallback;
}

function positionalText(flags: Flags, start = 0): string {
  return flags.positional.slice(start).join(" ");
}

/** "review, plan" or "off", for one model. Names are kept without ":latest". */
function thinkingText(thinking: Record<string, RunMode[]>, model: string): string {
  return thinking[model.replace(/:latest$/, "")]?.join(", ") || "off";
}

async function workRun(flags: Flags): Promise<void> {
  const text = positionalText(flags);
  if (!text) {
    console.error('Type a request, for example: faraday work run "Fix the failing test" --workspace fixtures/calc-demo');
    process.exitCode = 2;
    return;
  }
  const svc = service();
  try {
    let workspaceId = stringFlag(flags, "workspace");
    let workspace = workspaceId ? svc.sessions.addWorkspace({ path: workspaceId }) : svc.store.listWorkspaces()[0];
    if (!workspace) {
      const added = svc.sessions.addWorkspace({ path: process.cwd() });
      workspace = added;
    }
    const sessionId = stringFlag(flags, "session");
    const session = sessionId ? svc.sessions.getSession(sessionId) : svc.sessions.createSession(workspace.id);
    if (!session) {
      console.error("Session not found.");
      process.exitCode = 2;
      return;
    }
    const modeInput = stringFlag(flags, "mode");
    if (modeInput !== undefined && !RUN_MODES.includes(modeInput as RunMode)) {
      console.error(`Mode must be one of: ${RUN_MODES.join(", ")}.`);
      process.exitCode = 2;
      return;
    }
    const routeInput = stringFlag(flags, "route");
    if (routeInput !== undefined && !ROUTES.includes(routeInput as RouteName)) {
      console.error(`Route must be one of: ${ROUTES.join(", ")}.`);
      process.exitCode = 2;
      return;
    }
    const accessInput = stringFlag(flags, "access");
    if (accessInput !== undefined && !ACCESS_MODES.includes(accessInput as AccessMode)) {
      console.error(`Access must be one of: ${ACCESS_MODES.join(", ")}.`);
      process.exitCode = 2;
      return;
    }
    const { mode, route, access } = resolveRunDefaults(svc.config.config.harness, {
      mode: modeInput as RunMode | undefined,
      route: routeInput as RouteName | undefined,
      access: accessInput as AccessMode | undefined,
    });
    if (access === "full" && stringFlag(flags, "confirm") !== FULL_ACCESS_PHRASE) {
      console.error(`Full access needs --confirm "${FULL_ACCESS_PHRASE}".`);
      process.exitCode = 2;
      return;
    }

    const rl = input.isTTY && !flags.booleans.has("yes") && !flags.booleans.has("deny")
      ? createInterface({ input, output })
      : null;
    const approve = async (action: { summary: string; preview: { kind: string; body: string }; risk: string; ownerAct: boolean }, verdict: { reason: string; alternative?: string }): Promise<ApprovalDecision> => {
      console.log(`\n[approval] ${action.summary}`);
      console.log(`  why: ${verdict.reason}`);
      console.log(`  ${action.preview.kind}: ${action.preview.body.split("\n").slice(0, 8).join("\n  ")}`);
      if (action.ownerAct) console.log("  This is an owner act. It is never covered by a grant.");
      if (flags.booleans.has("yes")) return "once";
      if (flags.booleans.has("deny") || !rl) return "deny";
      const answer = (await rl.question("Approve? [y]once / [s]ession / [p]roject / [N]no: ")).trim().toLowerCase();
      if (answer === "y" || answer === "yes") return "once";
      if (answer === "s") return "session";
      if (answer === "p") return "project";
      return "deny";
    };

    let sawDelta = false;
    let streamedAny = false;
    const unsubscribe = svc.subscribe((event) => {
      if (event.sessionId !== session.id) return;
      if (event.type === "note" && event.data.kind === "route") {
        console.log(`[model] ${String(event.data.model)} (${String(event.data.modelKind)}): ${String(event.data.reason)}`);
      }
      if (event.type === "note" && event.data.kind === "context") {
        const skills = Array.isArray(event.data.skills) ? (event.data.skills as string[]) : [];
        const docs = Array.isArray(event.data.knowledge) ? (event.data.knowledge as string[]) : [];
        const parts = [skills.length ? `skills ${skills.join(", ")}` : "", docs.length ? `docs ${docs.join(", ")}` : ""].filter(Boolean);
        if (parts.length > 0) console.log(`[context] ${parts.join(" · ")}`);
      }
      if (event.type === "assistant.delta") {
        process.stdout.write(String(event.data.text ?? ""));
        sawDelta = true;
        streamedAny = true;
      }
      if (event.type === "assistant.message") {
        if (!sawDelta) console.log(`\n${String(event.data.text ?? "")}`);
        else process.stdout.write("\n");
        sawDelta = false;
      }
      if (event.type === "question.asked") {
        const question = event.data.question as { id?: string; question?: string; options?: string[] } | undefined;
        if (!question?.id) return;
        if (sawDelta) {
          process.stdout.write("\n");
          sawDelta = false;
        }
        console.log(`\n[question] ${question.question ?? ""}${question.options?.length ? `\n  options: ${question.options.join(" | ")}` : ""}`);
        if (rl && input.isTTY) {
          void rl.question("Answer: ").then((answer) => {
            svc.runControl.answerQuestion(question.id as string, answer.trim() || "Use your best judgement.");
          });
        } else {
          console.log("[question] No interactive terminal; answering: Proceed with your best judgement.");
          svc.runControl.answerQuestion(question.id, "Proceed with your best judgement.");
        }
      }
      if (event.type === "plan.updated") {
        const steps = Array.isArray(event.data.steps) ? (event.data.steps as Array<{ title?: string; status?: string }>) : [];
        console.log(`\n[plan] ${String(event.data.goal ?? "")}`);
        for (const step of steps) console.log(`  [${step.status ?? "pending"}] ${step.title ?? ""}`);
      }
      if (event.type === "tool.started") {
        if (sawDelta) {
          process.stdout.write("\n");
          sawDelta = false;
        }
        console.log(`[tool] ${String(event.data.name)} ${JSON.stringify(event.data.arguments)}`);
      }
      if (event.type === "tool.finished") {
        if (event.data.denied) console.log(`[denied] ${String(event.data.reason ?? "not allowed")}`);
        else console.log(`[result] ${event.data.ok ? "ok" : "failed"} (${String(event.data.durationMs ?? 0)} ms)`);
      }
      if (event.type === "check.finished") {
        console.log(`[check] ${String(event.data.name)}: ${event.data.passed ? "passed" : "failed"}`);
      }
      if (event.type === "note" && event.data.kind === "fence") {
        console.log(`[fence] ${String(event.data.text)}`);
      }
    });
    const handle = svc.runControl.startTurn(session.id, { text, mode, access, confirmFull: stringFlag(flags, "confirm"), route, allowDemo: flags.booleans.has("demo") }, { approve });
    const result = await svc.runControl.waitForRun(handle.runId);
    unsubscribe();
    if (rl) rl.close();
    if (result.status === "done") {
      if (!streamedAny) console.log(`\n${result.text}`);
      console.log(`\nsession: ${session.id}  run: ${handle.runId}`);
      process.exitCode = 0;
    } else {
      if (result.text && !streamedAny) console.log(`\n${result.text}`);
      console.error(`\nRun failed: ${result.error ?? "unknown error"}`);
      if (result.error === NO_MODEL_MESSAGE) console.error("Or choose one with: faraday fleet set-local NAME. To try the sample project with the built-in Demo model, add --demo.");
      console.error(`session: ${session.id}  run: ${handle.runId}`);
      process.exitCode = 2;
    }
  } finally {
    svc.close();
  }
}

async function workChat(): Promise<void> {
  const svc = service();
  const rl = createInterface({ input, output });
  const workspace = svc.store.listWorkspaces()[0] ?? svc.sessions.addWorkspace({ path: process.cwd() });
  const session = svc.sessions.createSession(workspace.id);
  const { mode, route, access } = resolveRunDefaults(svc.config.config.harness);
  if (access === "full") {
    console.error("Full access needs the typed confirmation phrase. Use the full-screen console or faraday work run --confirm.");
    rl.close();
    svc.close();
    process.exitCode = 2;
    return;
  }
  console.log(`Faraday chat in ${workspace.name}. Type "exit" to leave.`);
  try {
    while (true) {
      const text = (await rl.question("\n> ")).trim();
      if (!text || text === "exit" || text === "quit") break;
      const handle = svc.runControl.startTurn(session.id, { text, mode, route, access });
      const result = await svc.runControl.waitForRun(handle.runId);
      console.log(`\n${result.status === "done" ? result.text : [result.text, `Run failed: ${result.error}`].filter(Boolean).join("\n\n")}`);
    }
  } finally {
    rl.close();
    svc.close();
  }
}

function printSessions(): void {
  const svc = service();
  try {
    for (const session of svc.store.listSessions(30)) {
      const ws = svc.store.getWorkspace(session.workspaceId);
      console.log(`${session.id}  ${session.title}  [${ws?.name ?? "?"}]  updated ${new Date(session.updatedAt * 1000).toISOString()}`);
    }
  } finally {
    svc.close();
  }
}

function printEvents(id: string): void {
  const svc = service();
  try {
    for (const event of svc.store.listEvents(id)) {
      console.log(`${event.seq} ${event.type} ${JSON.stringify(event.data).slice(0, 240)}`);
    }
  } finally {
    svc.close();
  }
}

function runWork(sub: string | undefined, flags: Flags): Promise<void> | void {
  if (sub === "run" || sub === "continue") {
    if (sub === "continue") flags.positional = flags.positional.slice(0);
    return workRun({ ...flags, positional: flags.positional.slice(1) });
  }
  if (sub === "chat" || sub === "repl") return workChat();
  if (sub === "sessions" || sub === "list") return printSessions();
  if (sub === "events") return printEvents(flags.positional[0] ?? "");
  if (sub === "revert" || sub === "rollback") {
    const svc = service();
    try {
      const result = svc.runControl.revertRun(flags.positional[0] ?? "", { force: flags.booleans.has("force") });
      console.log(`Reverted ${result.restored} file change(s).`);
      if (result.skipped.length) console.log(`Skipped: ${result.skipped.join("; ")}`);
    } catch (error) {
      console.error(error instanceof Error ? error.message : String(error));
      process.exitCode = 2;
    } finally {
      svc.close();
    }
    return;
  }
  if (sub === "review") {
    return workRun({ ...flags, positional: flags.positional.slice(1), values: { ...flags.values, mode: "review" }, booleans: new Set([...flags.booleans, "yes"]) });
  }
  if (sub === "build") {
    const svc = service();
    try {
      const sessionId = stringFlag(flags, "session");
      const sessions = sessionId ? [svc.sessions.getSession(sessionId)].filter((s): s is NonNullable<typeof s> => Boolean(s)) : svc.store.listSessions(50);
      let plan: { body: string; title: string; sessionId: string } | undefined;
      for (const session of sessions) {
        const artifact = svc.store.listArtifacts(session.id).filter((a) => a.kind === "plan").slice(-1)[0];
        if (artifact) {
          plan = { body: artifact.body, title: artifact.title, sessionId: session.id };
          break;
        }
      }
      if (!plan) {
        console.error("No plan artifact found. Run a Plan turn first.");
        process.exitCode = 2;
        return;
      }
      const nextFlags: Flags = {
        ...flags,
        positional: [`Build this plan:\n\n${plan.body}`],
        values: { ...flags.values, mode: "build", session: plan.sessionId },
      };
      return workRun(nextFlags);
    } finally {
      svc.close();
    }
  }
  console.error("Unknown work command. Try: faraday work run|build|chat|sessions|events|revert|review");
  process.exitCode = 2;
}

async function runFleet(sub: string | undefined, flags: Flags): Promise<void> {
  const svc = service();
  try {
    if (sub === "agents") {
      for (const agent of svc.config.agents) {
        console.log(`${agent.id} — ${agent.name} — route ${agent.modelRoute} — jobs: ${agent.jobs.join(", ")}`);
        console.log(`  ${agent.mandate}`);
      }
      return;
    }
    if (sub === "helpers" || sub === "offload") {
      for (const helper of svc.connections.listHelpers()) {
        const usable = helper.canDelegate ? "delegate: ready" : helper.blockedReason ? "delegate: blocked" : "delegate: needs proof";
        console.log(`${helper.name} (${helper.id}): ${helper.status}${helper.version ? ` · ${helper.version}` : ""} · review: ${helper.reviewProof.status} · ${usable}`);
        if (helper.blockedReason) console.log(`  blocked: ${helper.blockedReason}`);
        else if (helper.reviewProof.reason) console.log(`  ${helper.reviewProof.reason}`);
      }
      return;
    }
    if (sub === "models" || sub === "probe") {
      const routes = await svc.gateway.routes();
      for (const route of routes) console.log(`${route.route}: ${route.chosen} (${route.kind}) — ${route.reason}`);
      const local = await svc.connections.listLocalModels();
      console.log(`\nLocal endpoint: ${local.ollamaUrl}`);
      console.log(`Configured model: ${local.configured} · thinks first: ${thinkingText(local.options.thinking, local.configured)} · context=${local.options.contextWindow} · timeout=${local.options.timeoutMs} ms`);
      if (local.error) console.log(`Ollama error: ${local.error}`);
      else if (local.models.length === 0) console.log("No Ollama models installed.");
      else {
        console.log("Installed Ollama models:");
        for (const model of local.models) {
          const size = model.size > 0 ? `${(model.size / 1024 ** 3).toFixed(1)} GB` : "size unknown";
          console.log(`  ${model.name === local.configured ? "*" : " "} ${model.name} · ${size} · tools=${model.tools ? "yes" : "no"}${model.parameterSize ? ` · ${model.parameterSize}` : ""}`);
        }
      }
      const localPassport = svc.passports.get("model", `ollama:${local.configured}`);
      console.log(`Tool-call passport: ${localPassport?.status ?? "not tested"}${localPassport?.reason ? ` — ${localPassport.reason}` : ""}`);
      if (sub === "probe") {
        const passports = await svc.connections.refreshPassports(true);
        console.log("");
        for (const p of passports) console.log(`${p.subjectType}:${p.subjectId} (${p.version}) = ${p.status}${p.reason ? ` — ${p.reason}` : ""}`);
      }
      return;
    }
    if (sub === "set-local") {
      const model = flags.positional[1] ?? stringFlag(flags, "model");
      if (!model) {
        console.error("Usage: faraday fleet set-local <model> [--think off|all|review,plan,...] [--context N] [--timeout ms] [--url URL]");
        process.exitCode = 2;
        return;
      }
      const patch: { localModel: string; localThinking?: Record<string, RunMode[]>; localContextWindow?: number; localTimeoutMs?: number; ollamaUrl?: string } = { localModel: model };
      const thinkRaw = stringFlag(flags, "think");
      if (flags.booleans.has("no-think")) patch.localThinking = { [model]: [] };
      else if (flags.booleans.has("think")) patch.localThinking = { [model]: [...RUN_MODES] };
      else if (thinkRaw !== undefined) {
        const lowered = thinkRaw.toLowerCase();
        const kinds = lowered.split(",").map((kind) => kind.trim());
        if (["1", "true", "yes", "on", "all"].includes(lowered)) patch.localThinking = { [model]: [...RUN_MODES] };
        else if (["0", "false", "no", "off"].includes(lowered)) patch.localThinking = { [model]: [] };
        else if (kinds.every((kind) => RUN_MODES.includes(kind as RunMode))) patch.localThinking = { [model]: kinds as RunMode[] };
        else {
          console.error(`--think needs off, all, or kinds of task from: ${RUN_MODES.join(", ")}.`);
          process.exitCode = 2;
          return;
        }
      }
      const context = stringFlag(flags, "context");
      if (context !== undefined) patch.localContextWindow = Number(context);
      const timeout = stringFlag(flags, "timeout");
      if (timeout !== undefined) patch.localTimeoutMs = Number(timeout);
      const url = stringFlag(flags, "url");
      if (url !== undefined) patch.ollamaUrl = url;
      const next = await svc.connections.setLocalModel(patch);
      console.log(`Local model set to ${next.localModel} (thinks first: ${thinkingText(next.localThinking, next.localModel)}, context=${next.localContextWindow}, timeout=${next.localTimeoutMs} ms, url=${next.ollamaUrl}).`);
      return;
    }
    if (sub === "fast-engine") {
      const wanted = flags.positional[1];
      if (wanted === "on" || wanted === "off") {
        const name = stringFlag(flags, "model");
        const url = stringFlag(flags, "url");
        const context = stringFlag(flags, "context");
        await svc.connections.setLocalModel({
          fastEngine: {
            enabled: wanted === "on",
            ...(wanted === "on" ? { replaces: svc.config.config.models.localModel } : {}),
            ...(name !== undefined ? { model: name } : {}),
            ...(url !== undefined ? { url } : {}),
            ...(context !== undefined ? { contextWindow: Number(context) } : {}),
          },
        });
      } else if (wanted !== undefined) {
        console.error("Usage: faraday fleet fast-engine [on --model NAME [--url URL] [--context N] | off]");
        process.exitCode = 2;
        return;
      }
      const { fastEngine } = svc.config.config.models;
      const { fastModels } = await svc.connections.listLocalModels();
      console.log(`Faster engine: ${fastEngine.enabled ? `${fastEngine.model} at ${fastEngine.url}, for ${fastEngine.replaces}` : "off"}`);
      console.log(fastModels ? `llama-swap offers: ${fastModels.join(", ") || "nothing"}` : `llama-swap does not answer at ${fastEngine.url}`);
      return;
    }
    if (sub === "test-local") {
      const model = flags.positional[1] ?? stringFlag(flags, "model") ?? svc.config.config.models.localModel;
      console.log(`Testing ${model} with a real tool call...`);
      const result = await svc.connections.testLocalModel(model);
      console.log(`${result.ok ? "PASS" : "FAIL"} ${result.model} (${result.latencyMs} ms): ${result.detail}`);
      if (result.tokensIn !== undefined || result.tokensOut !== undefined) console.log(`tokens: ${result.tokensIn ?? 0} in / ${result.tokensOut ?? 0} out`);
      if (!result.ok) process.exitCode = 2;
      return;
    }
    if (sub === "benchmark") {
      const timeout = stringFlag(flags, "timeout");
      const report = await svc.ops.runBenchmark({
        model: stringFlag(flags, "model"),
        includeUi: flags.booleans.has("ui"),
        analyze: flags.booleans.has("analyze"),
        liveHelpers: flags.booleans.has("live-helpers"),
        timeoutMs: timeout !== undefined && Number.isFinite(Number(timeout)) ? Number(timeout) : undefined,
      });
      console.log(formatBenchmark(report));
      if (report.passed < report.total || (report.fallbackCount ?? 0) > 0) process.exitCode = 1;
      return;
    }
    if (sub === "prove" || sub === "prove-review") {
      const result = await svc.connections.proveHelperReview(flags.positional[1] ?? "");
      console.log(`${result.ok ? "PROVEN" : "NOT PROVEN"}: ${result.message}`);
      if (!result.ok) process.exitCode = 2;
      return;
    }
    if (sub === "delegate") {
      const helperId = flags.positional[1] ?? "";
      const prompt = flags.positional.slice(2).join(" ");
      const workspaceArg = stringFlag(flags, "workspace");
      if (!helperId || !prompt || !workspaceArg) {
        console.error('Usage: faraday fleet delegate <helper> "<prompt>" --workspace <dir> [--mode review|build|plan|research]');
        process.exitCode = 2;
        return;
      }
      const workspace = svc.sessions.addWorkspace({ path: workspaceArg });
      const result = await svc.subagents.delegateDirect({ workspaceId: workspace.id, helperId, prompt, mode: stringFlag(flags, "mode") });
      console.log(result.result);
      console.log(`Run: ${result.runId} · session: ${result.sessionId}`);
      return;
    }
    if (sub === "lanes") {
      const diffId = stringFlag(flags, "diff");
      const mergeId = stringFlag(flags, "merge");
      const rejectId = stringFlag(flags, "reject");
      const revertId = stringFlag(flags, "revert");
      if (diffId) {
        const lane = svc.registry.getLane(diffId);
        if (!lane) throw new Error("Lane not found.");
        console.log(`Lane ${lane.id} · ${lane.helperName} · ${lane.status}`);
        console.log(lane.diff || "(no diff)");
        return;
      }
      if (mergeId) {
        const lane = svc.registry.mergeLane(mergeId);
        console.log(`Merged lane ${lane.id} (${lane.helperName}): ${lane.changedFiles.length} file(s).`);
        return;
      }
      if (rejectId) {
        const lane = svc.registry.rejectLane(rejectId);
        console.log(`Rejected lane ${lane.id}.`);
        return;
      }
      if (revertId) {
        const result = svc.registry.revertLane(revertId, { force: flags.booleans.has("force") });
        console.log(`Reverted ${result.restored} file change(s) from lane ${revertId}.`);
        if (result.skipped.length) console.log(`Skipped: ${result.skipped.join("; ")}`);
        return;
      }
      const lanes = svc.registry.listLanes();
      if (lanes.length === 0) console.log("No lanes yet. Run: faraday fleet run \"<prompt>\" --workspace <dir>");
      for (const lane of lanes) {
        console.log(`${lane.id}  ${lane.status}  ${lane.helperName}  ${lane.changedFiles.length} file(s)  ${lane.durationMs} ms  ${lane.title}`);
        if (lane.error) console.log(`  error: ${lane.error}`);
        if (lane.mergedAt) console.log(`  merged at ${new Date(lane.mergedAt * 1000).toISOString()}`);
      }
      return;
    }
    if (sub === "run") {
      const prompt = flags.positional.slice(1).join(" ");
      const workspaceArg = stringFlag(flags, "workspace");
      if (!prompt || !workspaceArg) {
        console.error('Usage: faraday fleet run "<prompt>" --workspace <dir> [--helpers a,b] [--mode build] [--title t]');
        process.exitCode = 2;
        return;
      }
      const workspace = svc.sessions.addWorkspace({ path: workspaceArg });
      const helpersArg = stringFlag(flags, "helpers");
      const mode = stringFlag(flags, "mode") ?? "build";
      const wanted = !helpersArg || helpersArg === "auto"
        ? svc.registry.routeHelpers(mode)
        : helpersArg.split(",").map((h) => h.trim()).filter(Boolean);
      if (wanted.length === 0) {
        console.error("No proved helpers fit this job. Run faraday fleet prove <helper> first or pass --helpers a,b.");
        process.exitCode = 2;
        return;
      }
      const started = Date.now();
      const lanes = await svc.registry.runLanes(wanted.map((helperId) => ({
        helperId,
        prompt,
        workspaceId: workspace.id,
        mode,
        title: stringFlag(flags, "title"),
      })));
      console.log(`Started ${lanes.length} lane(s) in ${Date.now() - started} ms (concurrency cap ${svc.config.config.harness.helperConcurrency}).`);
      for (const lane of lanes) console.log(`${lane.id}  ${lane.status}  ${lane.helperName}  ${lane.title}`);
      return;
    }
    if (sub === "scoreboard") {
      const scores = svc.registry.helperScoreboard();
      if (scores.length === 0) console.log("No helper runs recorded yet.");
      for (const score of scores) {
        console.log(`${score.name}: runs ${score.runs}, ok ${score.successes}, fail ${score.failures}, avg ${score.avgDurationMs} ms, tokens ${score.tokens}, cost $${score.costUsd.toFixed(2)}, quota ${score.quotaState}, fit ${score.jobFit.join("/") || "any"}${score.circuitOpen ? ", circuit open" : ""}`);
      }
      return;
    }
    console.error("Unknown fleet command. Try: agents | helpers | models | set-local <model> | test-local [model] | benchmark | probe | prove <helper> | delegate <helper> <prompt> --workspace <dir> | lanes | run | scoreboard");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

function runLibrary(sub: string | undefined, flags: Flags): void {
  const svc = service();
  try {
    if (sub === "memory") {
      const action = flags.positional[1];
      if (action === "list" || !action) {
        for (const fact of svc.store.listFacts(100)) console.log(`[${fact.scope}] ${fact.text} — ${fact.id} (source ${fact.source})`);
        return;
      }
      if (action === "search") {
        console.log(svc.memory.searchText(positionalText({ ...flags, positional: flags.positional.slice(2) })));
        return;
      }
      if (action === "add") {
        const text = flags.positional.slice(2).join(" ");
        const scope = stringFlag(flags, "scope") ?? "personal";
        const scopes: Array<Fact["scope"]> = ["personal", "project", "session", "procedural", "commitment"];
        if (!scopes.includes(scope as Fact["scope"])) {
          console.error(`Scope must be one of: ${scopes.join(", ")}.`);
          process.exitCode = 2;
          return;
        }
        const fact = svc.addFact({ text, scope: scope as Fact["scope"] });
        console.log(`Saved ${fact.scope} fact ${fact.id}.`);
        return;
      }
      if (action === "delete") {
        console.log(svc.deleteFact(flags.positional[2] ?? "") ? "Deleted." : "Fact not found.");
        return;
      }
      if (action === "export") {
        const out = svc.memory.exportAll();
        console.log(`Exported ${out.facts.length} fact(s) and ${out.knowledge.length} document(s) to ${out.dir}`);
        return;
      }
      console.error("Unknown memory action. Try: list | search <q> | add <text> [--scope s] | delete <id> | export");
      process.exitCode = 2;
      return;
    }
    if (sub === "skills") {
      const action = flags.positional[1];
      if (action === "list" || !action) {
        for (const skill of svc.store.listSkills()) console.log(`${skill.id}  ${skill.name}  ${skill.status}  v${skill.version} — ${skill.description}`);
        return;
      }
      if (action === "create") {
        const name = flags.positional[2];
        const body = flags.positional.slice(3).join(" ");
        const skill = svc.skills.createSkill({ name, description: "Local skill", body });
        console.log(`Created draft skill ${skill.id} (${skill.name}).`);
        return;
      }
      if (action === "edit") {
        const id = flags.positional[2] ?? "";
        const patch: { description?: string; body?: string; enabled?: boolean; autoLoad?: boolean; appliesTo?: { modes?: RunMode[]; agents?: string[]; workspaces?: string[] } } = {};
        const description = stringFlag(flags, "description");
        if (description !== undefined) patch.description = description;
        const body = stringFlag(flags, "body");
        const file = stringFlag(flags, "file");
        if (file) patch.body = readFileSync(file, "utf8");
        else if (body !== undefined) patch.body = body;
        const enabled = stringFlag(flags, "enabled");
        if (enabled !== undefined) patch.enabled = ["1", "true", "yes", "on"].includes(enabled.toLowerCase());
        const autoLoad = stringFlag(flags, "auto-load");
        if (autoLoad !== undefined) patch.autoLoad = ["1", "true", "yes", "on"].includes(autoLoad.toLowerCase());
        const modes = stringFlag(flags, "modes");
        const agents = stringFlag(flags, "agents");
        const workspaces = stringFlag(flags, "workspaces");
        if (modes !== undefined || agents !== undefined || workspaces !== undefined) {
          const split = (value: string | undefined): string[] | undefined => value === undefined ? undefined : value.split(",").map((v) => v.trim()).filter(Boolean);
          patch.appliesTo = { modes: split(modes) as RunMode[] | undefined, agents: split(agents), workspaces: split(workspaces) };
        }
        const updated = svc.skills.updateSkill(id, patch);
        console.log(`Updated skill ${updated.name} (v${updated.version}, ${updated.status}, ${updated.enabled ? "enabled" : "disabled"}, auto-load ${updated.autoLoad ? "on" : "off"}).`);
        return;
      }
      if (action === "import") {
        const source = flags.positional[2];
        if (!source) {
          console.error("Usage: faraday library skills import <file|->");
          process.exitCode = 2;
          return;
        }
        const markdown = source === "-" ? readFileSync(0, "utf8") : readFileSync(source, "utf8");
        const skill = svc.skills.importSkill(markdown);
        console.log(`Imported draft skill ${skill.id} (${skill.name}, v${skill.version}).`);
        return;
      }
      if (action === "export") {
        const id = flags.positional[2] ?? "";
        const markdown = svc.skills.exportSkill(id);
        const out = stringFlag(flags, "out");
        if (out) {
          writeFileSync(out, markdown, "utf8");
          console.log(`Exported skill ${id} to ${out}.`);
        } else {
          process.stdout.write(markdown);
        }
        return;
      }
      if (action === "test") {
        console.log(`Tested: ${svc.skills.testSkill(flags.positional[2] ?? "").name}`);
        return;
      }
      if (action === "activate") {
        console.log(`Active: ${svc.skills.activateSkill(flags.positional[2] ?? "").name}`);
        return;
      }
      if (action === "retire") {
        console.log(`Retired: ${svc.skills.retireSkill(flags.positional[2] ?? "").name}`);
        return;
      }
      console.error("Unknown skills action. Try: list | create <name> <body> | edit <id> ... | import <file|-> | export <id> [--out file] | test <id> | activate <id> | retire <id>");
      process.exitCode = 2;
      return;
    }
    if (sub === "learn") {
      const proposals = svc.memory.learningProposals();
      if (proposals.length === 0) console.log("No learning proposals right now.");
      for (const p of proposals) console.log(`- ${p.title}\n  evidence: ${p.evidence}\n  suggestion: ${p.suggestion}`);
      return;
    }
    if (sub === "knowledge") {
      const action = flags.positional[1];
      if (action === "add") {
        const title = flags.positional[2];
        const body = flags.positional.slice(3).join(" ");
        const doc = svc.memory.addKnowledge({ title, body });
        console.log(`Added document ${doc.id}.`);
        return;
      }
      if (action === "delete") {
        console.log(svc.deleteKnowledge(flags.positional[2] ?? "") ? "Deleted." : "Document not found.");
        return;
      }
      if (action === "list" || !action) {
        for (const doc of svc.memory.listKnowledge()) console.log(`${doc.id}  ${doc.title} — ${doc.source}`);
        return;
      }
      console.error("Unknown knowledge action. Try: list | add <title> <body> | delete <id>");
      process.exitCode = 2;
      return;
    }
    console.error("Unknown library command. Try: memory | skills | learn | knowledge");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

function printDaemonStatus(svc: FaradayService): void {
  const autonomy = svc.autonomyState();
  console.log(`Daemon service: active runs ${svc.activeRunCount()}. One-shot CLI commands do not keep the scheduler running; the local daemon does.`);
  console.log(`Data folder: ${svc.dataDir}`);
  console.log(`STOP switch: ${autonomy.stopped ? "on — scheduled jobs will not start" : "off — autonomous jobs can start"} (${autonomy.stopFile})`);
}

async function runAutomate(sub: string | undefined, flags: Flags): Promise<void> {
  const svc = service();
  try {
    if (sub === "stop" || sub === "resume") {
      const state = svc.setAutonomyStopped(sub === "stop");
      console.log(`STOP is ${state.stopped ? "on" : "off"} (${state.stopFile}). ${state.stopped ? "Scheduled jobs will not start." : "Autonomous jobs can start again."}`);
      return;
    }
    if (sub === "status") {
      printDaemonStatus(svc);
      return;
    }
    if (sub === "jobs") {
      const action = flags.positional[1];
      if (action === "create") {
        const title = flags.positional[2];
        const prompt = flags.positional.slice(3).join(" ");
        const job = svc.scheduler.createJob({
          title,
          prompt,
          workspaceId: stringFlag(flags, "workspace"),
          mode: stringFlag(flags, "mode") as RunMode | undefined,
          route: stringFlag(flags, "route") as RouteName | undefined,
          access: stringFlag(flags, "access") as AccessMode | undefined,
          confirmFull: stringFlag(flags, "confirm"),
        });
        console.log(`Created job ${job.id}: ${job.title} (next run ${job.nextRunAt ? new Date(job.nextRunAt * 1000).toISOString() : "not scheduled"})`);
        return;
      }
      if (action === "run") {
        const handle = svc.scheduler.runJobNow(flags.positional[2] ?? "");
        console.log(`Started job run: session ${handle.sessionId} run ${handle.runId}`);
        return;
      }
      if (action === "pause" || action === "resume") {
        const job = svc.scheduler.updateJob(flags.positional[2] ?? "", { enabled: action === "resume" });
        console.log(`${action === "resume" ? "Resumed" : "Paused"} job ${job.id}: ${job.title}`);
        return;
      }
      if (action === "delete") {
        console.log(svc.scheduler.deleteJob(flags.positional[2] ?? "") ? "Deleted." : "Job not found.");
        return;
      }
      if (action === "list" || !action) {
        for (const job of svc.store.listJobs()) console.log(`${job.id}  ${job.title}  ${job.enabled ? "enabled" : "paused"}  ${job.schedule.kind}  last=${job.lastStatus ?? "never"}`);
        return;
      }
      console.error("Unknown jobs action. Try: list | create <title> <prompt> | pause <id> | resume <id> | run <id> | delete <id>");
      process.exitCode = 2;
      return;
    }
    if (sub === "outbox") {
      const action = flags.positional[1];
      if (action === "draft") {
        const to = flags.positional[2];
        const subject = flags.positional[3];
        const body = flags.positional.slice(4).join(" ");
        const draft = svc.createDraft({ to, subject, body });
        console.log(`Draft ${draft.id} created. Only the owner can send it.`);
        return;
      }
      if (action === "send") {
        const draft = svc.sendDraft(flags.positional[2] ?? "", stringFlag(flags, "confirm") ?? "");
        console.log(`Sent draft ${draft.id} to ${draft.to}.`);
        return;
      }
      if (action === "delete") {
        console.log(svc.deleteDraft(flags.positional[2] ?? "") ? "Deleted." : "Draft not found.");
        return;
      }
      if (action === "list" || !action) {
        for (const draft of svc.store.listDrafts()) console.log(`${draft.id}  ${draft.status}  to ${draft.to}: ${draft.subject}`);
        return;
      }
      console.error("Unknown outbox action. Try: list | draft <to> <subject> <body> | delete <id> | send <id> --confirm SEND");
      process.exitCode = 2;
      return;
    }
    if (sub === "goals") {
      const goals = svc.ops.readGoals();
      if (!goals.exists) console.log(`No goals file yet. Create ${goals.path} yourself; Faraday never writes it.`);
      else console.log(goals.text);
      return;
    }
    if (sub === "monitor") {
      const action = flags.positional[1];
      const doInstall = flags.booleans.has("install") || action === "install";
      const doRun = flags.booleans.has("run") || action === "run" || !doInstall;
      if (doInstall) {
        const every = stringFlag(flags, "every");
        const minutes = every !== undefined && Number.isFinite(Number(every)) ? Math.max(1, Number(every)) : 240;
        const job = svc.ops.installMonitorJob({ kind: "every", minutes });
        console.log(`Monitor job ${job.id} enabled: every ${minutes} min, next ${job.nextRunAt ? new Date(job.nextRunAt * 1000).toISOString() : "not scheduled"}.`);
      }
      if (doRun) {
        console.log("Running harness monitor (health check + benchmark)...");
        const result = await svc.ops.runMonitor({ includeUi: flags.booleans.has("ui"), analyze: flags.booleans.has("analyze") });
        console.log(result.summary);
        console.log("");
        console.log(formatBenchmark(result.benchmark));
      }
      return;
    }
    if (sub === "daemon") {
      const action = flags.positional[1];
      if (action === "stop" || action === "resume") {
        const state = svc.setAutonomyStopped(action === "stop");
        console.log(`STOP is ${state.stopped ? "on" : "off"} (${state.stopFile}).`);
        return;
      }
      if (action === "status" || !action) {
        printDaemonStatus(svc);
        return;
      }
      console.error("Unknown daemon action. Try: status | stop | resume");
      process.exitCode = 2;
      return;
    }
    console.error("Unknown automate command. Try: jobs | outbox | goals | monitor | status | stop | resume | daemon");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

async function runControl(sub: string | undefined, flags: Flags): Promise<void> {
  const svc = service();
  try {
    if (sub === "doctor") {
      const report = await svc.ops.health();
      for (const check of report.checks) {
        console.log(`${check.ok ? "OK  " : "FAIL"} ${check.id}: ${check.detail}`);
        if (!check.ok && check.fix) console.log(`     fix: ${check.fix}`);
      }
      process.exitCode = report.ok ? 0 : 2;
      return;
    }
    if (sub === "init") {
      const depth = stringFlag(flags, "depth") ?? "standard";
      if (depth !== "guided" && depth !== "standard" && depth !== "expert") {
        console.error("Depth must be guided, standard or expert.");
        process.exitCode = 2;
        return;
      }
      const prefs = svc.updatePreferences({ depth });
      console.log(`Depth set to ${prefs.depth}. Default access is ${prefs.access}. Full access always needs a typed confirmation.`);
      return;
    }
    if (sub === "sandbox") {
      const proof = await probeSandbox(true);
      await svc.connections.refreshPassports(true);
      console.log(`${proof.proven ? "PROVEN" : "NOT PROVEN"} ${proof.backend}: ${proof.detail}`);
      for (const check of proof.checks) console.log(`  ${check.ok ? "ok" : "fail"} ${check.id}: ${check.detail}`);
      if (!proof.proven) process.exitCode = 2;
      return;
    }
    if (sub === "fence" || sub === "box") {
      const action = flags.positional[1];
      if (action === "prove") {
        const checked = fenceCanaryResults(policyOf(svc.config.config.privacy));
        for (const c of checked) console.log(`${c.ok ? (c.blocked ? "BLOCKED" : "REDACTED") : "MISSED"} ${c.name}`);
        await svc.connections.refreshPassports(false);
        process.exitCode = checked.every((c) => c.ok) ? 0 : 2;
        return;
      }
      if (action === "check") {
        const text = flags.positional.slice(2).join(" ");
        const result = checkOutbound(policyOf(svc.config.config.privacy), { text });
        console.log(result.blocked ? `BLOCKED: ${result.reason}` : `ALLOWED: ${result.reason}`);
        for (const f of result.findings) console.log(`  ${f.rule} (${f.kind}): ${f.sample}`);
        if (result.text !== text) console.log(`Would send: ${result.text}`);
        return;
      }
      console.error("Unknown fence action. Try: check <text> | prove");
      process.exitCode = 2;
      return;
    }
    if (sub === "policy") {
      console.log(`Access default: ${svc.config.config.harness.defaultAccess}`);
      console.log("Ask: every write, shell, network and external action waits for approval.");
      console.log("Auto: routine reversible writes and sandboxed commands run; high-risk, network and owner acts ask.");
      console.log("Full: everything except owner acts is allowed after typing the confirmation phrase. Time-boxed by you.");
      console.log("Always refused: protected paths (.env, .git, .ssh, keys), private-mode network, read-only mode writes, owner acts in jobs.");
      console.log("Grants:");
      const grants = svc.store.listGrants();
      if (grants.length === 0) console.log("  none");
      for (const g of grants) console.log(`  ${g.id} ${g.kind}/${g.tool} ${g.scope} expires ${g.expiresAt ? new Date(g.expiresAt * 1000).toISOString() : "never"}`);
      return;
    }
    if (sub === "grants") {
      const action = flags.positional[1];
      if (action === "revoke") {
        const id = flags.positional[2] ?? "";
        const existed = svc.store.listGrants().some((grant) => grant.id === id);
        if (!existed) {
          console.error("Grant not found.");
          process.exitCode = 2;
          return;
        }
        svc.runControl.revokeGrant(id);
        console.log(`Revoked grant ${id}.`);
        return;
      }
      if (action === "list" || !action) {
        const grants = svc.store.listGrants();
        if (grants.length === 0) console.log("No standing grants.");
        for (const g of grants) console.log(`${g.id} ${g.kind}/${g.tool} ${g.scope} expires ${g.expiresAt ? new Date(g.expiresAt * 1000).toISOString() : "never"}`);
        return;
      }
      console.error("Unknown grants action. Try: list | revoke <id>");
      process.exitCode = 2;
      return;
    }
    if (sub === "audit") {
      for (const entry of svc.store.listAudit(40)) console.log(`${entry.seq} ${new Date(entry.at * 1000).toISOString()} ${entry.kind}: ${entry.summary}`);
      return;
    }
    if (sub === "ops") {
      const action = flags.positional[1];
      if (action === "check") {
        const result = await svc.ops.opsCheck(stringFlag(flags, "workspace"));
        for (const check of result.checks) console.log(`${check.ok ? "OK  " : "FAIL"} ${check.id}: ${check.detail}`);
        process.exitCode = result.ok ? 0 : 2;
        return;
      }
      if (action === "backup") {
        const backup = svc.ops.opsBackup();
        console.log(`Backup written: ${backup.path} (${backup.bytes} bytes)`);
        return;
      }
      if (action === "watchman") {
        const result = svc.ops.opsWatchman(stringFlag(flags, "workspace"));
        console.log(`Scanned ${result.checked} file(s); ${result.findings.length} finding(s).`);
        for (const f of result.findings) console.log(`  ${f.path}: ${f.rule} (${f.sample})`);
        process.exitCode = result.ok ? 0 : 2;
        return;
      }
      console.error("Unknown ops action. Try: check | backup | watchman");
      process.exitCode = 2;
      return;
    }
    if (sub === "config") {
      const snapshot = svc.config.snapshot();
      for (const [name, content] of Object.entries(snapshot.files)) {
        console.log(`--- ${name} ---\n${content}`);
      }
      return;
    }
    console.error("Unknown control command. Try: doctor | init | sandbox prove | fence | policy | grants | audit | ops | config");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

function runConnect(sub: string | undefined, flags: Flags): void {
  const svc = service();
  try {
    if (sub === "packs") {
      const action = flags.positional[1] ?? "list";
      if (action === "enable" || action === "disable") {
        const id = flags.positional[2] ?? "";
        const packs = svc.connections.togglePack(id, action === "enable");
        const pack = packs.find((p) => p.id === id);
        console.log(`${action === "enable" ? "Enabled" : "Disabled"} pack ${pack?.name ?? id}.`);
        return;
      }
      if (action === "list") {
        for (const pack of svc.connections.listPacks()) console.log(`${pack.id}  ${pack.enabled ? "enabled" : "off"}  ${pack.status}  — ${pack.name}: ${pack.description}`);
        return;
      }
      console.error("Unknown packs action. Try: list | enable <id> | disable <id>");
      process.exitCode = 2;
      return;
    }
    if (sub === "connectors") {
      const action = flags.positional[1] ?? "list";
      if (action === "add") {
        const name = flags.positional[2] ?? "";
        const kind = stringFlag(flags, "kind") ?? "mcp";
        const kinds = ["mcp", "account", "channel", "web-helper", "share"];
        if (!kinds.includes(kind)) {
          console.error(`Connector kind must be one of: ${kinds.join(", ")}.`);
          process.exitCode = 2;
          return;
        }
        svc.registry.addConnector({ name, kind: kind as never, note: stringFlag(flags, "note") });
        console.log(`Declared connector "${name}" (${kind}). It stays off until a live transport is available.`);
        return;
      }
      if (action === "enable" || action === "disable") {
        const id = flags.positional[2] ?? "";
        svc.registry.toggleConnector(id, action === "enable");
        console.log(`${action === "enable" ? "Enabled" : "Disabled"} connector ${id}.`);
        return;
      }
      if (action === "list") {
        for (const c of svc.registry.listConnectors()) console.log(`${c.id}  ${c.enabled ? "enabled" : "off"}  ${c.kind}  ${c.status}  — ${c.name}`);
        return;
      }
      console.error("Unknown connectors action. Try: list | add <name> --kind <kind> | enable <id> | disable <id>");
      process.exitCode = 2;
      return;
    }
    if (sub === "devices") {
      const action = flags.positional[1] ?? "list";
      if (action === "pair") {
        const name = flags.positional[2] ?? "Paired device";
        const kind = stringFlag(flags, "kind") ?? "phone";
        const kinds = ["phone", "browser", "node", "ide"];
        if (!kinds.includes(kind)) {
          console.error(`Device kind must be one of: ${kinds.join(", ")}.`);
          process.exitCode = 2;
          return;
        }
        const pairing = svc.registry.createPairing(name, kind as never);
        console.log(`Paired ${pairing.device.name} (${pairing.device.id}). Token (shown once): ${pairing.token}`);
        console.log(pairing.note);
        return;
      }
      if (action === "revoke") {
        const id = flags.positional[2] ?? "";
        const devices = svc.registry.revokeDevice(id);
        const device = devices.find((d) => d.id === id);
        console.log(device ? `Revoked device ${device.name} (${device.id}).` : "Device not found.");
        return;
      }
      if (action === "list") {
        for (const d of svc.registry.listDevices()) console.log(`${d.id}  ${d.kind}  ${d.revoked ? "revoked" : "active"}  ${d.name}${d.lastSeenAt ? `  last ${new Date(d.lastSeenAt * 1000).toISOString()}` : ""}`);
        return;
      }
      console.error("Unknown devices action. Try: list | pair <name> [--kind phone] | revoke <id>");
      process.exitCode = 2;
      return;
    }
    console.error("Unknown connect command. Try: packs | connectors | devices");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function parseScheduleFlag(raw: string | undefined): unknown {
  if (!raw) return undefined;
  if (raw === "hourly") return { kind: "hourly" };
  if (raw.startsWith("every:")) return { kind: "every", minutes: Number(raw.slice(6)) };
  if (raw.startsWith("daily:")) return { kind: "daily", time: raw.slice(6) };
  if (raw.startsWith("once:")) return { kind: "once", at: Number(raw.slice(5)) };
  throw new Error("Schedule must be hourly, every:<minutes>, daily:<HH:MM> or once:<unix>.");
}

function numberFlag(flags: Flags, name: string): number | undefined {
  const raw = stringFlag(flags, name);
  if (raw === undefined) return undefined;
  const value = Number(raw);
  if (!Number.isFinite(value)) throw new Error(`--${name} needs a number.`);
  return value;
}

async function runRunnerGroup(kind: "mission" | "loop", sub: string | undefined, flags: Flags): Promise<void> {
  const svc = service();
  try {
    const action = sub ?? "list";
    if (action === "list") {
      const runners = svc.registry.listRunners().filter((r) => r.kind === kind);
      if (runners.length === 0) console.log(`No ${kind}s yet. Create one with: faraday ${kind}s create \"<objective>\"`);
      for (const r of runners) {
        const budget = [r.budgetTokens ? `${r.budgetTokens} tokens` : "", r.budgetUsd ? `$${r.budgetUsd}` : ""].filter(Boolean).join(", ");
        console.log(`${r.id}  ${r.status}  turns ${r.turns}/${r.maxTurns}  iterations ${r.iterations}/${r.maxIterations}  ${r.title}${r.stopReason ? `  — ${r.stopReason}` : ""}${budget ? `  [budget ${budget}]` : ""}`);
      }
      return;
    }
    if (action === "create") {
      const objective = flags.positional.slice(1).join(" ").trim();
      if (!objective) {
        console.error(`Usage: faraday ${kind}s create \"<objective>\" [--title t] [--workspace dir] [--mode m] [--access a] [--route r] [--skills a,b] [--max-turns N] [--max-minutes N] [--checkin N] [--max-iterations N] [--exit-condition text] [--schedule every:N] [--budget-tokens N] [--budget-usd N]`);
        process.exitCode = 2;
        return;
      }
      const workspaceArg = stringFlag(flags, "workspace");
      const workspaceId = workspaceArg ? svc.sessions.addWorkspace({ path: workspaceArg }).id : svc.store.listWorkspaces()[0]?.id;
      const skillsRaw = stringFlag(flags, "skills");
      const runner = svc.registry.createRunner({
        kind,
        objective,
        title: stringFlag(flags, "title"),
        workspaceId,
        mode: stringFlag(flags, "mode") as RunMode | undefined,
        access: stringFlag(flags, "access") as AccessMode | undefined,
        confirmFull: stringFlag(flags, "confirm"),
        route: stringFlag(flags, "route") as RouteName | undefined,
        skills: skillsRaw ? skillsRaw.split(",").map((s) => s.trim()).filter(Boolean) : undefined,
        helperId: stringFlag(flags, "helper"),
        maxTurns: numberFlag(flags, "max-turns"),
        maxMinutes: numberFlag(flags, "max-minutes"),
        checkinSeconds: numberFlag(flags, "checkin"),
        maxIterations: numberFlag(flags, "max-iterations"),
        exitCondition: stringFlag(flags, "exit-condition"),
        schedule: parseScheduleFlag(stringFlag(flags, "schedule")),
        budgetTokens: numberFlag(flags, "budget-tokens"),
        budgetUsd: numberFlag(flags, "budget-usd"),
      });
      console.log(`Created ${runner.kind} ${runner.id}: ${runner.title}`);
      console.log(`  max turns ${runner.maxTurns} · max minutes ${runner.maxMinutes} · max iterations ${runner.maxIterations} · check-in ${runner.checkinSeconds}s${runner.schedule ? ` · schedule ${runner.schedule.kind}` : ""}`);
      return;
    }
    const id = flags.positional[1] ?? "";
    if (!id) {
      console.error(`Usage: faraday ${kind}s ${action} <id>`);
      process.exitCode = 2;
      return;
    }
    if (action === "show") {
      const runner = svc.registry.getRunner(id);
      if (!runner) throw new Error("Mission or loop not found.");
      console.log(JSON.stringify(runner, null, 2));
      return;
    }
    if (action === "pause") {
      const runner = svc.registry.pauseRunner(id);
      console.log(`Paused ${runner.id}: ${runner.title}`);
      return;
    }
    if (action === "stop") {
      const runner = svc.registry.stopRunner(id);
      console.log(`Stopped ${runner.id}: ${runner.title}`);
      return;
    }
    if (action === "steer") {
      const note = flags.positional.slice(2).join(" ").trim();
      if (!note) {
        console.error(`Usage: faraday ${kind}s steer <id> <note>`);
        process.exitCode = 2;
        return;
      }
      const runner = svc.registry.steerRunner(id, note);
      console.log(`Steered ${runner.id}: ${runner.title}`);
      return;
    }
    if (action === "delete") {
      console.log(svc.registry.deleteRunner(id) ? `Deleted ${id}.` : "Mission or loop not found.");
      return;
    }
    if (action === "start" || action === "resume") {
      const runner = action === "start" ? svc.registry.startRunner(id) : svc.registry.resumeRunner(id);
      console.log(`Started ${runner.kind} ${runner.id}: ${runner.title}`);
      let lastProgress = runner.progress.length;
      let lastStatus = runner.status;
      for (;;) {
        await sleep(200);
        const current = svc.registry.getRunner(id);
        if (!current) break;
        if (current.progress.length > lastProgress) {
          for (const line of current.progress.slice(lastProgress)) console.log(`  progress: ${line.split("\n")[0].slice(0, 160)}`);
          lastProgress = current.progress.length;
        }
        if (current.status !== lastStatus) {
          console.log(`  status: ${current.status}${current.stopReason ? ` — ${current.stopReason}` : ""}`);
          lastStatus = current.status;
        }
        if (current.status !== "running") {
          console.log(`${current.kind} ${current.id}: ${current.status} (turns ${current.turns}/${current.maxTurns}, iterations ${current.iterations}/${current.maxIterations})${current.stopReason ? ` — ${current.stopReason}` : ""}`);
          if (current.status === "failed") process.exitCode = 2;
          break;
        }
      }
      return;
    }
    console.error(`Unknown ${kind} action. Try: list | create <objective> | start <id> | pause <id> | resume <id> | stop <id> | steer <id> <note> | show <id> | delete <id>`);
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

function runSettings(sub: string | undefined, flags: Flags): void {
  const svc = service();
  try {
    if (!sub || sub === "show" || sub === "list") {
      console.log(JSON.stringify(svc.config.config.harness, null, 2));
      return;
    }
    if (sub === "set") {
      const key = flags.positional[1] ?? "";
      const raw = flags.positional.slice(2).join(" ").trim();
      if (!key || !raw) {
        console.error("Usage: faraday settings set <key> <value>");
        process.exitCode = 2;
        return;
      }
      const bool = (value: string): boolean => {
        const lowered = value.toLowerCase();
        if (["1", "true", "yes", "on"].includes(lowered)) return true;
        if (["0", "false", "no", "off"].includes(lowered)) return false;
        throw new Error(`${key} needs true or false.`);
      };
      const int = (value: string, low: number, high: number): number => {
        const n = Number(value);
        if (!Number.isFinite(n) || n < low || n > high) throw new Error(`${key} must be a number from ${low} to ${high}.`);
        return Math.floor(n);
      };
      let patch: Partial<HarnessSettings>;
      if (key === "defaultMode") {
        if (!RUN_MODES.includes(raw as RunMode)) throw new Error(`defaultMode must be one of: ${RUN_MODES.join(", ")}.`);
        patch = { defaultMode: raw as RunMode };
      } else if (key === "defaultRoute") {
        if (!ROUTES.includes(raw as RouteName)) throw new Error(`defaultRoute must be one of: ${ROUTES.join(", ")}.`);
        patch = { defaultRoute: raw as RouteName };
      } else if (key === "defaultAccess") {
        if (!ACCESS_MODES.includes(raw as AccessMode)) throw new Error(`defaultAccess must be one of: ${ACCESS_MODES.join(", ")}.`);
        patch = { defaultAccess: raw as AccessMode };
      } else if (key === "maxSteps") patch = { maxSteps: int(raw, 1, 60) };
      else if (key === "turnTimeoutMs") patch = { turnTimeoutMs: int(raw, 5000, 1_800_000) };
      else if (key === "checkinSeconds") patch = { checkinSeconds: int(raw, 10, 86_400) };
      else if (key === "missionMaxTurns") patch = { missionMaxTurns: int(raw, 1, 100) };
      else if (key === "missionMaxMinutes") patch = { missionMaxMinutes: int(raw, 1, 1440) };
      else if (key === "loopMaxIterations") patch = { loopMaxIterations: int(raw, 1, 100) };
      else if (key === "loopMaxMinutes") patch = { loopMaxMinutes: int(raw, 1, 1440) };
      else if (key === "compactionThreshold") {
        const n = Number(raw);
        if (!Number.isFinite(n) || n < 0.2 || n > 0.9) throw new Error("compactionThreshold must be a number from 0.2 to 0.9.");
        patch = { compactionThreshold: n };
      } else if (key === "helperConcurrency") patch = { helperConcurrency: int(raw, 1, 6) };
      else if (key === "skillAutoLoad") patch = { skillAutoLoad: bool(raw) };
      else if (key === "notifications") patch = { notifications: bool(raw) };
      else if (key === "safetyCopy") patch = { safetyCopy: bool(raw) };
      else throw new Error(`Unknown setting: ${key}`);
      const next = svc.updateHarness(patch, stringFlag(flags, "confirm"));
      console.log(`Set ${key}. Harness settings: ${JSON.stringify(next)}`);
      return;
    }
    console.error("Unknown settings action. Try: show | set <key> <value>");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

async function runApps(sub: string | undefined, flags: Flags): Promise<void> {
  const svc = service();
  try {
    const action = sub ?? "list";
    if (action === "list") {
      const apps = svc.apps.listWrappedApps();
      for (const app of apps) {
        const m = app.manifest;
        console.log(`${m.id}  [${m.tier}]  ${app.status}  automation=${m.automationAllowed ? "allowed" : "off"}  ${m.name}${app.grant ? `  grant ${app.grant.id} until ${new Date(app.grant.expiresAt * 1000).toISOString()}` : ""}`);
        console.log(`  ${m.policyNote}`);
      }
      return;
    }
    if (action === "manifests") {
      console.log(JSON.stringify(svc.apps.wrappedAppManifests(), null, 2));
      return;
    }
    if (action === "grant") {
      const appId = flags.positional[1] ?? "";
      if (!appId) {
        console.error("Usage: faraday apps grant <appId> [--actions a,b] [--minutes N]");
        process.exitCode = 2;
        return;
      }
      const actionsRaw = stringFlag(flags, "actions");
      const grant = svc.apps.grantWrappedApp(appId, actionsRaw ? actionsRaw.split(",").map((a) => a.trim()).filter(Boolean) : undefined, numberFlag(flags, "minutes"));
      console.log(`Granted ${grant.id} for ${grant.appId}: actions ${grant.actions.join(", ")} until ${new Date(grant.expiresAt * 1000).toISOString()}.`);
      return;
    }
    if (action === "revoke") {
      const grantId = flags.positional[1] ?? "";
      const grant = svc.apps.revokeWrappedAppGrant(grantId);
      console.log(grant ? `Revoked grant ${grant.id}.` : "Grant not found.");
      return;
    }
    if (action === "handoff") {
      const appId = flags.positional[1] ?? "";
      if (!appId) {
        console.error("Usage: faraday apps handoff <appId> [--url URL] [--command CMD]");
        process.exitCode = 2;
        return;
      }
      const handoff = svc.apps.handoffWrappedApp(appId, { url: stringFlag(flags, "url"), command: stringFlag(flags, "command") });
      console.log(`Handoff ${handoff.id} (${handoff.kind}) for ${handoff.appId}: ${handoff.status}. ${handoff.note}`);
      return;
    }
    if (action === "input") {
      const handoffId = flags.positional[1] ?? "";
      const text = flags.positional.slice(2).join(" ");
      const handoff = svc.inputHandoff(handoffId, text);
      console.log(`Sent input to handoff ${handoff.id} (${handoff.status}).`);
      return;
    }
    if (action === "close") {
      const handoff = svc.apps.closeHandoff(flags.positional[1] ?? "");
      console.log(`Closed handoff ${handoff.id}.`);
      return;
    }
    if (action === "prove") {
      const appId = flags.positional[1] ?? "";
      const proof = await svc.apps.proveWrappedApp(appId);
      console.log(`${proof.ok ? "PROVEN" : "NOT PROVEN"} ${proof.appId}: ${proof.detail}`);
      console.log(`Receipt: ${proof.receipt.id} (${proof.receipt.action}, approved=${String(proof.receipt.approved)}, canary=${String(Boolean(proof.receipt.canary))})`);
      if (!proof.ok) process.exitCode = 2;
      return;
    }
    console.error("Unknown apps action. Try: list | manifests | grant <app> [--actions a,b] [--minutes N] | revoke <grant> | handoff <app> [--url URL] [--command CMD] | input <handoff> <text> | close <handoff> | prove <app>");
    process.exitCode = 2;
  } finally {
    svc.close();
  }
}

function openBrowser(url: string): void {
  if (process.env.FARADAY_NO_OPEN === "1") return;
  let command = "xdg-open";
  let args = [url];
  if (process.platform === "darwin") command = "open";
  else if (process.platform === "win32") {
    command = "cmd";
    args = ["/c", "start", "", url];
  } else if (!process.env.DISPLAY && !process.env.WAYLAND_DISPLAY) return;
  try {
    const child = spawn(command, args, { detached: true, stdio: "ignore" });
    child.on("error", () => {});
    child.unref();
  } catch {
    // The URL is printed, so opening a browser is best effort.
  }
}

async function startDaemon(options: { port?: number; open?: boolean } = {}): Promise<void> {
  const dir = dataDir();
  const port = options.port ?? Number(process.env.FARADAY_PORT ?? "3210");
  const running = await createFaradayServer({ dataDir: dir, port, workDir: defaultWorkDir() });
  console.log(`Faraday 2 daemon is running at ${running.url}`);
  console.log(`Data folder: ${dir}`);
  console.log(`Local token file: ${join(dir, "control.token")}`);
  console.log(`The web UI is at ${running.url}. To let a new browser in: faraday open`);
  if (options.open) openBrowser(running.entryLink());
  const shutdown = async (): Promise<void> => {
    await running.close();
    process.exit(0);
  };
  process.on("SIGINT", () => void shutdown());
  process.on("SIGTERM", () => void shutdown());
}

function parseConsoleFlags(argv: string[]): ConsoleFlags {
  const flags = parseFlags(argv);
  const mode = stringFlag(flags, "mode");
  const route = stringFlag(flags, "route");
  const access = stringFlag(flags, "access");
  if (mode !== undefined && !RUN_MODES.includes(mode as RunMode)) throw new Error(`Mode must be one of: ${RUN_MODES.join(", ")}.`);
  if (route !== undefined && !ROUTES.includes(route as RouteName)) throw new Error(`Route must be one of: ${ROUTES.join(", ")}.`);
  if (access !== undefined && !ACCESS_MODES.includes(access as AccessMode)) throw new Error(`Access must be one of: ${ACCESS_MODES.join(", ")}.`);
  return {
    workspace: stringFlag(flags, "workspace"),
    mode: mode as RunMode | undefined,
    route: route as RouteName | undefined,
    access: access as AccessMode | undefined,
    resume: stringFlag(flags, "resume"),
    noTui: flags.booleans.has("no-tui"),
  };
}

async function main(): Promise<void> {
  const first = args[0];
  if (first === "--help" || first === "-h" || first === "help") {
    printHelp();
    return;
  }
  if (first === "--version" || first === "version") {
    console.log("faraday 2.0.0-beta.1");
    return;
  }
  if (first === "brief") {
    const svc = service();
    try {
      for (const line of svc.ops.brief().lines) console.log(`${line.label}: ${line.text}`);
    } finally {
      svc.close();
    }
    return;
  }
  const appCommands = ["app", "start", "serve", "dashboard", "workbench"];
  if (first && appCommands.includes(first)) {
    const rest = args.slice(1);
    if (rest.includes("--help") || rest.includes("-h")) {
      printHelp();
      return;
    }
    const flags = parseFlags(rest);
    const portRaw = stringFlag(flags, "port");
    const port = portRaw !== undefined ? Number(portRaw) : undefined;
    if (port !== undefined && (!Number.isFinite(port) || port <= 0)) {
      console.error("--port needs a positive number.");
      process.exitCode = 2;
      return;
    }
    await startDaemon({ port, open: !flags.booleans.has("no-open") });
    return;
  }
  if (args.length === 0 || (first && first.startsWith("-"))) {
    const consoleFlags = parseConsoleFlags(args);
    const useTui = !consoleFlags.noTui && process.env.FARADAY_TUI !== "0" && Boolean(process.stdout.isTTY) && Boolean(process.stdin.isTTY);
    if (useTui) await runConsole(consoleFlags);
    else await runLineRepl(consoleFlags);
    return;
  }
  const aliases: Record<string, [string, string?]> = {
    doctor: ["control", "doctor"],
    init: ["control", "init"],
    run: ["work", "run"],
    review: ["work", "review"],
    rollback: ["work", "revert"],
    models: ["fleet", "models"],
    probe: ["fleet", "probe"],
    offload: ["fleet", "helpers"],
    memory: ["library", "memory"],
    skills: ["library", "skills"],
    learn: ["library", "learn"],
    daemon: ["automate", "daemon"],
    goals: ["automate", "goals"],
    outbox: ["automate", "outbox"],
    box: ["control", "fence"],
    eye: ["control", "doctor"],
    connectors: ["connect", "connectors"],
    packs: ["connect", "packs"],
    devices: ["connect", "devices"],
    stop: ["automate", "stop"],
    resume: ["automate", "resume"],
    mission: ["missions"],
    loop: ["loops"],
    app: ["apps"],
  };
  let group = args[0];
  let rest = args.slice(1);
  if (aliases[group]) {
    const [newGroup, newSub] = aliases[group];
    group = newGroup;
    rest = newSub ? [newSub, ...rest] : rest;
  }
  const flags = parseFlags(rest);
  const sub = flags.positional[0];
  if (group === "work" || group === "repl" || group === "chat") {
    if (group === "repl" || group === "chat") {
      await workChat();
      return;
    }
    await runWork(sub, flags);
    return;
  }
  if (group === "missions" || group === "loops") {
    await runRunnerGroup(group === "loops" ? "loop" : "mission", sub, flags);
    return;
  }
  if (group === "settings") {
    runSettings(sub, flags);
    return;
  }
  if (group === "apps") {
    await runApps(sub, flags);
    return;
  }
  if (group === "fleet") {
    await runFleet(sub, flags);
    return;
  }
  if (group === "library") {
    runLibrary(sub, flags);
    return;
  }
  if (group === "automate") {
    await runAutomate(sub, flags);
    return;
  }
  if (group === "connect") {
    runConnect(sub, flags);
    return;
  }
  if (group === "control") {
    await runControl(sub, flags);
    return;
  }
  console.error(`Unknown command: ${group}. Try "faraday help".`);
  process.exitCode = 2;
}

try {
  await main();
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 2;
}
