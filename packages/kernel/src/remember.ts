// "Remember that...", "remind me..." and "every Monday..." from a chat: the tools, the times, the word-by-word
// memory search and what happens when a reminder is due. Everything these tools make is asked about first (see
// KEEPS_AFTER_CHAT in policy.ts) and can be deleted in the app.

import type { Action, Fact, JobRecord, JobSchedule } from "@faraday/protocol";
import { clampText, nowUnix } from "@faraday/protocol";
import type { ToolContext, ToolDefinition } from "./tools.ts";

/** Tools whose result outlives the chat. */
export const KEEPS_AFTER_CHAT: ReadonlySet<string> = new Set(["memory_add", "remind", "schedule_task"]);

// Characters that show nothing or move the cursor: controls, direction marks and "tag" letters, which a model can
// still read. The two joiners stay, because some languages and emoji need them.
const UNSEEN = /(?![\u200C\u200D])[\p{Cc}\p{Cf}\u{E0000}-\u{E0FFF}\u115F\u1160\u3164\uFFA0]/gu;

/** The text that is kept, as one visible run: what the approval card shows is all there is, with nothing pushed out of sight. */
export function kept(value: unknown): string {
  if (typeof value !== "string") return "";
  return value.replace(/[\s\u0085]+/g, " ").replace(UNSEEN, "").replace(/ {2,}/g, " ").trim();
}

export interface NewSchedule {
  kind: "reminder" | "task";
  text: string;
  schedule: JobSchedule;
}

const DAYS = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"];
const MIN_EVERY = 5;

function clock(value: unknown): string | null {
  if (value === undefined || value === null || value === "") return null;
  const match = /^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$/i.exec(String(value));
  let hour = match ? Number(match[1]) : NaN;
  const minute = match ? Number(match[2] ?? 0) : NaN;
  const half = match?.[3]?.toLowerCase();
  if (half) hour = hour >= 1 && hour <= 12 ? (hour % 12) + (half === "pm" ? 12 : 0) : NaN;
  if (!(hour <= 23 && minute <= 59)) throw new Error('"at" must be a time such as "09:00" or "17:30".');
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

const weekday = (word: string): number => DAYS.findIndex((day) => word === day || word === `${day}s` || word === day.slice(0, 3));

/** The date a "day" argument names, at midnight local time. Faraday knows today's date, so the model need not. */
function dayOf(word: string, now: Date, time: string): Date {
  const date = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (word === "today") return date;
  if (word === "tomorrow") {
    date.setDate(date.getDate() + 1);
    return date;
  }
  const wanted = weekday(word.replace(/^(next|every)\s+/, ""));
  if (wanted >= 0) {
    let ahead = (wanted - now.getDay() + 7) % 7;
    if (ahead === 0 && atTime(date, time) <= now.getTime()) ahead = 7;
    date.setDate(date.getDate() + ahead);
    return date;
  }
  const match = /^(?:(\d{4})-)?(\d{1,2})-(\d{1,2})$/.exec(word);
  if (match) {
    const month = Number(match[2]) - 1;
    const found = new Date(match[1] ? Number(match[1]) : now.getFullYear(), month, Number(match[3]));
    if (!match[1] && atTime(found, time) <= now.getTime()) found.setFullYear(found.getFullYear() + 1);
    if (found.getMonth() === month) return found;
  }
  throw new Error('"day" must be today, tomorrow, a weekday such as "monday", or a date such as "2027-03-05".');
}

function atTime(date: Date, time: string): number {
  const [hour, minute] = time.split(":").map(Number);
  return new Date(date.getFullYear(), date.getMonth(), date.getDate(), hour, minute).getTime();
}

/** Turns what the model sent into a schedule, or throws a message the model can act on. */
export function scheduleFrom(args: Record<string, unknown>, now = new Date()): JobSchedule {
  const repeat = String(args.repeat ?? "").trim().toLowerCase();
  const day = String(args.day ?? "").trim().toLowerCase();
  const time = clock(args.at);
  const minutes = args.in_minutes === undefined || args.in_minutes === "" ? null : Number(args.in_minutes);
  if (repeat && !["once", "never", "none", "hourly", "daily", "weekdays", "weekly"].includes(repeat)) {
    const every = /^every (\d+) (minute|hour)s?$/.exec(repeat);
    if (!every) throw new Error('"repeat" must be hourly, daily, weekdays, weekly or "every 30 minutes".');
    return { kind: "every", minutes: Math.max(MIN_EVERY, Math.min(10080, Number(every[1]) * (every[2] === "hour" ? 60 : 1))) };
  }
  if (repeat === "hourly") return { kind: "hourly" };
  if (repeat === "daily") return { kind: "daily", time: time ?? "09:00" };
  if (repeat === "weekdays") return { kind: "weekly", days: [1, 2, 3, 4, 5], time: time ?? "09:00" };
  if (repeat === "weekly") {
    const named = weekday(day.replace(/^(next|every)\s+/, ""));
    const on = named >= 0 ? named : dayOf(day || "today", now, time ?? "09:00").getDay();
    return { kind: "weekly", days: [on], time: time ?? "09:00" };
  }
  if (minutes !== null) {
    if (!Number.isFinite(minutes) || minutes < 1 || minutes > 527_040) throw new Error('"in_minutes" must be a number of minutes, 1 or more.');
    return { kind: "once", at: Math.floor(now.getTime() / 1000) + Math.round(minutes * 60) };
  }
  if (!time && !day) throw new Error('Say when: give "at", "day" or "in_minutes". If the owner did not say, ask them.');
  const at = time ?? "09:00";
  let when = atTime(day ? dayOf(day, now, at) : now, at);
  if (!day && when <= now.getTime()) {
    const next = new Date(when);
    next.setDate(next.getDate() + 1);
    when = next.getTime();
  }
  if (when <= now.getTime()) throw new Error("That time has already passed. Ask the owner which time they mean.");
  return { kind: "once", at: Math.floor(when / 1000) };
}

/** The schedule in words, for the approval card and the model's confirmation. */
export function describeSchedule(schedule: JobSchedule): string {
  if (schedule.kind === "once") return `once, ${new Date(schedule.at * 1000).toLocaleString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" })}`;
  if (schedule.kind === "every") return `every ${schedule.minutes} minutes`;
  if (schedule.kind === "hourly") return "every hour";
  if (schedule.kind === "daily") return `every day at ${schedule.time}`;
  const names = schedule.days.join() === "1,2,3,4,5" ? "weekday" : schedule.days.map((day) => DAYS[day][0].toUpperCase() + DAYS[day].slice(1)).join(", ");
  return `every ${names} at ${schedule.time}`;
}

const card = (tool: string, summary: string, body: string): Action => ({
  kind: "write",
  tool,
  summary,
  preview: { kind: "text", body },
  effects: { onlyOnce: true },
  dataClasses: [],
  reversible: true,
  risk: "low",
  ownerAct: false,
});

const WHEN = {
  at: { type: "string" },
  day: { type: "string" },
  in_minutes: { type: "integer" },
  repeat: { type: "string" },
};

function scheduleTool(name: "remind" | "schedule_task", description: string): ToolDefinition {
  const kind = name === "remind" ? "reminder" : "task";
  // The card and the job use the same time, however long the owner takes to say yes.
  const resolved = new WeakMap<object, NewSchedule>();
  const read = (args: Record<string, unknown>): NewSchedule => {
    const text = kept(args.text);
    if (!text) throw new Error('"text" is required.');
    if (text.length > 2000) throw new Error('"text" is limited to 2,000 characters.');
    return { kind, text, schedule: scheduleFrom(args) };
  };
  return {
    name,
    description,
    parameters: { type: "object", required: ["text"], properties: { text: { type: "string" }, ...WHEN } },
    sideEffect: "external",
    action(args, ctx) {
      const made = read(args);
      resolved.set(args, made);
      const when = describeSchedule(made.schedule);
      const runs = kind === "task" ? `\n${ctx.callbacks.describeTaskRun?.() ?? ""}` : "";
      return card(
        name,
        `${kind === "task" ? "Set up a task" : "Set a reminder"} (${when}): ${clampText(made.text, 100)}`,
        `When: ${when}\n${kind === "task" ? "Task" : "Reminder"}: ${made.text}${runs}\n\nYou can delete it on the Automate page.`,
      );
    },
    async run(args, ctx: ToolContext) {
      const made = resolved.get(args) ?? read(args);
      if (!ctx.callbacks.addSchedule) return { ok: false, output: "Reminders cannot be set up from here." };
      return { ok: true, output: ctx.callbacks.addSchedule(made) };
    },
  };
}

export function rememberTools(memoryDescriptions: { search: string; add: string }): ToolDefinition[] {
  return [
    {
      name: "memory_search",
      description: memoryDescriptions.search,
      parameters: { type: "object", required: ["query"], properties: { query: { type: "string" } } },
      sideEffect: "none",
      action(args) {
        const query = typeof args.query === "string" ? args.query : "";
        return { ...card("memory_search", `Search memory for "${query}"`, query), kind: "read", effects: {} };
      },
      async run(args, ctx) {
        return { ok: true, output: ctx.callbacks.searchMemory(String(args.query ?? "")) };
      },
    },
    {
      name: "memory_add",
      description: memoryDescriptions.add,
      parameters: { type: "object", required: ["text"], properties: { text: { type: "string" } } },
      sideEffect: "external",
      action(args, ctx) {
        const text = kept(args.text);
        if (!text) throw new Error('"text" is required.');
        const who = ctx.callbacks.factStaysLocal?.() ? "Only models on this computer will be given it." : "This chat uses an online model, so online models may be given it.";
        return card("memory_add", `Remember: ${clampText(text, 120)}`, `${text}\n\n${who} You can delete it, or change who gets it, on the Library page.`);
      },
      async run(args, ctx) {
        return { ok: true, output: ctx.callbacks.addMemory(kept(args.text)) };
      },
    },
    scheduleTool("remind", 'Remind the owner later. text, and when: at "HH:MM", day (today, tomorrow, monday, YYYY-MM-DD) or in_minutes. repeat: daily, weekdays, weekly.'),
    scheduleTool("schedule_task", "Have Faraday do a task later or regularly. text is the task. Same time fields as remind."),
  ];
}

const COMMON_WORDS = new Set("the and for with that this what when where how who why are was were is my me our your you i a an of to in on at it its do does did can could would should please about from have has had be been will tell know remember".split(" "));

export function searchWords(query: string): string[] {
  const words = query.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
  return [...new Set(words.filter((word) => word.length > 1 && !COMMON_WORDS.has(word)).map((word) => (word.length > 3 ? word.replace(/s$/, "") : word)))];
}

/** Facts that share words with the question, the most shared first. A whole-word start counts, so "print" finds "printer". */
export function rankFacts(facts: Fact[], query: string, limit = 8, minimum = 1): Fact[] {
  const words = searchWords(query);
  if (words.length === 0) return [];
  return facts
    .map((fact) => {
      const have = `${fact.text} ${fact.source}`.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
      return { fact, score: words.filter((word) => have.some((other) => other.startsWith(word))).length };
    })
    .filter((entry) => entry.score >= Math.min(minimum, words.length))
    .sort((a, b) => b.score - a.score || b.fact.createdAt - a.fact.createdAt)
    .slice(0, limit)
    .map((entry) => entry.fact);
}

/** Called for every reminder that comes due. The one place to add a desktop notice: register with
 *  service.onReminder(). Until then the app shows due reminders from the job's "due" status. */
export type ReminderListener = (reminder: JobRecord) => void;

export function fireReminder(
  ctx: { store: { updateJob: (id: string, patch: Partial<JobRecord>) => unknown }; audit: (kind: string, summary: string, options?: { data?: Record<string, unknown> }) => unknown; reminderListeners: ReadonlySet<ReminderListener> },
  job: JobRecord,
  nextRunAt: number | undefined,
): void {
  const patch: Partial<JobRecord> = { lastRunAt: nowUnix(), lastStatus: "due", nextRunAt, enabled: job.schedule.kind === "once" ? false : job.enabled };
  ctx.store.updateJob(job.id, patch);
  ctx.audit("reminder.due", `Reminder due: ${job.title}`, { data: { jobId: job.id } });
  for (const listener of ctx.reminderListeners) {
    try {
      listener({ ...job, ...patch });
    } catch {
      // A notice that fails must not stop the reminder showing in the app.
    }
  }
}

/** Older facts that match the request, sent with the request itself. The newest ones stay at the start,
 *  which must read the same from turn to turn or a local model reads everything again. */
export function relatedFacts(older: Fact[], prompt: string): string {
  const found = rankFacts(older, prompt, 4, 2);
  return found.length === 0 ? "" : `Older things the owner asked you to remember that may matter here:\n${found.map((fact) => `- ${fact.text}`).join("\n")}`;
}
