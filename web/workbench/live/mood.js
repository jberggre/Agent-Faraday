export const PRIORITY = Object.freeze([
  "alert",
  "concerned",
  "speaking",
  "working",
  "thinking",
  "listening",
  "pleased",
  "idle",
  "sleeping",
]);
export const MOOD_NAMES = PRIORITY;
export const STALE_MS = 30_000;
export const TRANSIENT_MS = Object.freeze({ pleased: 4_000, concerned: 8_000 });

const LEGACY = Object.freeze({
  coding: "working",
  verifying_code: "working",
  print_complete: "pleased",
  thermal_alert: "alert",
});

export class MoodBoard {
  constructor(clock = () => performance.now()) {
    this.clock = clock;
    this.sourcesByName = new Map();
  }

  report(source, mood, at = this.clock()) {
    const normalized = LEGACY[mood] || mood;
    if (!PRIORITY.includes(normalized)) return;
    this.sourcesByName.set(String(source), { mood: normalized, at: Number(at) });
  }

  /** The source is still doing what it last reported. A mood that ends by itself is left to end. */
  touch(source, at = this.clock()) {
    const held = this.sourcesByName.get(String(source));
    if (held && !(held.mood in TRANSIENT_MS)) held.at = Number(at);
  }

  sources() {
    return Object.fromEntries([...this.sourcesByName].map(([key, value]) => [key, { ...value }]));
  }

  current() {
    const now = this.clock();
    const moods = [];
    for (const [source, value] of this.sourcesByName) {
      if (now - value.at > STALE_MS) {
        this.sourcesByName.delete(source);
        continue;
      }
      const age = now - value.at;
      moods.push(age > (TRANSIENT_MS[value.mood] ?? STALE_MS) ? "idle" : value.mood);
    }
    return moods.length ? moods.reduce((best, mood) => PRIORITY.indexOf(mood) < PRIORITY.indexOf(best) ? mood : best) : "idle";
  }
}

export function moodForEvent(event = {}) {
  const kind = String(event?.kind || "");
  const data = event?.data && typeof event.data === "object" ? event.data : {};
  if (kind === "run.started" || kind === "run.thinking") return "thinking";
  if (kind === "run.delta") return "speaking";
  if (kind === "run.tool" || kind === "run.handoff") return "working";
  if (kind === "run.approval" && String(data.status || "pending") === "pending") return "listening";
  if (kind === "run.done") return "pleased";
  if (kind === "run.failed") return "concerned";
  if (kind === "run.cancelled") return "idle";
  return "";
}

export function caption(event = {}) {
  const kind = String(event?.kind || "");
  const data = event?.data && typeof event.data === "object" ? event.data : {};
  if (kind === "run.started" || kind === "run.thinking") return "Faraday is thinking.";
  if (kind === "run.delta") return "Faraday is speaking.";
  if (kind === "run.tool") {
    const tool = String(data.tool || "");
    const target = String(data.target || data.arguments?.path || data.arguments?.file || "");
    if (target && /^(fs_read|read_file|fs_view_image|fs_list|fs_search|grep|glob)$/.test(tool)) return `Reading ${target}`;
    if (target && /^(fs_write|fs_patch|fs_edit|fs_multi_edit)$/.test(tool)) return `Changing ${target}`;
    if (target) return `Working on ${target}`;
    if (/^(shell_run|proc_start|test_run)$/.test(tool)) return "Running a command.";
    return "Faraday is working.";
  }
  if (kind === "run.handoff") return data.state === "started" ? "Working with another agent." : "Faraday is working.";
  if (kind === "run.approval" && String(data.status || "pending") === "pending") return "Waiting for your answer.";
  if (kind === "run.done") return "Faraday is done.";
  if (kind === "run.failed") return "Faraday could not finish.";
  if (kind === "run.cancelled") return "The run has stopped.";
  return "Faraday is working.";
}

/** true while another agent has the work, false once it ends, null when the event says nothing. */
export function isDelegating(event = {}) {
  if (event?.kind === "run.handoff") return event.data?.state === "started";
  return /^run\.(done|failed|cancelled)$/.test(String(event?.kind || "")) ? false : null;
}

/** A short feeling about what just happened, as one of the art's phases, or "". */
export function expressionForEvent(event = {}) {
  const tool = String(event?.data?.tool || "");
  if (event?.kind === "run.tool" && /^(web_search|web_fetch|session_search)$/.test(tool)) return "wonder";
  if (event?.kind === "run.steer") return "affection";
  if (event?.kind === "run.approval") {
    const status = String(event.data?.status || "");
    if (status === "approved" || status === "answered") return "affection";
    if (status === "denied" || status === "expired") return "melancholy";
  }
  return "";
}
