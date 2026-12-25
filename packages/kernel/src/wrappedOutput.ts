// Plain-text output for a wrapped window. Faraday only reads what the shell prints:
// the terminal codes are stripped, the text is kept in a rolling buffer with
// absolute offsets, and attention is raised from the new output only.

import { classifyOutput } from "./connect/attention.ts";
import type { AttentionReason } from "./connect/attention.ts";

const COMPLETE_ESCAPE = /^\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])/;
const IDLE_MS = 30_000;
const COOLDOWN_MS = 60_000;
const MAX_PENDING = 4_000;

/** Removes colours, cursor and mode codes, OSC titles and stray control bytes. Keeps newlines and tabs. */
export function stripTerminal(text: string): string {
  return text
    .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b[@-Z\\-_]/g, "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "")
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, "");
}

/** Rolling buffer. Offsets count stripped characters since the window opened, so they never shift when old text is trimmed. */
export class OutputBuffer {
  private text = "";
  private startOffset = 0;
  private total = 0;
  private pendingEscape = "";

  private readonly maxChars: number;

  constructor(maxChars = 200_000) {
    this.maxChars = maxChars;
  }

  /** Adds raw terminal output. Returns the plain text that was added. */
  append(raw: string): string {
    let data = this.pendingEscape + raw;
    this.pendingEscape = "";
    const escAt = data.lastIndexOf("\x1b");
    if (escAt >= 0 && data.length - escAt < 64 && !COMPLETE_ESCAPE.test(data.slice(escAt))) {
      this.pendingEscape = data.slice(escAt);
      data = data.slice(0, escAt);
    }
    const plain = stripTerminal(data);
    if (!plain) return "";
    this.text += plain;
    this.total += plain.length;
    if (this.text.length > this.maxChars) {
      const drop = this.text.length - this.maxChars;
      this.text = this.text.slice(drop);
      this.startOffset += drop;
    }
    return plain;
  }

  /** Text after `since`. `truncated` means some text the caller had not read was already trimmed. */
  read(since: number): { text: string; next: number; truncated: boolean } {
    const wanted = Math.max(0, Math.floor(since));
    const from = Math.max(wanted, this.startOffset);
    return {
      text: this.text.slice(from - this.startOffset),
      next: this.total,
      truncated: wanted < this.startOffset,
    };
  }
}

/**
 * Raw terminal output for the xterm view. Escape codes are kept so full-screen programs draw.
 * The text passed in has already been redacted by the caller. Offsets count raw characters.
 */
export class RawBuffer {
  private text = "";
  private startOffset = 0;
  private total = 0;

  private readonly maxChars: number;

  constructor(maxChars = 200_000) {
    this.maxChars = maxChars;
  }

  append(raw: string): void {
    if (!raw) return;
    this.text += raw;
    this.total += raw.length;
    if (this.text.length > this.maxChars) {
      const drop = this.text.length - this.maxChars;
      this.text = this.text.slice(drop);
      this.startOffset += drop;
    }
  }

  read(since: number): { raw: string; rawNext: number; rawTruncated: boolean } {
    const wanted = Math.max(0, Math.floor(since));
    const from = Math.max(wanted, this.startOffset);
    return {
      raw: this.text.slice(from - this.startOffset),
      rawNext: this.total,
      rawTruncated: wanted < this.startOffset,
    };
  }
}

export type WindowAttentionReason = AttentionReason;

export interface WindowAttentionState {
  needsAttention: true;
  reason: WindowAttentionReason;
  message: string;
  at: number;
}

export function attentionMessage(reason: WindowAttentionReason): string {
  switch (reason) {
    case "login":
      return "The tool is asking you to sign in. Sign in yourself in this window.";
    case "confirm":
      return "The tool is asking you to confirm something. Answer it in this window.";
    case "error":
      return "Something printed an error. Read the output and decide what to do.";
    case "done":
      return "The last command finished. Your turn.";
    case "idle":
      return "No new output for 30 seconds after your last line. It may be waiting for you.";
  }
}

/**
 * Raises attention from new output only. Nothing runs on a timer: the output
 * route calls check() when the owner's UI polls. The shell prompt counts as
 * "done" only after the owner has typed, idle fires once per quiet period,
 * and each reason has a cooldown.
 */
export class WindowAttention {
  private pending = "";
  private typed = false;
  private lastOutputAt: number | null = null;
  private idleFired = false;
  private current: WindowAttentionState | null = null;
  private lastFired = new Map<WindowAttentionReason, number>();

  /** The owner sent a line. That clears the badge and arms "done". */
  ownerTyped(): void {
    this.typed = true;
    this.current = null;
    this.pending = "";
    this.idleFired = false;
  }

  observe(plainText: string, at: number): void {
    if (!plainText) return;
    this.lastOutputAt = at;
    this.idleFired = false;
    // Output resumed, so an idle badge no longer applies. Other badges stay until the owner answers.
    if (this.current?.reason === "idle") this.current = null;
    this.pending = `${this.pending}${plainText}`.slice(-MAX_PENDING);
  }

  check(now: number): { attention: WindowAttentionState | null } {
    if (this.pending) {
      const text = this.pending;
      this.pending = "";
      const result = classifyOutput(text.slice(-2000), 0);
      if (result.needsAttention && result.reason && (result.reason !== "done" || this.typed)) {
        this.fire(result.reason, now);
      }
    }
    if (this.typed && this.lastOutputAt !== null && now - this.lastOutputAt >= IDLE_MS && !this.idleFired) {
      this.idleFired = true;
      this.fire("idle", now);
    }
    return { attention: this.current };
  }

  private fire(reason: WindowAttentionReason, now: number): void {
    const last = this.lastFired.get(reason);
    // Idle has its own once-per-quiet-period guard, so it skips the cooldown.
    if (reason !== "idle" && last !== undefined && now - last < COOLDOWN_MS) return;
    this.lastFired.set(reason, now);
    this.current = { needsAttention: true, reason, message: attentionMessage(reason), at: now };
  }
}
