// Resuming unfinished work. A run that hits its time or step limit, fails, or is cut off by a restart
// leaves its steps in the event log. When the same request is sent again, or the chat continues, the
// next run is told what was already done, and a command that already ran is not repeated blindly.

import type { FaradayEvent, RunRecord } from "@faraday/protocol";
import { nowUnix } from "@faraday/protocol";
import type { ToolDefinition } from "./tools.ts";
import { INTERRUPTED_RUN_MESSAGE } from "./store.ts";
import type { Store } from "./store.ts";
import { stableJson } from "./serviceTypes.ts";
import { isPersonalChat, staysLocal } from "./reachRun.ts";
import { isStepLimitError } from "./stepLimit.ts";
import { isRepeatError, isStuckError } from "./backAndForth.ts";
import { notesFor } from "./runNotes.ts";

/** Older unfinished runs are left alone: the workspace has likely moved on. */
const MAX_AGE_SECONDS = 24 * 3600;
const MAX_RUNS = 6;
const MAX_LINES = 30;
export const FILE_TOOLS = new Set(["fs_write", "fs_patch", "fs_edit_lines"]);
/** Checks are meant to be run again, and "process" only looks at or stops background programs. */
const REPEATABLE_TOOLS = new Set(["run_check", "process"]);

export interface EarlierStep {
  name: string;
  label: string;
  outcome: "done" | "failed" | "unknown";
  at: number;
  output: string;
}

export interface ResumePlan {
  /** True when an attempt it draws on came from a chat that stays on this computer. */
  personal: boolean;
  fromRunIds: string[];
  /** Added to the request, so the model knows where the earlier attempt stopped. */
  note: string;
  /** Steps with side effects that finished, or may have. Each is held back once, then allowed. */
  held: Map<string, EarlierStep>;
}

/** The same step written two ways gives one key: a leading "cd <workspace> &&" and the time limit do not count. */
export function stepKey(name: string, args: Record<string, unknown>, workspacePath: string): string {
  if (typeof args.command !== "string") return `${name}\n${stableJson(args)}`;
  let command = args.command.trim();
  for (const quote of ["", '"', "'"]) {
    const prefix = `cd ${quote}${workspacePath}${quote}`;
    if (!command.startsWith(prefix)) continue;
    const rest = /^\/?\s*&&\s*(.+)$/s.exec(command.slice(prefix.length));
    if (rest) command = rest[1];
  }
  return `${name}\n${command}`;
}

function hasSideEffects(tool: ToolDefinition | undefined): boolean {
  return Boolean(tool && (tool.sideEffect === "process" || tool.sideEffect === "external") && !REPEATABLE_TOOLS.has(tool.name));
}

function shorten(text: string, max: number): string {
  const clean = text.replace(/\s+/g, " ").trim();
  return clean.length > max ? `${clean.slice(0, max)}...` : clean;
}

/** The steps of one run that changed something, or may have, keyed so a repeat can be recognised. */
export function stepsOf(events: FaradayEvent[], tools: Map<string, ToolDefinition>, workspacePath: string): Map<string, EarlierStep> {
  const steps = new Map<string, EarlierStep>();
  const finished = new Map(events.filter((e) => e.type === "tool.finished").map((e) => [String(e.data.toolCallId), e]));
  for (const event of events) {
    if (event.type !== "tool.started") continue;
    const name = String(event.data.name);
    if (!FILE_TOOLS.has(name) && !hasSideEffects(tools.get(name))) continue;
    const args = (event.data.arguments ?? {}) as Record<string, unknown>;
    const end = finished.get(String(event.data.toolCallId));
    const cutOff = !end || end.data.reason === INTERRUPTED_RUN_MESSAGE;
    const key = stepKey(name, args, workspacePath);
    const outcome = cutOff ? "unknown" : end.data.ok === true ? "done" : "failed";
    // A later failure of the same step does not undo an earlier success.
    if (outcome === "failed" && steps.has(key)) continue;
    steps.set(key, {
      name,
      label: shorten(FILE_TOOLS.has(name) ? String(args.path ?? "") : typeof args.command === "string" ? args.command : stableJson(args), 240),
      outcome,
      at: event.at,
      output: shorten(String(end?.data.output ?? ""), 400),
    });
  }
  return steps;
}

/** Runs from before the last step was kept for a report ended as done. */
function reachedStepLimit(events: FaradayEvent[]): boolean {
  return events.some((e) => e.type === "assistant.message" && String(e.data.text ?? "").startsWith("The run reached its step limit"));
}

function clock(at: number): string {
  return new Date(at * 1000).toTimeString().slice(0, 5);
}

/** Finds the unfinished work this run continues, or null when it starts fresh. */
export function planResume(
  store: Store,
  tools: Map<string, ToolDefinition>,
  run: RunRecord,
  options: { workspacePath: string; autonomous: boolean; hosted: boolean },
): ResumePlan | null {
  // "Summarize this" in two chats is two different jobs when the chats hold attached files.
  const hasFiles = (sessionId: string): boolean => store.listEvents(sessionId).some((e) => e.type === "turn.started" && e.data.attachments !== undefined);
  const samePrompt = (other: RunRecord): boolean => other.prompt.trim() === run.prompt.trim() && (other.sessionId === run.sessionId || (!hasFiles(run.sessionId) && !hasFiles(other.sessionId)));
  const candidates = store
    .listRuns(200)
    .sort((a, b) => a.startedAt - b.startedAt)
    .reverse()
    .filter((other) => {
      if (other.id === run.id || other.workspaceId !== run.workspaceId) return false;
      if (other.startedAt < nowUnix() - MAX_AGE_SECONDS) return false;
      // A scheduled job repeats its prompt on purpose, so it only resumes within its own chat.
      return other.sessionId === run.sessionId || (!options.autonomous && samePrompt(other));
    });

  const attempts: Array<{ run: RunRecord; steps: Map<string, EarlierStep> }> = [];
  for (const other of candidates) {
    if (!["done", "failed", "cancelled"].includes(other.status)) continue;
    const events = store.listEvents(other.sessionId).filter((e) => e.runId === other.id);
    const steps = stepsOf(events, tools, options.workspacePath);
    if (other.status === "done" && !reachedStepLimit(events)) {
      // Finished work ends the search. A question asked in between, such as "what happened?", does not.
      if (samePrompt(other) || steps.size > 0) break;
      continue;
    }
    // Private work never goes to a hosted model.
    if (options.hosted && (other.route === "private" || isPersonalChat(store, other.sessionId))) continue;
    attempts.push({ run: other, steps });
    if (attempts.length >= MAX_RUNS) break;
  }

  const steps = new Map<string, EarlierStep>();
  for (const attempt of attempts.reverse()) {
    for (const [key, step] of attempt.steps) {
      if (step.outcome === "failed" && steps.has(key)) continue;
      steps.set(key, step);
    }
  }
  // The newest attempt's own account of what is left, when it had time to give one.
  const newest = attempts.at(-1)?.run;
  const report = newest && [isStepLimitError, isStuckError, isRepeatError].some((ended) => ended(newest.error)) ? store.listEvents(newest.sessionId).filter((e) => e.runId === newest.id && e.type === "assistant.message").at(-1) : undefined;
  // What the earlier attempts wrote down about what they read, unless that was about the owner's own files in another chat.
  const notes = notesFor(attempts.map((attempt) => attempt.run).filter((other) => other.sessionId === run.sessionId || !isPersonalChat(store, other.sessionId))
    .flatMap((other) => store.listEvents(other.sessionId).filter((e) => e.runId === other.id && e.type === "note" && e.data.kind === "notes").map((e) => String(e.data.bare))));
  if (steps.size === 0 && !report && !notes) return null;

  const held = new Map([...steps].filter(([, step]) => step.outcome !== "failed" && !FILE_TOOLS.has(step.name)));
  const line = (step: EarlierStep): string => `- ${clock(step.at)} ${step.name}: ${step.label}${step.output && !FILE_TOOLS.has(step.name) ? ` -> ${step.output}` : ""}`;
  const section = (title: string, outcome: EarlierStep["outcome"]): string[] => {
    const all = [...steps.values()].filter((step) => step.outcome === outcome);
    return all.length > 0 ? [title, ...all.slice(-MAX_LINES).map(line)] : [];
  };
  const note = [
    "[Faraday resume note] An earlier attempt in this project stopped before it finished. If this request continues that work, carry on from where it stopped. If it is about something else, ignore this note.",
    ...section("Already done, do not repeat:", "done"),
    ...section("Started, but it is not known whether they finished. Check their effect before doing anything else:", "unknown"),
    ...section("Failed. Check what they changed before trying again:", "failed"),
    ...(report ? [`Its own report: ${String(report.data.text).slice(0, 2500)}`] : []),
    ...(notes ? [`Notes from what it read:\n${notes}`] : []),
    "Files may have been read before but their contents are not in this chat. Read again only what you need.",
  ].join("\n");
  const personal = attempts.some((attempt) => attempt.run.route === "private" || staysLocal(store, attempt.run.sessionId));
  return { fromRunIds: attempts.map((attempt) => attempt.run.id), note, held, personal };
}

/** Holds back a step the earlier attempt already took. Returns what to tell the model, or null to let the call run. */
export function holdRepeat(plan: ResumePlan | null | undefined, name: string, args: Record<string, unknown>, workspacePath: string): string | null {
  const key = stepKey(name, args, workspacePath);
  const step = plan?.held.get(key);
  if (!plan || !step) return null;
  plan.held.delete(key);
  if (step.outcome === "unknown") {
    return `NOT RUN: the earlier attempt started this at ${clock(step.at)} and was cut off, so it may already have taken effect. Check its effect first. If it still needs to run, call it again.`;
  }
  return `NOT RUN AGAIN: the earlier attempt already did this at ${clock(step.at)} and it succeeded. Its result was: ${step.output || "(no output)"}\nGo on to the next step. Call it again only if the task needs it to run a second time.`;
}
