// Offers to hand a job to Claude Code or Antigravity when the model on this computer could not carry it, and does so
// only after the owner's yes to that one hand-off. The signs are plain facts about the run; no model is asked to judge.

import type { RunMode, RunRecord, Workspace } from "@faraday/protocol";
import { clampText } from "@faraday/protocol";
import { isConfined } from "@faraday/sys";
import { isRepeatError, isStuckError } from "./backAndForth.ts";
import { checkOutbound, policyOf } from "./fenceFloor.ts";
import { helperConfinement } from "./orchestrator.ts";
import { PERSONAL_MARK, hideSecrets } from "./reach.ts";
import { isPersonalChat } from "./reachRun.ts";
import { isStepLimitError } from "./stepLimit.ts";
import type { FaradayService } from "./service.ts";

export interface HandoffHelper {
  id: string;
  name: string;
  /** Whose limits a hand-off uses. */
  plan: string;
  ready: boolean;
  /** What is missing when it is not ready. */
  need: "install" | "check" | null;
}

export interface HandoffOffer {
  sessionId: string;
  runId: string;
  reason: string;
  /** The project folder the helper gets a copy of. */
  folder: string;
  /** The text that would be sent. The owner may change it. */
  prompt: string;
  mode: "build" | "review" | "plan" | "research";
  helpers: HandoffHelper[];
  /** False when the sandbox does not work here, so a helper could read other files. */
  confined: boolean;
}

export const HANDOFF_HELPERS = [
  { id: "claude", plan: "your Claude plan's limits" },
  { id: "agy", plan: "your Google plan's limits" },
];

const HANDOFF_TIMEOUT_MS = 15 * 60_000;
const ACTIVE = new Set(["planning", "acting", "awaiting_approval"]);
/** The owner asking for it, in so many words. */
const ASKED = /\b(hand|send|pass|give|delegate|escalate|ask|use|try)\b[^.\n]{0,40}\b(claude( code)?|antigravity|agy|(an? )?(online|cloud|outside) (helper|model))\b/i;

/** Why a run looks too big for the model on this computer, or null when nothing says so. */
export function handoffSign(run: Pick<RunRecord, "status" | "error" | "prompt">): string | null {
  if (run.status === "failed") {
    const error = run.error;
    if (isStepLimitError(error)) return "It used all its steps before the job was finished.";
    if (isStuckError(error)) return "It kept running into the same problem.";
    if (isRepeatError(error)) return "It kept repeating the same step.";
    if (error?.startsWith("Stopped after 30 looks")) return "It kept reading the code without getting to the change.";
    if (error?.startsWith("The model's reply was cut off twice")) return "The job was too big for one reply.";
    if (error?.startsWith("Turn timeout reached")) return "It ran out of time.";
  }
  if (run.status !== "cancelled" && ASKED.test(run.prompt)) return "You asked for an online helper.";
  return null;
}

const runIds = (service: FaradayService, sessionId: string): string[] =>
  service.store.listEvents(sessionId).flatMap((event) => (event.type === "turn.started" && event.runId ? [event.runId] : []));

/** Why nothing from this chat may go online, or null. */
export function handoffBarred(service: FaradayService, sessionId: string, workspace: Workspace): string | null {
  if (workspace.private) return "This project is private.";
  if (isConfined(workspace.path)) return "This is a draft folder.";
  // A chat also counts as personal when it carried on from one that was, because its report can repeat what that one saw.
  const chats = new Set([sessionId]);
  for (const event of service.store.listEvents(sessionId)) {
    if (event.type !== "note" || event.data.kind !== "resume" || !Array.isArray(event.data.fromRunIds)) continue;
    for (const id of event.data.fromRunIds) {
      const earlier = service.store.getRun(String(id));
      if (earlier) chats.add(earlier.sessionId);
    }
  }
  for (const chat of chats) {
    if (runIds(service, chat).some((id) => service.store.getRun(id)?.route === "private")) return "This is a private chat.";
    if (isPersonalChat(service.store, chat)) return "This chat has seen your own files.";
    if (service.store.listEvents(chat).some((event) => JSON.stringify(event.data).includes(PERSONAL_MARK))) return "This chat has seen your own files.";
  }
  return null;
}

function helpersOf(service: FaradayService): HandoffHelper[] {
  const all = service.connections.listHelpers();
  return HANDOFF_HELPERS.flatMap(({ id, plan }) => {
    const helper = all.find((h) => h.id === id);
    if (!helper) return [];
    const ready = Boolean(helper.canDelegate) && !helper.blockedReason;
    return [{ id, name: helper.name, plan, ready, need: ready ? null : helper.installed ? ("check" as const) : ("install" as const) }];
  });
}

/** What the helper is told: what was asked in this chat, and where the local model got to. */
function handoffPrompt(service: FaradayService, sessionId: string, run: RunRecord): string {
  const events = service.store.listEvents(sessionId);
  const asked = [...new Set(events.flatMap((event) => {
    if (event.type !== "turn.started" || !event.runId) return [];
    // Text already handed out is not repeated.
    if (service.store.getRun(event.runId)?.model.startsWith("helper:")) return [];
    const text = String(event.data.prompt ?? "").trim();
    return /^(continue|go on|carry on|keep going)[.!]?$/i.test(text) ? [] : [text];
  }))];
  const last = events.filter((event) => event.runId === run.id && event.type === "assistant.message").at(-1);
  const parts = [
    `Task from the owner of this project:\n${clampText(asked[0] ?? run.prompt, 3000)}`,
    ...(asked.length > 1 ? [`Asked later in the same chat:\n${asked.slice(-4).filter((text) => text !== asked[0]).map((text) => `- ${clampText(text, 600)}`).join("\n")}`] : []),
    ...(last ? [`A smaller model worked on this first. Its last report, which may be wrong:\n${clampText(String(last.data.text ?? ""), 2500)}`] : []),
  ];
  return hideSecrets(parts.join("\n\n"));
}

const helperMode = (mode: RunMode): HandoffOffer["mode"] => (mode === "build" ? "build" : mode === "plan" ? "plan" : mode === "research" ? "research" : "review");

/** The offer for a chat's latest run. `asked` is the owner pressing the button, which needs no other sign. */
export async function handoffOffer(service: FaradayService, sessionId: string, options: { asked?: boolean } = {}): Promise<{ offer: HandoffOffer | null; barred?: string }> {
  const session = service.store.getSession(sessionId);
  const workspace = session && service.store.getWorkspace(session.workspaceId);
  if (!session || !workspace) return { offer: null };
  const runId = runIds(service, sessionId).at(-1);
  const run = runId ? service.store.getRun(runId) : undefined;
  if (!run || ACTIVE.has(run.status) || run.model.startsWith("helper:")) return { offer: null };
  const reason = handoffSign(run) ?? (options.asked ? "You asked for an online helper." : null);
  if (!reason) return { offer: null };
  const barred = handoffBarred(service, sessionId, workspace);
  if (barred) return { offer: null, barred };
  return {
    offer: {
      sessionId,
      runId: run.id,
      reason,
      folder: workspace.path,
      prompt: handoffPrompt(service, sessionId, run),
      mode: helperMode(run.mode),
      helpers: helpersOf(service),
      confined: await helperConfinement(),
    },
  };
}

export interface HandoffInput {
  sessionId: string;
  runId: string;
  helperId: string;
  prompt: string;
  /** What the card the owner said yes to stated. */
  confined: boolean;
}

/** Carries out one hand-off the owner said yes to. Everything is checked again, because the card may be old. */
export async function startHandoff(service: FaradayService, input: HandoffInput): Promise<{ runId: string; sessionId: string }> {
  const { offer, barred } = await handoffOffer(service, input.sessionId, { asked: true });
  if (barred) throw new Error(`${barred} Nothing was sent.`);
  if (!offer || offer.runId !== input.runId) throw new Error("The chat has moved on since this was offered. Nothing was sent.");
  const helper = offer.helpers.find((h) => h.id === input.helperId);
  if (!helper) throw new Error("That helper cannot be offered. Nothing was sent.");
  if (!helper.ready) throw new Error(`${helper.name} is not set up yet. Set it up on the Connect page. Nothing was sent.`);
  if (!offer.confined) throw new Error("The sandbox does not work on this computer, so no helper is run. Nothing was sent.");
  if (offer.confined !== input.confined) throw new Error("What the helper could see has changed since this was offered. Read the card again. Nothing was sent.");
  const prompt = input.prompt.trim();
  if (!prompt) throw new Error("Type what the helper should do. Nothing was sent.");
  if (prompt.includes(PERSONAL_MARK)) throw new Error("That text comes from your own files. Nothing was sent.");
  const workspace = service.store.getWorkspace(service.store.getSession(input.sessionId)?.workspaceId ?? "");
  if (!workspace) throw new Error("Workspace not found.");
  if (service.autonomyState().stopped) throw new Error("STOP is on. Nothing was sent.");
  if (service.store.listRuns(50).some((run) => run.workspaceId === workspace.id && ACTIVE.has(run.status))) throw new Error("A task is still running in this project. Wait for it to finish. Nothing was sent.");
  const fence = checkOutbound(policyOf(service.config.config.privacy), { text: prompt, privateProject: workspace.private });
  if (fence.blocked) throw new Error(`Privacy checks blocked this: ${fence.reason} Nothing was sent.`);

  service.audit("handoff.approved", `Owner approved handing a job to ${helper.name}`, { sessionId: input.sessionId, runId: input.runId, data: { helperId: helper.id, mode: offer.mode, confined: offer.confined } });
  return new Promise((resolve, reject) => {
    let started = false;
    let runId = "";
    // Whatever waits on this run, a mission or the command line, is told how it ended.
    const settle = (status: RunRecord["status"], text: string, error?: string) => service.runControl.resolveRunWaiters({ runId, sessionId: input.sessionId, status, text, ...(error ? { error } : {}) });
    service.subagents
      .delegateDirect({
        workspaceId: workspace.id,
        helperId: helper.id,
        prompt,
        mode: offer.mode,
        sessionId: input.sessionId,
        timeoutMs: HANDOFF_TIMEOUT_MS,
        onStart: (id) => {
          runId = id;
          started = true;
          resolve({ runId, sessionId: input.sessionId });
          return service.runControl.runCancellation(runId).controller.signal;
        },
      })
      .then((done) => settle("done", done.result))
      // A failure after the start is shown in the chat by the run itself.
      .catch((error) => {
        if (!started) return reject(error);
        settle(service.store.getRun(runId)?.status ?? "failed", "", error instanceof Error ? error.message : String(error));
      });
  });
}
