// Shared loop guards for the main run loop and the read-only subagent loop.
// Pure logic: the callers decide what to do with a nudge or a stop.

import { createProgress } from "./backAndForth.ts";
import type { Progress } from "./backAndForth.ts";
import { createMissingPath } from "./missingPath.ts";
import type { MissingPath } from "./missingPath.ts";

export { capToolResult } from "./context.ts";

export interface RunGuard {
  explorationStreak: number;
  recentLooks: string[];
  explorationNudges: number;
  verifyNudges: number;
  contextTrims: number;
  /** The latest run_check or run_command output, first 300 characters, kept for the context note. */
  lastCheck?: string;
  unverifiedEdit: boolean;
  /** Whether the run gets somewhere, or keeps coming back to the same failures. */
  progress: Progress;
  /** fs_write calls that came without a file name (missingPath.ts). */
  missingPath: MissingPath;
}

export interface GuardObservation {
  /** Text the caller appends to the tool result, or null. */
  nudge: string | null;
  /** The caller must end the run before running this call. */
  stop: boolean;
}

// Web lookups neither extend nor end an exploration streak.
const NEUTRAL_TOOLS = new Set(["web_fetch", "web_search"]);

export const LOOK_NUDGE_AT = 10;
export const LOOK_STRONG_NUDGE_AT = 20;
export const LOOK_STOP_AT = 30;

export function createGuard(): RunGuard {
  return { explorationStreak: 0, recentLooks: [], explorationNudges: 0, verifyNudges: 0, contextTrims: 0, unverifiedEdit: false, progress: createProgress(), missingPath: createMissingPath() };
}

/**
 * Records one tool call in the exploration streak. A write resets the streak and the recent looks.
 * `argsKey` is the call's arguments as stable JSON. `flavor` picks the nudge wording: a subagent is read-only,
 * so its nudges never mention writing.
 */
export function observeToolCall(
  guard: RunGuard,
  call: { name: string; argsKey: string },
  wasWrite: boolean,
  flavor: "main" | "subagent" = "main",
): GuardObservation {
  if (NEUTRAL_TOOLS.has(call.name)) return { nudge: null, stop: false };
  if (wasWrite) {
    guard.explorationStreak = 0;
    guard.recentLooks = [];
    return { nudge: null, stop: false };
  }
  guard.explorationStreak++;
  guard.recentLooks = [...guard.recentLooks, `${call.name} ${call.argsKey}`].slice(-4);
  if (guard.explorationStreak >= LOOK_STOP_AT) return { nudge: null, stop: true };
  const count = guard.explorationStreak;
  if (flavor === "subagent") {
    if (count >= LOOK_STRONG_NUDGE_AT) {
      return { nudge: `You have looked at the code ${count} times in a row. Stop searching now. Your next step must be your final report.`, stop: false };
    }
    if (count >= LOOK_NUDGE_AT) {
      return { nudge: `You have looked at the code ${count} times in a row. You have enough context. Report what you found now, in plain words, with no more searches.`, stop: false };
    }
    return { nudge: null, stop: false };
  }
  if (count >= LOOK_STRONG_NUDGE_AT) {
    return { nudge: `You have looked at the code ${count} times in a row without changing anything. Stop reading. Your next step must be fs_write or fs_patch. If you cannot write it, say exactly what is missing and why.`, stop: false };
  }
  if (count >= LOOK_NUDGE_AT) {
    return { nudge: `You have looked at the code ${count} times in a row without changing anything. You have enough context. Write the code now with fs_write or fs_patch, then run the check. If something is truly missing, say exactly what.`, stop: false };
  }
  return { nudge: null, stop: false };
}
