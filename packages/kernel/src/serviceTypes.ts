import { readFileSync, statSync } from "node:fs";
import type { BrowserOptions } from "./webBrowser/session.ts";
import type { FaradayEvent, JobSchedule, RunRecord, SkillRecord } from "@faraday/protocol";
import { nowUnix } from "@faraday/protocol";
import type { BackgroundHandle } from "@faraday/sys";
import type { McpSpawn } from "./mcpManager.ts";

export interface ServiceOptions {
  dataDir: string;
  seedSample?: boolean; /** A new owner's default folder. Left out, the sample project is the first workspace. */ workDir?: string;
  startScheduler?: boolean;
  /** Only the daemon, at startup, may close out runs and approvals left open by a previous process. CLI commands run beside a live daemon. */
  recoverInterrupted?: boolean;
  /** Starts an MCP server in the sandbox. The daemon supplies it; tests inject a fake. */
  mcpSpawn?: McpSpawn;
  /** How the browser starts. Tests use it to run headless against local test sites. */
  browser?: Partial<Omit<BrowserOptions, "dataDir" | "blockedPorts">>;
}

export interface Waiter {
  resolve: (approved: boolean) => void;
  timer: NodeJS.Timeout;
}

export interface QuestionWaiter {
  resolve: (answer: string) => void;
  timer: NodeJS.Timeout;
}

export interface BackgroundProcess {
  handle: BackgroundHandle;
  command: string;
  sessionId: string;
  workspaceId: string;
  runId: string;
}

export interface TurnHandle {
  runId: string;
  sessionId: string;
}

export interface TurnResult {
  runId: string;
  sessionId: string;
  status: RunRecord["status"];
  text: string;
  error?: string;
}

export type EventListener = (event: FaradayEvent) => void;

export function isDir(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

export function plainTextFromHtml(html: string): string {
  return html
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/\s+/g, " ")
    .trim();
}

export function readMaybe(path: string): string | null {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return null;
  }
}

export function scheduleNext(schedule: JobSchedule, from: number): number | undefined {
  if (schedule.kind === "once") return schedule.at > from ? schedule.at : undefined;
  if (schedule.kind === "every") {
    const minutes = Math.max(1, Math.floor(schedule.minutes));
    return from + minutes * 60;
  }
  if (schedule.kind === "hourly") {
    const d = new Date((from + 1) * 1000);
    d.setMinutes(0, 0, 0);
    d.setHours(d.getHours() + 1);
    return Math.floor(d.getTime() / 1000);
  }
  if (schedule.kind === "daily") {
    const match = /^(\d{1,2}):(\d{2})$/.exec(schedule.time);
    if (!match) return from + 24 * 3600;
    const hour = Math.min(23, Math.max(0, Number(match[1])));
    const minute = Math.min(59, Math.max(0, Number(match[2])));
    const d = new Date((from + 1) * 1000);
    const target = new Date(d.getFullYear(), d.getMonth(), d.getDate(), hour, minute, 0, 0);
    if (target.getTime() / 1000 <= from) target.setDate(target.getDate() + 1);
    return Math.floor(target.getTime() / 1000);
  }
  if (schedule.kind === "weekly") {
    const [hour, minute] = schedule.time.split(":").map(Number);
    const start = new Date((from + 1) * 1000);
    for (let ahead = 0; ahead <= 7; ahead++) {
      const target = new Date(start.getFullYear(), start.getMonth(), start.getDate() + ahead, hour || 0, minute || 0);
      if (schedule.days.includes(target.getDay()) && target.getTime() / 1000 > from) return Math.floor(target.getTime() / 1000);
    }
  }
  return undefined;
}

export function parseSchedule(input: unknown, fallbackNow = nowUnix()): JobSchedule {
  if (typeof input !== "object" || input === null) return { kind: "hourly" };
  const raw = input as Record<string, unknown>;
  if (raw.kind === "once") {
    const at = typeof raw.at === "number" ? raw.at : fallbackNow + 3600;
    return { kind: "once", at };
  }
  if (raw.kind === "every") {
    const minutes = typeof raw.minutes === "number" ? Math.max(1, Math.min(10080, raw.minutes)) : 60;
    return { kind: "every", minutes };
  }
  if (raw.kind === "daily") {
    return { kind: "daily", time: typeof raw.time === "string" ? raw.time : "09:00" };
  }
  if (raw.kind === "weekly") {
    const days = Array.isArray(raw.days) ? raw.days.filter((day): day is number => Number.isInteger(day) && day >= 0 && day <= 6) : [];
    return { kind: "weekly", days: days.length ? days : [1], time: typeof raw.time === "string" ? raw.time : "09:00" };
  }
  return { kind: "hourly" };
}

export const BUILTIN_SKILLS: Array<{ name: string; description: string; body: string; status: SkillRecord["status"] }> = [
  {
    name: "plan-first",
    description: "Read before acting; state a short plan, then make the smallest change.",
    body: "# Plan first\n\n1. Read the relevant files.\n2. State the cause and the smallest change.\n3. Make the change. Run a named check.\n4. Show the diff and the check result.\n",
    status: "active",
  },
  {
    name: "verify-change",
    description: "End every build turn with a check and show whether it passed.",
    body: "# Verify a change\n\nRun the project check. A check that did not run is reported as not run, never as passed. Read a failure and fix the cause.\n",
    status: "tested",
  },
  {
    name: "code-review",
    description: "Read only, find concrete risks, and cite the file and line.",
    body: "# Code review\n\nRead the diff and the files it touches. Report only concrete defects, with file and line. Do not edit or run commands in review state.\n",
    status: "active",
  },
];

// JSON with object keys sorted, so the same arguments always produce the same text.
export function stableJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${stableJson(record[key])}`).join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}

// Tools that only read the workspace. A build run that makes many of these in a row without writing is stuck looking.
export const READ_ONLY_TOOLS = new Set(["fs_read", "fs_read_range", "fs_outline", "fs_search", "fs_list", "git_status", "git_diff", "git_log", "memory_search"]);

/** Binds a module function to its context, so a service namespace can expose it without the ctx argument. */
export function bindCtx<C, A extends unknown[], R>(ctx: C, fn: (ctx: C, ...args: A) => R): (...args: A) => R {
  return (...args: A) => fn(ctx, ...args);
}
