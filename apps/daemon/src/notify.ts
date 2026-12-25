// Desktop notices for an owner whose page is closed: a waiting approval or question, a finished or failed job, a due
// reminder, a new suggestion or draft. The words are fixed here. Nothing from a chat, a file or a title ever goes into a notice.
import { spawn } from "node:child_process";
import type { FaradayService } from "@faraday/kernel";
import type { FaradayEvent } from "@faraday/protocol";

export const NOTICES = {
  approval: "Faraday is waiting for your approval.",
  question: "Faraday has a question for you.",
  done: "A job is finished.",
  failed: "A job did not finish.",
  reminder: "A reminder is due. Open Faraday to read it.",
  suggestion: "Faraday has a new suggestion on the Today page.",
  draft: "A draft is ready on the Today page.",
} as const;

export type Notice = keyof typeof NOTICES;

export interface NoticeOptions {
  /** Test seam. The default calls notify-send. */
  send?: (text: string) => void;
  /** An approval or question answered within this time needs no notice. */
  waitMs?: number;
  /** A turn shorter than this, that is not a scheduled job, was watched by its owner. */
  longRunSeconds?: number;
}

/** The same words are not repeated within this time. */
const QUIET_MS = 30_000;

/** Does nothing where there is no notify-send, or no desktop to show the notice on. */
function desktopSend(text: string): void {
  if (process.platform !== "linux") return;
  try {
    const child = spawn("notify-send", ["--app-name=Faraday", "Faraday", text], { stdio: "ignore", timeout: 5000 });
    child.on("error", () => {});
    child.unref();
  } catch {
    // A notice is best effort.
  }
}

interface Running {
  notice: (kind: Notice) => void;
}

const running = new WeakMap<FaradayService, Running>();

/** Sends one notice. Does nothing unless notices were started for this service, or the owner turned them off. */
export function notice(service: FaradayService, kind: Notice): void {
  running.get(service)?.notice(kind);
}

export function startNotices(service: FaradayService, options: NoticeOptions = {}): { stop: () => void } {
  const send = options.send ?? desktopSend;
  const waitMs = options.waitMs ?? 3000;
  const longRunSeconds = options.longRunSeconds ?? 60;
  const sentAt = new Map<Notice, number>();
  const timers = new Set<NodeJS.Timeout>();

  const say = (kind: Notice): void => {
    if (!service.config.config.harness.notifications) return;
    const now = Date.now();
    if (now - (sentAt.get(kind) ?? -QUIET_MS) < QUIET_MS) return;
    sentAt.set(kind, now);
    send(NOTICES[kind]);
  };

  const later = (check: () => void): void => {
    const timer = setTimeout(() => {
      timers.delete(timer);
      try {
        check();
      } catch {
        // The store may be closing.
      }
    }, waitMs);
    timer.unref();
    timers.add(timer);
  };

  const turnEnded = (event: FaradayEvent, kind: "done" | "failed"): void => {
    if (event.data.cancelled === true || event.data.status === "cancelled") return;
    const session = service.store.getSession(event.sessionId);
    // A draft has its own notice, and a mission or loop speaks when the whole of it ends.
    if (!session || session.title.startsWith("Draft: ")) return;
    if (service.store.listRunners(200).some((r) => r.sessionId === event.sessionId && !r.finishedAt)) return;
    const run = event.runId ? service.store.getRun(event.runId) : undefined;
    if (run?.status === "cancelled") return;
    const job = service.store.listJobs().some((j) => j.lastSessionId === event.sessionId);
    const took = run ? Math.floor(Date.now() / 1000) - run.startedAt : 0;
    if (job || took >= longRunSeconds) say(kind);
  };

  const unsubscribe = service.subscribe((event) => {
    if (event.type === "approval.requested") {
      const id = String(event.data.approvalId);
      later(() => {
        if (service.store.getApproval(id)?.status === "pending") say("approval");
      });
    } else if (event.type === "question.asked") {
      const id = (event.data.question as { id?: string } | undefined)?.id;
      if (id) {
        later(() => {
          if (service.store.getQuestion(id)?.status === "pending") say("question");
        });
      }
    } else if (event.type === "turn.finished") {
      turnEnded(event, "done");
    } else if (event.type === "turn.failed") {
      turnEnded(event, "failed");
    } else if (event.type === "runner.finished") {
      say("done");
    } else if (event.type === "runner.failed") {
      say("failed");
    }
  });
  // The reminder's own words may be private, so the notice only says that one is due.
  const unheard = service.onReminder(() => say("reminder"));
  running.set(service, { notice: say });

  return {
    stop: () => {
      unsubscribe();
      unheard();
      running.delete(service);
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
    },
  };
}
