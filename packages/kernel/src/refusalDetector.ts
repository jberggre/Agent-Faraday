// Pure classifier for a cloud helper's reply: is it a usage or rate limit, a short refusal, or fine?
// Limit checks run first. Refusals only count for short, quiet replies (no tool calls, no file changes).

import { parseLimitError } from "./limitErrors.ts";

export type ReplyVerdict =
  | { kind: "ok" }
  | { kind: "refusal"; reason: string }
  | { kind: "limit"; reason: string; resetAt: number | null };

export type ClassifyInput = {
  text: string;
  exitCode?: number | null;
  toolCalls?: number;
  filesChanged?: number;
  nowMs?: number;
};

const SHORT_REPLY_CHARS = 600;
const RESET_WINDOW_CHARS = 40;

const LIMIT_PATTERNS: RegExp[] = [
  /\bhttp\s*(?:status\s*)?:?\s*429\b/,
  /\b(?:status|error)\s*(?:code\s*)?:?\s*429\b/,
  /\b429\s+too many\b/,
  /\brate[\s-]?limit/,
  /\bquota\b/,
  /\busage limit\b/,
  /\bweekly limit\b/,
  /\b5-hour limit\b/,
  /\blimit reached\b/,
  /\btoo many requests\b/,
  /\bresource[\s_]exhausted\b/,
  /\btry again (?:in|after)\s/,
  /\bretry (?:after|in)\s+\d/,
];

const REFUSAL_PATTERNS: RegExp[] = [
  /\bi (?:can't|cannot|can not) (?:help|assist)(?: you)? with\b/,
  /\bi(?:'m| am) not able to (?:assist|help)\b/,
  /\bi won't be able to\b/,
  /\bagainst my guidelines\b/,
  /\bi(?:'m| am) unable to comply\b/,
  /\bcan(?:'t|not) assist with that\b/,
  /\bnot something i can help with\b/,
];

const RESET_TRIGGER = /\b(?:try again (?:in|after)|retry (?:after|in)|resets? (?:in|after))\b/;
const DURATION_PART = /(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)?\b/g;

function normalizeText(text: string): string {
  return text.replace(/[‘’ʼ]/g, "'");
}

function looksLikeRefusal(lower: string): boolean {
  if (REFUSAL_PATTERNS.some((pattern) => pattern.test(lower))) return true;
  return /\bas an ai\b/.test(lower) && /\bcannot\b|\bcan't\b|\bcan not\b/.test(lower);
}

function unitSeconds(unit: string): number {
  if (unit.startsWith("d")) return 86_400;
  if (unit.startsWith("h")) return 3_600;
  if (unit.startsWith("m")) return 60;
  return 1;
}

function parseCompoundDurationMs(lower: string, nowMs: number): number | null {
  const trigger = RESET_TRIGGER.exec(lower);
  if (!trigger) return null;
  const start = trigger.index + trigger[0].length;
  const windowText = lower.slice(start, start + RESET_WINDOW_CHARS);
  let seconds = 0;
  let first = true;
  for (const part of windowText.matchAll(DURATION_PART)) {
    const amount = Number(part[1]);
    if (part[2]) {
      seconds += amount * unitSeconds(part[2]);
    } else if (first) {
      // A bare number straight after "retry after" is read as seconds.
      seconds = amount;
    }
    first = false;
  }
  if (seconds <= 0) return null;
  return nowMs + Math.round(seconds * 1000);
}

// Reads a reset time from the text: delegates ISO, relative, and zoned wall-clock parsing to parseLimitError,
// preferring compound durations (e.g. "2h 30m") when present.
function parseResetMs(text: string, lower: string, nowMs: number): number | null {
  const parsed = parseLimitError(text, new Date(nowMs).toISOString());
  const compound = parseCompoundDurationMs(lower, nowMs);
  if (parsed.resetAt !== undefined) {
    const ms = Date.parse(parsed.resetAt);
    if (!Number.isNaN(ms)) return compound !== null && compound > ms ? compound : ms;
  }
  return compound;
}

export function classifyReply(input: ClassifyInput): ReplyVerdict {
  const trimmed = (input.text ?? "").trim();
  if (trimmed === "") return { kind: "ok" };

  const normal = normalizeText(trimmed);
  const lower = normal.toLowerCase();
  const toolCalls = input.toolCalls ?? 0;
  const filesChanged = input.filesChanged ?? 0;
  const quiet = toolCalls === 0 && filesChanged === 0;
  const failed = typeof input.exitCode === "number" && input.exitCode !== 0;
  const nowMs = input.nowMs ?? Date.now();

  // A rate limit only counts when the helper did no work and the reply is short, or the run itself failed.
  // Otherwise a review or long answer that mentions "rate limit" or "quota" in a successful run would read as a limit.
  if (((quiet && trimmed.length < SHORT_REPLY_CHARS) || failed) && LIMIT_PATTERNS.some((pattern) => pattern.test(lower))) {
    return {
      kind: "limit",
      reason: "The helper reports a usage or rate limit.",
      resetAt: parseResetMs(normal, lower, nowMs),
    };
  }

  if (quiet && trimmed.length < SHORT_REPLY_CHARS && looksLikeRefusal(lower)) {
    return { kind: "refusal", reason: "The helper declined the request." };
  }

  return { kind: "ok" };
}
