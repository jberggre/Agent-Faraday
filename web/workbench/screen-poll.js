/* How the Screen panel decides between "stop" and "try again".
 *
 * The control service answers a capture without a live grant with HTTP 403 and
 * `error.code: "no_grant"`; the loopback host answers HTTP 502 when the control
 * socket is not there at all (a restart, a crash, a stopped service). The first
 * can never succeed, so the panel stops and says so. The second is a transport
 * interruption: the grant is untouched, so the panel keeps its state and tries
 * again on a ladder.
 */

export const SCREEN_POLL_MS = 3000;
export const SCREEN_RETRY_MS = Object.freeze([1000, 2000, 4000, 8000, 15000]);

/** True when the control refused the capture because no grant covers it. */
export function isCaptureRefusal(error) {
  if (!error) return false;
  if (Number(error.status) === 403) return true;
  return String(error.code || "") === "no_grant";
}

/** The wait before retry number `attempt` (0-based), capped at the last step. */
export function retryDelay(attempt) {
  const index = Number.isFinite(Number(attempt)) ? Math.max(0, Math.trunc(Number(attempt))) : 0;
  return SCREEN_RETRY_MS[Math.min(index, SCREEN_RETRY_MS.length - 1)];
}

/** The one-line reason shown while the panel is retrying. */
export function transportMessage(error) {
  const detail = String(error?.message || "").trim();
  return detail || "the control service did not answer";
}
