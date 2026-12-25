// Per-session grant state machine. Pure: every time comes in as an ISO string.
// A grant is active from start until its expiry, or until it is stopped.

export type GrantState = "active" | "expired" | "stopped";

export type Grant = {
  id: string;
  windowId: string;
  startedAt: string;
  expiresAt: string;
  state: GrantState;
};

export const DEFAULT_GRANT_MINUTES = 5;
export const MIN_GRANT_MINUTES = 1;
export const MAX_GRANT_MINUTES = 30;

function parseIso(value: string, label: string): number {
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) throw new RangeError(`${label} is not an ISO time: ${value}`);
  return ms;
}

function clampMinutes(minutes: number): number {
  if (!Number.isFinite(minutes)) return DEFAULT_GRANT_MINUTES;
  return Math.min(MAX_GRANT_MINUTES, Math.max(MIN_GRANT_MINUTES, Math.floor(minutes)));
}

/** Starts an active grant on one window. Minutes are clamped to 1 to 30; a non-number means 5. */
export function startGrant(windowId: string, minutes: number, now: string): Grant {
  const startMs = parseIso(now, "now");
  const startedAt = new Date(startMs).toISOString();
  const expiresAt = new Date(startMs + clampMinutes(minutes) * 60_000).toISOString();
  return { id: `grant:${windowId}:${startedAt}`, windowId, startedAt, expiresAt, state: "active" };
}

/** Moves an active grant to expired once `now` reaches its expiry. Other states are unchanged. */
export function tick(g: Grant, now: string): Grant {
  if (g.state !== "active") return g;
  if (parseIso(now, "now") >= parseIso(g.expiresAt, "expiresAt")) {
    return { ...g, state: "expired" };
  }
  return g;
}

/** Stops a grant. Calling it again returns the same grant. */
export function stop(g: Grant): Grant {
  if (g.state === "stopped") return g;
  return { ...g, state: "stopped" };
}
