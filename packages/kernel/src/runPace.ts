// Keeps long runs quick. A local model keeps what it has read, and reads again from the first place where a request
// differs from the last one. So old output is shortened rarely and by a lot, and the start of the request never changes.

import { basename, isAbsolute, relative } from "node:path";
import { estimateTokens, messageTokens } from "./context.ts";
import type { ModelMessage, ModelResponse, ModelToolCall } from "./models.ts";

/** Reading everything that is left after a trim should take about this long. */
const REREAD_SECONDS = 40;
const clamp = (value: number, low: number, high: number): number => Math.max(low, Math.min(high, value));

/** Reading speed by model, in tokens a second, from its own reports. Kept while Faraday runs. */
const readSpeed = new Map<string, number>();

export interface Pace {
  /** Real tokens for each token estimated. */
  scale: number;
  /** What the model was last sent, to see how much of the next request is new to it. */
  sent: string[];
}
export const createPace = (): Pace => ({ scale: 1, sent: [] });

/** When to trim and how far down, in estimated tokens. A quarter of the window, 6,144 at most, stays free for the reply. */
export function trimLimits(window: number, model: string, pace: Pace): { budget: number; target: number } {
  const budget = window - clamp(window * 0.25, 0, 6144);
  const speed = readSpeed.get(model);
  const target = speed === undefined ? window * 0.4 : clamp(speed * REREAD_SECONDS, window * 0.3, window * 0.45);
  return { budget: Math.floor(budget / pace.scale), target: Math.floor(target / pace.scale) };
}

const keyOf = (message: ModelMessage): string => `${message.role}\n${message.content}\n${message.toolCalls ? JSON.stringify(message.toolCalls) : ""}`;

/** How much of this request the model has not read yet, and how long that should take. */
export function startCall(pace: Pace, model: string, messages: ModelMessage[], toolText: string): { tokens: number; seconds?: number } {
  const now = [toolText, ...messages.map(keyOf)];
  let same = 0;
  while (same < now.length && now[same] === pace.sent[same]) same++;
  pace.sent = now;
  const estimate = (same === 0 ? estimateTokens(toolText) : 0) + messages.slice(Math.max(0, same - 1)).reduce((sum, message) => sum + messageTokens(message), 0);
  const tokens = Math.round(estimate * pace.scale);
  const speed = readSpeed.get(model);
  return { tokens, ...(speed ? { seconds: Math.round(tokens / speed) } : {}) };
}

/** Learns the real size and speed from the model's report. A count far from the estimate leaves out what was cached, so it is ignored. */
export function endCall(pace: Pace, model: string, response: ModelResponse, estimate: number, newTokens: number): void {
  const scale = response.tokensIn / Math.max(1, estimate);
  if (response.kind === "local" && estimate > 2000 && scale > 0.8 && scale < 1.6) pace.scale = Math.max(1, scale);
  // Short reads are mostly start-up time and say little about speed.
  if (response.readMs && newTokens >= 2000) readSpeed.set(model, newTokens / (response.readMs / 1000));
}

export function waitText(wait: { tokens: number; seconds?: number }): string {
  const size = wait.tokens >= 1000 ? `about ${Math.round(wait.tokens / 1000)},000` : "a few hundred";
  return `The model is reading ${size} tokens${wait.seconds && wait.seconds >= 5 ? `, which should take about ${wait.seconds} seconds` : ""}.`;
}

// Reading files.

const READS = new Set(["fs_read", "fs_read_range"]);
const INSTRUCTIONS = /\.(md|markdown|txt|rst)$/i;
const SMALL_READ_LINES = 80;

/** Characters of one file read that the model gets. More fits in a bigger window, and one big read beats many small ones. */
export const readCap = (window: number, together = 1): number => {
  const one = clamp(window * 0.5, 6000, 16_000);
  // Many reads in one step share a quarter of the window, so that together they always fit.
  return Math.floor(together > 2 ? Math.max(2500, Math.min(one, (window * 0.9) / together)) : one);
};

export interface ReadLog {
  /** Call ids whose results are the task's instructions and are never shortened. */
  keep: Set<string>;
  kept: Map<string, { text: string; id: string }>;
  keptChars: number;
  small: Map<string, number>;
}
export const createReadLog = (): ReadLog => ({ keep: new Set(), kept: new Map(), keptChars: 0, small: new Map() });

/** A text file the owner named in the request holds the task itself. */
export function isInstruction(prompt: string, path: string, root: string): boolean {
  if (!INSTRUCTIONS.test(path)) return false;
  const rel = (isAbsolute(path) ? relative(root, path) : path).replace(/^\.\//, "");
  return prompt.includes(rel) || prompt.includes(basename(path));
}

/** Cuts a long read after a whole line and says where to go on. */
export function capRead(text: string, max: number): string {
  if (text.length <= max) return text;
  const cut = text.lastIndexOf("\n", max - 200);
  const next = /^(\d+)\t/.exec(text.slice(cut + 1));
  if (cut <= 0 || !next) return "";
  const foot = text.slice(text.lastIndexOf("\n[") + 1);
  const total = /of (\d+)/.exec(foot)?.[1];
  return `${text.slice(0, cut)}\n[Cut here: line ${next[1]} is next${total ? `, of ${total}` : ""}. Go on with fs_read and offset ${next[1]}, or find a word with fs_search and this file as path.]`;
}

/** What the model gets for one file read, or null when this is not one. */
export function readResult(log: ReadLog, call: ModelToolCall, text: string, about: { prompt: string; root: string; window: number; together?: number }): string | null {
  const path = call.arguments.path;
  if (!READS.has(call.name) || typeof path !== "string" || !/^\d+\t/.test(text)) return null;
  const lines = text.split("\n").filter((line) => /^\d+\t/.test(line));
  if (isInstruction(about.prompt, path, about.root)) {
    const known = log.kept.get(path);
    const have = known ? new Set(known.text.split("\n")) : null;
    if (have && text.length > 2000 && lines.every((line) => have.has(line))) {
      return `[${path} has not changed, and these lines are still above in this chat, from when you read them first. Look there. To find a word in it, use fs_search with this file as path.]`;
    }
    // Together at most a fifth of the window.
    const room = Math.floor(about.window * 0.2) * 3 - log.keptChars;
    const shown = text.length <= room ? text : "";
    if (shown && !(have && lines.every((line) => have.has(line)))) {
      log.keep.add(call.id);
      log.kept.set(path, { text: known ? `${known.text}\n${shown}` : shown, id: call.id });
      log.keptChars += shown.length;
      return shown;
    }
  }
  let shown = capRead(text, readCap(about.window, about.together));
  if (!shown) return null;
  if (lines.length < SMALL_READ_LINES && call.name === "fs_read_range") {
    const count = (log.small.get(path) ?? 0) + 1;
    log.small.set(path, count);
    if (count >= 3) shown += `\n\n[You have read ${count} small pieces of ${path}. Read a large part at once with fs_read (up to 400 lines), or find the words with fs_search and this file as path.]`;
  }
  return shown;
}
