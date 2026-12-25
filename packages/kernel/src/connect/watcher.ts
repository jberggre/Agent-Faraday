// Watches the output of a wrapped terminal window (Freebuff, DeepAI Code) and decides
// when the owner must look at it. Faraday only reads the output; the owner types into the
// visible terminal. Pure logic: the caller supplies the clock and feeds the chunks.
//
// Rules (the tests in tests/connect-watcher.test.ts pin each one):
// - push(chunk):
//   1. Strip ANSI CSI escape sequences from the chunk (ESC [ params final-byte).
//   2. Remove every "\r" (so "\r\n" becomes "\n").
//   3. Append the result to the rolling buffer and keep only the last maxBuffer chars.
//   4. Classify the text `carry + strippedChunk` with classifyOutput(text, 0).
//      `carry` is the last 64 chars of the buffer after the previous push, but ONLY if
//      that previous push did not match; after a push that matched (reported or
//      suppressed by cooldown), carry is "". This lets a pattern split across chunks
//      ("Do you tr" + "ust this folder? (y/n)") match once, and never match twice.
//   5. No match: return null.
//   6. Match with reason R: if R was reported at time T and now - T < cooldownMs, return
//      null (the suppressed match does not move T). Otherwise remember now as R's report
//      time and return { reason: R, at: now(), excerpt }. "Exactly cooldownMs later" is
//      reported. Cooldown is per reason, so a different reason is reported immediately.
//   Every push counts as activity for tick(), even an ANSI-only or empty chunk.
// - tick(): idle detection. Returns null if no push has happened since creation or reset.
//   If now() - lastPushAt >= idleMs and idle has not already been returned since the last
//   push, returns { reason: "idle", at: now(), excerpt } and marks idle as returned.
//   Otherwise null. tick() ignores and does not update the cooldown table.
// - lines(n = 20): the last n non-empty lines of the buffer. The buffer is split on "\n";
//   a line is empty if trim() is "". Each returned line has trailing whitespace removed.
//   A final line without "\n" counts as a line.
// - excerpt (used in events): the last 3 non-empty lines from lines(3), joined with "\n".
// - reset(): clears buffer, carry, cooldown table, last push time and idle state. After
//   reset, tick() returns null until the next push.

import type { AttentionReason } from "./attention.ts";
import { classifyOutput } from "./attention.ts";

export interface AttentionEvent {
  reason: AttentionReason;
  /** Value of now() when the event was produced. */
  at: number;
  /** Last 3 non-empty plain-text lines of the buffer, joined with "\n". */
  excerpt: string;
}

export interface WatcherOptions {
  now: () => number;
  /** Silence needed before tick() reports "idle". Default 30000. */
  idleMs?: number;
  /** Minimum gap before the same reason is reported again. Default 5000. */
  cooldownMs?: number;
  /** Rolling buffer size in characters. Default 4000. */
  maxBuffer?: number;
}

export interface Watcher {
  push(chunk: string): AttentionEvent | null;
  tick(): AttentionEvent | null;
  lines(n?: number): string[];
  reset(): void;
}

export function createWatcher(options: WatcherOptions): Watcher {
  const {
    now,
    idleMs = 30000,
    cooldownMs = 5000,
    maxBuffer = 4000,
  } = options;

  let buffer = "";
  let carry = "";
  let sinceMatch = "";
  let lastPushAt: number | null = null;
  let idleReturned = false;
  const cooldownTable = new Map<AttentionReason, number>();

  function getLines(n: number = 20): string[] {
    const allLines = buffer.split("\n");
    const nonEmpty = allLines
      .map(line => line.trimEnd())
      .filter(line => line.trim() !== "");
    return nonEmpty.slice(-n);
  }

  function getExcerpt(): string {
    return getLines(3).join("\n");
  }

  function push(chunk: string): AttentionEvent | null {
    // 1. Strip ANSI CSI escape sequences
    const stripped = chunk.replace(/\x1b\[[0-9;]*[a-zA-Z]/g, "");
    
    // 2. Remove every "\r"
    const cleaned = stripped.replace(/\r/g, "");
    
    // 3. Append to buffer and keep only last maxBuffer chars
    buffer += cleaned;
    if (buffer.length > maxBuffer) {
      buffer = buffer.slice(-maxBuffer);
    }
    
    // 4. Classify carry + cleaned
    sinceMatch = (sinceMatch + cleaned).slice(-maxBuffer);
    const textToClassify = carry + cleaned;
    const result = classifyOutput(textToClassify, 0);
    
    // 5. No match: return null
    if (!result.needsAttention) {
      carry = sinceMatch.slice(-64);
      lastPushAt = now();
      idleReturned = false;
      return null;
    }
    
    // 6. Match with reason R
    const reason = result.reason!;
    const currentTime = now();
    const lastReported = cooldownTable.get(reason);
    
    // Check cooldown
    if (lastReported !== undefined && currentTime - lastReported < cooldownMs) {
      // Suppressed - don't update cooldown table
      carry = ""; sinceMatch = "";
      lastPushAt = currentTime;
      idleReturned = false;
      return null;
    }
    
    // Report the event
    cooldownTable.set(reason, currentTime);
    carry = ""; sinceMatch = "";
    lastPushAt = currentTime;
    idleReturned = false;
    
    return {
      reason,
      at: currentTime,
      excerpt: getExcerpt(),
    };
  }

  function tick(): AttentionEvent | null {
    if (lastPushAt === null) {
      return null;
    }
    
    const currentTime = now();
    const silence = currentTime - lastPushAt;
    
    if (silence >= idleMs && !idleReturned) {
      idleReturned = true;
      return {
        reason: "idle",
        at: currentTime,
        excerpt: getExcerpt(),
      };
    }
    
    return null;
  }

  function lines(n: number = 20): string[] {
    return getLines(n);
  }

  function reset(): void {
    buffer = "";
    carry = ""; sinceMatch = "";
    lastPushAt = null;
    idleReturned = false;
    cooldownTable.clear();
  }

  return {
    push,
    tick,
    lines,
    reset,
  };
}