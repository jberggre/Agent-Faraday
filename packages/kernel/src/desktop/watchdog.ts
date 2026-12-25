// Desktop watchdog: a small process of its own that kills the virtual desktop's process groups when
// the grant deadline passes, when the daemon that started it dies, when the stop file appears, or on
// SIGTERM, SIGINT or SIGHUP. It runs in its own session, so a hung or killed daemon cannot stop it.
// It uses node: modules only, so it can run as `node watchdog.ts '<json>'` with nothing else loaded.
// Kill order per group: SIGTERM, a short grace, then SIGKILL. Afterwards it removes the X socket and
// lock for its display only if the lock names a pid it killed. Display :1 is never touched.

import { existsSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { pathToFileURL } from "node:url";

export type WatchdogConfig = {
  pidsFile: string;
  deadline: string;
  parentPid: number;
  stopFile: string;
  display: number;
  pollMs?: number;
  graceMs?: number;
};

const REAL_DESKTOP_DISPLAY = 1;

/** Why the children must die now, or null to keep waiting. A deadline that does not parse means kill. */
export function killDecision(s: { now: string; deadline: string; parentAlive: boolean; stopRequested: boolean }): string | null {
  if (s.stopRequested) return "stop requested";
  if (!s.parentAlive) return "the daemon is gone";
  const deadline = Date.parse(s.deadline);
  if (Number.isNaN(deadline) || Date.parse(s.now) >= deadline) return "deadline passed";
  return null;
}

/** Process groups that may be killed: whole numbers above 1, never this process. */
export function validPgids(values: unknown[], self: number): number[] {
  return values.filter((v): v is number => typeof v === "number" && Number.isInteger(v) && v > 1 && v !== self);
}

/** Fields of /proc/<pid>/stat after the command name: state is [0], process group is [2]. */
function statFields(pid: string | number): string[] | null {
  try {
    const text = readFileSync(`/proc/${pid}/stat`, "utf8");
    return text.slice(text.lastIndexOf(")") + 2).split(" ");
  } catch {
    return null;
  }
}

/** A pid that exists and is not a zombie. A zombie is dead; only its parent can reap it. */
export function alive(pid: number): boolean {
  const fields = statFields(pid);
  return fields !== null && fields[0] !== "Z";
}

/** True while any live (not zombie) process is still in the group. */
export function groupAlive(pgid: number): boolean {
  let entries: string[];
  try {
    entries = readdirSync("/proc");
  } catch {
    return false;
  }
  for (const entry of entries) {
    if (!/^\d+$/.test(entry)) continue;
    const fields = statFields(entry);
    if (fields && fields[0] !== "Z" && Number(fields[2]) === pgid) return true;
  }
  return false;
}

function signalGroup(pgid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(-pgid, signal);
  } catch {
    // The group is already gone.
  }
}

function readPgids(file: string): number[] {
  try {
    const parsed: unknown = JSON.parse(readFileSync(file, "utf8"));
    return Array.isArray(parsed) ? validPgids(parsed, process.pid) : [];
  } catch {
    return [];
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Removes the X socket and lock of a display, only when the lock names one of the killed pids. */
export function cleanDisplay(display: number, killed: number[]): void {
  if (!Number.isInteger(display) || display === REAL_DESKTOP_DISPLAY || display < 0) return;
  const lock = `/tmp/.X${display}-lock`;
  let owner = Number.NaN;
  try {
    owner = Number(readFileSync(lock, "utf8").trim());
  } catch {
    return;
  }
  if (!killed.includes(owner) || alive(owner)) return;
  rmSync(`/tmp/.X11-unix/X${display}`, { force: true });
  rmSync(lock, { force: true });
}

export async function killAll(pgids: number[], graceMs: number, display: number): Promise<void> {
  for (const pgid of pgids) signalGroup(pgid, "SIGTERM");
  const until = Date.now() + graceMs;
  while (Date.now() < until && pgids.some(groupAlive)) await sleep(50);
  for (const pgid of pgids) if (groupAlive(pgid)) signalGroup(pgid, "SIGKILL");
  await sleep(100);
  cleanDisplay(display, pgids);
}

export async function runWatchdog(config: WatchdogConfig): Promise<string> {
  const pollMs = config.pollMs ?? 500;
  const graceMs = config.graceMs ?? 1500;
  let signalled: string | null = null;
  for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"] as const) {
    process.on(signal, () => {
      signalled = `${signal} received`;
    });
  }
  let seen: number[] = [];
  for (;;) {
    const current = readPgids(config.pidsFile);
    for (const pgid of current) if (!seen.includes(pgid)) seen = [...seen, pgid];
    const reason =
      signalled ??
      killDecision({
        now: new Date().toISOString(),
        deadline: config.deadline,
        parentAlive: alive(config.parentPid),
        stopRequested: existsSync(config.stopFile),
      });
    if (reason) {
      await killAll(seen, graceMs, config.display);
      rmSync(config.stopFile, { force: true });
      return reason;
    }
    // Every child the session started is gone already: tidy up and leave.
    if (seen.length > 0 && !seen.some(groupAlive)) {
      cleanDisplay(config.display, seen);
      return "children already gone";
    }
    await sleep(pollMs);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const config = JSON.parse(process.argv[2] ?? "{}") as WatchdogConfig;
  if (config.display === REAL_DESKTOP_DISPLAY) process.exit(2);
  void runWatchdog(config).then(() => process.exit(0));
}
