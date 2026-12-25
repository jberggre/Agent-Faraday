// Reads a chunk of terminal output and decides whether the owner must look at it.

export type AttentionReason = "login" | "confirm" | "error" | "done" | "idle";

export interface AttentionResult {
  needsAttention: boolean;
  reason: AttentionReason | null;
}

/**
 * Strips ANSI escape codes first, then checks in this order: login, confirm,
 * error, done, idle. idle means no pattern matched and idleMs >= 30000.
 */
export function classifyOutput(chunk: string, idleMs: number): AttentionResult {
  // Strip ANSI escape codes
  const stripped = chunk.replace(/\x1b\[[0-9;]*m/g, "");

  // Check login patterns
  if (/please log in/i.test(stripped) || /visit https:\/\//i.test(stripped)) {
    return { needsAttention: true, reason: "login" };
  }

  // Check confirm patterns
  if (
    /do you trust/i.test(stripped) ||
    /\(y\/n\)/i.test(stripped) ||
    /\[Y\/n\]/i.test(stripped) ||
    /press enter/i.test(stripped)
  ) {
    return { needsAttention: true, reason: "confirm" };
  }

  // Check error patterns
  if (/error:/i.test(stripped) || /traceback/i.test(stripped)) {
    return { needsAttention: true, reason: "error" };
  }

  // Check done pattern: shell prompt returning after output
  if (/\$\s*$/.test(stripped)) {
    return { needsAttention: true, reason: "done" };
  }

  // Check idle
  if (idleMs >= 30000) {
    return { needsAttention: true, reason: "idle" };
  }

  return { needsAttention: false, reason: null };
}