// Collects facts for the scan. Everything here is read-only, local and short: names, dates, counts and titles,
// never file contents. A source that fails gives no facts and never stops the others.
import { execFile } from "node:child_process";
import { existsSync, statSync } from "node:fs";
import { statfs } from "node:fs/promises";
import { sep } from "node:path";
import { promisify } from "node:util";
import { runCommand } from "@faraday/sys";
import type { RunRecord, SessionRecord, Workspace } from "@faraday/protocol";
import { daysBetween, upcomingHolidays } from "./holidays.ts";
import type { Observation, SourceId } from "./types.ts";

const run = promisify(execFile);
const UNIT_PROPS = "Id,ActiveState,Description,NRestarts,ExecStart,FragmentPath,DropInPaths,UnitFileState,TriggeredBy,Result,ExecMainStatus,ExecMainStartTimestamp";
const DAY = 86_400;
/** systemd's message id for "a unit failed to start". */
const UNIT_FAILED = "be02cf6855d2428ba40df7e9d022f03d";

export type Exec = (file: string, args: string[]) => Promise<string>;

/** Git in a project folder. A command can write the repository's own settings, and some of them name programs git then
 *  runs, so it is shut in like the model's commands. Without a working sandbox it does not run. */
async function projectGitRead(folder: string, args: string[]): Promise<string> {
  const command = ["git", ...args].map((arg) => `'${arg.replaceAll("'", "'\\''")}'`).join(" ");
  const result = await runCommand({ workspaceRoot: folder, command, timeoutMs: 15_000, network: false, env: { LC_ALL: "C", GIT_OPTIONAL_LOCKS: "0" } });
  return result.exitCode === 0 ? result.stdout : "";
}

/** Output of a read-only command, or "" when it fails or takes too long. */
export const readCommand: Exec = async (file, args) => {
  try {
    if (file === "git" && args[0] === "-C") return await projectGitRead(args[1], args.slice(2));
    const { stdout } = await run(file, args, { timeout: 15_000, maxBuffer: 8 * 1024 * 1024, env: { ...process.env, LC_ALL: "C", GIT_OPTIONAL_LOCKS: "0" } });
    return stdout;
  } catch {
    return "";
  }
};

export interface SourceDeps {
  exec: Exec;
  now: Date;
  workspaces: Workspace[];
  sessions: SessionRecord[];
  runs: RunRecord[];
  expiredApprovals: number;
  /** Draft folders live here and are never scanned as projects. */
  dataDir: string;
}

const clip = (text: string, max: number) => {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > max ? `${flat.slice(0, max - 1)}…` : flat;
};

export function localDay(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function props(text: string): Record<string, string> {
  return Object.fromEntries(text.split("\n").filter((line) => line.includes("=")).map((line) => [line.slice(0, line.indexOf("=")), line.slice(line.indexOf("=") + 1)]));
}

/** systemd writes "Tue 2026-12-22 10:53:01 MST", in this computer's own time. NaN when it never ran. */
const unitTime = (text = "") => Date.parse(/\d{4}-\d\d-\d\d \d\d:\d\d:\d\d/.exec(text)?.[0] ?? "");

export async function computerFacts(deps: Pick<SourceDeps, "exec">): Promise<Observation[]> {
  const { exec } = deps;
  const out: Observation[] = [];
  const add = (key: string, text: string) => out.push({ key: `computer:${key}`, source: "computer", text });

  // Nights and mornings a scheduled or background job failed to start, from the last week of the log.
  const failures = new Map<string, Set<string>>();
  const lastFailure = new Map<string, number>();
  // Found by systemd's own message id: a text search over a week of log took half a minute here.
  for (const line of (await exec("journalctl", ["--user", "--since", "-7 days", "--no-pager", "-o", "short-iso", `MESSAGE_ID=${UNIT_FAILED}`])).split("\n")) {
    const match = /^((\d{4}-\d\d-\d\d)\S*).*Failed to start (\S+\.service)/.exec(line);
    if (!match) continue;
    failures.set(match[3], (failures.get(match[3]) ?? new Set()).add(match[2]));
    lastFailure.set(match[3], Math.max(lastFailure.get(match[3]) ?? 0, Date.parse(match[1]) || 0));
  }
  // Restart counts come from every service, because one that keeps crashing can look fine for a moment.
  const units = new Map<string, Record<string, string>>();
  for (const block of (await exec("systemctl", ["--user", "show", "*.service", "-p", UNIT_PROPS])).split(/\n\s*\n/)) {
    const info = props(block);
    if (info.Id) units.set(info.Id, info);
  }
  const names = new Set([...failures.keys(), ...[...units].filter(([, i]) => i.ActiveState === "failed" || Number(i.NRestarts) >= 10).map(([id]) => id)]);
  for (const unit of names) {
    const info = units.get(unit) ?? props(await exec("systemctl", ["--user", "show", unit, "-p", UNIT_PROPS]));
    if (!info.FragmentPath) continue;
    const program = /path=(\S+)/.exec(info.ExecStart ?? "")?.[1];
    const missing = Boolean(program?.startsWith("/") && !existsSync(program));
    // The count stays after a service is stopped, so it only means a crash loop while the service is on.
    const restarts = info.ActiveState === "inactive" ? 0 : Number(info.NRestarts) || 0;
    if (info.ActiveState === "inactive" && info.UnitFileState === "disabled" && !info.TriggeredBy) continue; // The owner switched it off.
    const worked = info.Result === "success" && info.ExecMainStatus === "0" && unitTime(info.ExecMainStartTimestamp) > (lastFailure.get(unit) ?? 0);
    if (worked && !missing && restarts < 10 && info.ActiveState !== "failed") continue;
    const days = [...(failures.get(unit) ?? [])].sort();
    const recent = days.length > 0 && Date.now() - Date.parse(`${days.at(-1)}T00:00:00`) < 2.5 * DAY * 1000;
    // An old failure of a job that is otherwise fine is not news.
    if (!missing && !recent && restarts < 10 && info.ActiveState !== "failed") continue;
    const what = restarts >= 10
      ? `keeps crashing and has restarted ${restarts} times since the computer started.`
      : days.length > 0
        ? `could not start on ${days.length} day(s) between ${days[0]} and ${days.at(-1)}.`
        : "has failed.";
    add(unit, `${info.TriggeredBy ? "Scheduled job" : "Background service"} ${unit} (${clip(info.Description ?? unit, 90)}) ${what}${missing ? ` Its program ${program} no longer exists.` : ""} Settings file: ${info.FragmentPath}.${(info.DropInPaths ?? "").split(" ").filter(Boolean).map((path) => ` Added settings file: ${path}.`).join("")}`);
  }

  try {
    const disk = await statfs("/");
    const used = Math.round((1 - disk.bavail / disk.blocks) * 100);
    if (used >= 85) add("disk", `The main disk is ${used}% full, with ${Math.round((disk.bavail * disk.bsize) / 1e9)} GB free.`);
  } catch {
    // Not available here.
  }
  if (existsSync("/run/reboot-required")) {
    const days = Math.floor((Date.now() - statSync("/run/reboot-required").mtimeMs) / (DAY * 1000));
    add("reboot", `Installed updates have been waiting ${days} day(s) for a restart.`);
  }
  return out;
}

export async function projectFacts(deps: Pick<SourceDeps, "exec" | "workspaces" | "now" | "dataDir">): Promise<Observation[]> {
  const out: Observation[] = [];
  for (const ws of deps.workspaces.filter((w) => w.isGit && !w.path.startsWith(deps.dataDir + sep) && existsSync(w.path)).slice(0, 12)) {
    const git = (args: string[]) => deps.exec("git", ["-C", ws.path, "-c", "core.fsmonitor=false", ...args]);
    const log = (await git(["log", "-40", "--format=%ct|%s"])).trim().split("\n").filter(Boolean);
    if (log.length === 0) continue;
    const age = Math.floor((deps.now.getTime() / 1000 - Number(log[0].split("|")[0])) / DAY);
    const changed = (await git(["status", "--porcelain"])).split("\n").filter(Boolean).length;
    const remote = (await git(["remote"])).trim() !== "";
    const add = (key: string, text: string, done?: Observation["done"]) => out.push({ key: `project:${ws.path}:${key}`, source: "projects", text, project: ws.path, ...(done ? { done } : {}) });
    add("recent", `Project ${ws.name} (${ws.path}): last saved change ${age} day(s) ago. Recent changes: ${log.slice(0, 5).map((l) => clip(l.slice(l.indexOf("|") + 1), 80)).join("; ")}.`, log.map((l) => ({ at: Number(l.split("|")[0]), text: clip(l.slice(l.indexOf("|") + 1), 160) })));
    if (changed > 0) add("unsaved", `Project ${ws.name} has ${changed} changed file(s) that are not committed.`);
    if (!remote) add("no-remote", `Project ${ws.name} has no online copy set up, so its history exists only on this computer.`);
  }
  return out;
}

export function historyFacts(deps: Pick<SourceDeps, "sessions" | "runs" | "expiredApprovals" | "now" | "workspaces" | "dataDir">): Observation[] {
  const out: Observation[] = [];
  const since = deps.now.getTime() / 1000 - 14 * DAY;
  const drafts = new Set(deps.workspaces.filter((w) => w.path.startsWith(deps.dataDir + sep)).map((w) => w.id));
  for (const session of deps.sessions.filter((s) => s.updatedAt >= since && s.lastMessage && !drafts.has(s.workspaceId)).slice(0, 10)) {
    const last = deps.runs.filter((r) => r.sessionId === session.id).sort((a, b) => b.startedAt - a.startedAt)[0];
    if (!last) continue;
    const ws = deps.workspaces.find((w) => w.id === session.workspaceId);
    const day = localDay(new Date(last.startedAt * 1000));
    const state = last.status === "failed" ? `It failed: ${clip(last.error ?? "no reason recorded", 140)}` : `Faraday answered in ${last.mode} mode: ${clip(session.lastMessage ?? "", 220)}`;
    out.push({ key: `history:${session.id}`, source: "history", text: `On ${day}${ws ? ` in ${ws.name}` : ""} the owner asked: "${clip(last.prompt, 320)}" ${state}`, project: ws?.isGit ? ws.path : undefined, at: last.startedAt, ...(last.status === "done" && last.mode === "build" ? { done: [{ at: last.startedAt, text: `Faraday worked on "${clip(last.prompt, 160)}" and answered: ${clip(session.lastMessage ?? "", 160)}` }] } : {}) });
  }
  if (deps.expiredApprovals > 0) out.push({ key: "history:expired-approvals", source: "history", text: `${deps.expiredApprovals} approval request(s) from Faraday expired before the owner answered.` });
  return out;
}

export function dateFacts(now: Date): Observation[] {
  const today = localDay(now);
  return upcomingHolidays(today, 100).map((h) => ({ key: `date:${h.slug}:${h.date.slice(0, 4)}`, source: "dates", text: `${h.name} is on ${h.date}, ${daysBetween(today, h.date)} days away.` }));
}

/** Facts from every source that is on. Saved facts are added by the caller, because they describe the owner, not a situation. */
export async function collectFacts(deps: SourceDeps, off: ReadonlySet<SourceId>): Promise<Observation[]> {
  const jobs: Array<[SourceId, () => Observation[] | Promise<Observation[]>]> = [
    ["computer", () => computerFacts(deps)],
    ["projects", () => projectFacts(deps)],
    ["history", () => historyFacts(deps)],
    ["dates", () => dateFacts(deps.now)],
  ];
  const out: Observation[] = [];
  for (const [id, collect] of jobs) {
    if (off.has(id)) continue;
    try {
      out.push(...(await collect()));
    } catch {
      // One unreadable source must not hide the rest.
    }
  }
  return out;
}
