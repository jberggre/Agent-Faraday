// Plain line REPL for non-TTY terminals and FARADAY_TUI=0 / --no-tui.

import { createInterface } from "node:readline/promises";
import { stdin as input, stdout as output } from "node:process";
import { FULL_ACCESS_PHRASE, RUN_MODES, ROUTES, ACCESS_MODES, resolveRunDefaults } from "@faraday/protocol";
import type { AccessMode, ApprovalDecision, RouteName, RunMode } from "@faraday/protocol";
import { createBackend } from "./client.ts";
import type { ConsoleBackend } from "./client.ts";
import type { ConsoleFlags } from "./console.ts";

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function runLineRepl(flags: ConsoleFlags): Promise<void> {
  const backend: ConsoleBackend = await createBackend();
  const rl = createInterface({ input, output });
  try {
    let boot = await backend.bootstrap();
    let workspace = boot.workspaces[0];
    if (flags.workspace) {
      const found = boot.workspaces.find((w) => w.path === flags.workspace || w.name === flags.workspace || w.id === flags.workspace);
      if (found) workspace = found;
      else {
        const added = await backend.addWorkspace(flags.workspace);
        boot = await backend.bootstrap();
        workspace = boot.workspaces.find((w) => w.id === added.id) ?? workspace;
      }
    }
    if (!workspace) {
      const added = await backend.addWorkspace(process.cwd());
      boot = await backend.bootstrap();
      workspace = boot.workspaces.find((w) => w.id === added.id) ?? boot.workspaces[0];
    }
    if (!workspace) throw new Error("No workspace is available.");
    let session = flags.resume
      ? boot.sessions.find((s) => s.id === flags.resume || s.id.startsWith(flags.resume ?? "")) ?? (await backend.createSession(workspace.id))
      : await backend.createSession(workspace.id);
    const defaults = resolveRunDefaults(boot.config.harness, { mode: flags.mode, route: flags.route, access: flags.access });
    let mode: RunMode = defaults.mode;
    let route: RouteName = defaults.route;
    let access: AccessMode = defaults.access;
    let fullPhrase: string | undefined;
    if (access === "full") {
      access = "ask";
      console.log("Full access needs the typed phrase. Use /access full <phrase>.");
    }
    console.log(`Faraday 2 line mode · workspace ${workspace.name} · session ${session.id}`);
    console.log(`mode=${mode} route=${route} access=${access}. Type /help for commands, /quit to leave.`);

    const askApproval = async (id: string): Promise<ApprovalDecision> => {
      const answer = (await rl.question("Approve? [y]once / [s]ession / [p]roject / [N]no: ").catch(() => "n")).trim().toLowerCase();
      if (answer === "y" || answer === "yes") return "once";
      if (answer === "s") return "session";
      if (answer === "p") return "project";
      return "deny";
    };

    const waitForRun = async (runId: string): Promise<void> => {
      let printedTools = 0;
      let printedChecks = 0;
      let printedPlan = "";
      let printedAssistant = "";
      for (;;) {
        const detail = await backend.sessionDetail(session.id);
        const run = detail.runs.find((r) => r.id === runId);
        const pendingApproval = detail.approvals.find((a) => a.status === "pending");
        if (pendingApproval) {
          console.log(`\n[approval] ${pendingApproval.action.summary}`);
          console.log(`  risk: ${pendingApproval.action.risk}${pendingApproval.action.ownerAct ? " · owner act" : ""}`);
          console.log(`  ${pendingApproval.action.preview.kind}: ${pendingApproval.action.preview.body.split("\n").slice(0, 8).join("\n  ")}`);
          const decision = await askApproval(pendingApproval.id);
          await backend.decideApproval(pendingApproval.id, decision);
          continue;
        }
        const pendingQuestion = detail.questions.find((q) => q.status === "pending");
        if (pendingQuestion) {
          console.log(`\n[question] ${pendingQuestion.question}${pendingQuestion.options?.length ? `\n  options: ${pendingQuestion.options.join(" | ")}` : ""}`);
          const answer = (await rl.question("Answer: ").catch(() => "")).trim() || "Proceed with your best judgement.";
          await backend.answerQuestion(pendingQuestion.id, answer);
          continue;
        }
        const tools = detail.events.filter((e) => e.type === "tool.finished");
        for (const event of tools.slice(printedTools)) {
          console.log(`[tool] ${String(event.data.name)}: ${event.data.denied ? `denied (${String(event.data.reason ?? "")})` : event.data.ok ? "ok" : "failed"} (${String(event.data.durationMs ?? 0)} ms)`);
        }
        printedTools = tools.length;
        const checks = detail.events.filter((e) => e.type === "check.finished");
        for (const event of checks.slice(printedChecks)) console.log(`[check] ${String(event.data.name)}: ${event.data.passed ? "passed" : "failed"}`);
        printedChecks = checks.length;
        const plan = [...detail.events].reverse().find((e) => e.type === "plan.updated");
        if (plan) {
          const key = JSON.stringify(plan.data);
          if (key !== printedPlan) {
            printedPlan = key;
            const steps = Array.isArray(plan.data.steps) ? (plan.data.steps as Array<{ title?: string; status?: string }>) : [];
            console.log(`[plan] ${String(plan.data.goal ?? "")}`);
            for (const step of steps) console.log(`  [${step.status ?? "pending"}] ${step.title ?? ""}`);
          }
        }
        const message = [...detail.events].reverse().find((e) => e.type === "assistant.message");
        if (message && typeof message.data.text === "string" && message.data.text !== printedAssistant) {
          printedAssistant = message.data.text;
        }
        if (run && ["done", "failed", "cancelled"].includes(run.status)) {
          if (run.status === "done") {
            if (printedAssistant) console.log(`\nFARADAY\n${printedAssistant}`);
          } else if (run.status === "failed") {
            if (printedAssistant) console.log(`\nFARADAY\n${printedAssistant}`);
            console.error(`\nRun failed: ${run.error ?? "unknown error"}`);
          } else {
            console.log("\nRun cancelled.");
          }
          return;
        }
        await sleep(150);
      }
    };

    for (;;) {
      const raw = await rl.question("\n> ").catch(() => null);
      if (raw === null) break;
      const text = raw.trim();
      if (!text) continue;
      if (text === "/quit" || text === "/exit" || text === "exit" || text === "quit") break;
      if (text.startsWith("/")) {
        const parts = text.split(/\s+/);
        const cmd = parts[0].toLowerCase();
        const args = parts.slice(1);
        const arg = args.join(" ");
        if (cmd === "/help") {
          console.log("Commands: /mode /route /access /workspace /new /sessions /plan /build /skills /missions /loops /fleet /apps /settings /stop /quit");
        } else if (cmd === "/mode") {
          const next = args[0] as RunMode | undefined;
          if (next && RUN_MODES.includes(next)) { mode = next; console.log(`Mode: ${mode}`); }
          else console.log(`Mode must be one of: ${RUN_MODES.join(", ")}.`);
        } else if (cmd === "/route") {
          const next = args[0] as RouteName | undefined;
          if (next && ROUTES.includes(next)) { route = next; console.log(`Route: ${route}`); }
          else console.log(`Route must be one of: ${ROUTES.join(", ")}.`);
        } else if (cmd === "/access") {
          const next = args[0] as AccessMode | undefined;
          if (next === "full") {
            const phrase = args.slice(1).join(" ");
            if (phrase === FULL_ACCESS_PHRASE) { access = "full"; fullPhrase = phrase; console.log("Full access is on for this session."); }
            else console.log(`Full access needs the exact phrase: /access full ${FULL_ACCESS_PHRASE}`);
          } else if (next && ACCESS_MODES.includes(next)) { access = next; fullPhrase = undefined; console.log(`Access: ${access}`); }
          else console.log(`Access must be one of: ${ACCESS_MODES.join(", ")}.`);
        } else if (cmd === "/workspace") {
          if (!arg) console.log(`Workspace: ${workspace.name}`);
          else {
            const added = await backend.addWorkspace(arg);
            boot = await backend.bootstrap();
            workspace = boot.workspaces.find((w) => w.id === added.id) ?? workspace;
            session = await backend.createSession(workspace.id);
            console.log(`Workspace: ${workspace.name} · session ${session.id}`);
          }
        } else if (cmd === "/new") {
          session = await backend.createSession(workspace.id);
          console.log(`New session ${session.id}`);
        } else if (cmd === "/sessions") {
          boot = await backend.bootstrap();
          for (const s of boot.sessions.slice(0, 20)) console.log(`${s.id}  ${s.title}`);
        } else if (cmd === "/plan") {
          const detail = await backend.sessionDetail(session.id);
          const plan = detail.artifacts.filter((a) => a.kind === "plan").slice(-1)[0];
          console.log(plan ? plan.body : "No plan artifact yet.");
        } else if (cmd === "/build") {
          const detail = await backend.sessionDetail(session.id);
          const plan = detail.artifacts.filter((a) => a.kind === "plan").slice(-1)[0];
          if (!plan) console.log("No plan artifact yet. Run a Plan turn first.");
          else {
            mode = "build";
            const handle = await backend.sendMessage(session.id, { text: `Build this plan:\n\n${plan.body}`, mode, access, route, confirmFull: fullPhrase });
            await waitForRun(handle.runId);
          }
        } else if (cmd === "/skills") {
          boot = await backend.bootstrap();
          for (const s of boot.skills) console.log(`${s.name}  ${s.status}  v${s.version}  ${s.enabled ? "enabled" : "disabled"}  auto=${s.autoLoad ? "on" : "off"}`);
        } else if (cmd === "/missions" || cmd === "/loops") {
          boot = await backend.bootstrap();
          const kind = cmd === "/missions" ? "mission" : "loop";
          for (const r of boot.runners.filter((x) => x.kind === kind)) console.log(`${r.status}  ${r.title}  turns ${r.turns}/${r.maxTurns}  iterations ${r.iterations}/${r.maxIterations}`);
        } else if (cmd === "/fleet") {
          boot = await backend.bootstrap();
          for (const s of boot.scoreboard) console.log(`${s.name}: runs ${s.runs}, ok ${s.successes}, fail ${s.failures}, avg ${s.avgDurationMs} ms`);
          for (const h of boot.helpers.filter((x) => !x.canDelegate)) console.log(`${h.name}: ${h.status}${h.blockedReason ? ` — ${h.blockedReason}` : ""}`);
        } else if (cmd === "/apps") {
          boot = await backend.bootstrap();
          for (const a of boot.wrappedApps) console.log(`${a.manifest.name}  [${a.manifest.tier}]  ${a.status}  ${a.manifest.automationAllowed ? "automation allowed" : "user handoff only"}`);
        } else if (cmd === "/settings") {
          boot = await backend.bootstrap();
          const h = boot.config.harness;
          console.log(`default mode=${h.defaultMode} route=${h.defaultRoute} access=${h.defaultAccess} maxSteps=${h.maxSteps} checkin=${h.checkinSeconds}s helperConcurrency=${h.helperConcurrency} skillAutoLoad=${h.skillAutoLoad}`);
        } else if (cmd === "/stop") {
          boot = await backend.bootstrap();
          const next = !boot.autonomy.stopped;
          await backend.setAutonomyStopped(next);
          console.log(next ? "STOP is on." : "STOP is off.");
        } else {
          console.log(`Unknown command ${cmd}. Try /help.`);
        }
        continue;
      }
      const handle = await backend.sendMessage(session.id, { text, mode, access, route, confirmFull: fullPhrase });
      await waitForRun(handle.runId);
    }
  } finally {
    rl.close();
    await backend.close().catch(() => {});
  }
}
