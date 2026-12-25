// One virtual desktop per daemon: the session, its grant, the viewer mode and the watchdog.
// Stage 1 only: start, stop, status and the view-only or takeover switch. Nothing here clicks or types.
// The watchdog starts before the first child, reads the child pids from a 0600 file as they appear,
// and kills them at the grant end even if the daemon hangs. Every time comes in as an ISO string.

import { randomBytes } from "node:crypto";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { checkWindow, STRIKE_WARNING, type WindowInfo } from "./blockCheck.ts";
import { DEFAULT_GRANT_MINUTES, MAX_GRANT_MINUTES, startGrant, stop as stopGrant, tick, type Grant } from "./grant.ts";
import { DesktopSession, type SpawnedProcess, type Spawner } from "./session.ts";
import { REAL_DESKTOP_DISPLAY } from "./sessionSpec.ts";

export type ViewerMode = "view-only" | "takeover";

export type WatchdogOptions = {
  pidsFile: string;
  deadline: string;
  parentPid: number;
  stopFile: string;
  display: number;
  pollMs?: number;
};

export type WatchdogHandle = { pid: number; stop(): void };
export type WatchdogLauncher = (opts: WatchdogOptions) => WatchdogHandle;

export type DesktopControlDeps = {
  dataDir: string;
  spawn: Spawner;
  launchWatchdog: WatchdogLauncher;
  audit: (kind: string, summary: string, data?: Record<string, unknown>) => void;
  display?: number;
};

export type DesktopState = {
  running: boolean;
  grant: Grant | null;
  viewer: ViewerMode;
  display: string | null;
  warning: string | null;
  grantWarning: string;
  defaultMinutes: number;
  maxMinutes: number;
};

export type StartResult = { ok: true; state: DesktopState } | { ok: false; status: number; error: string };

const DEFAULT_DISPLAY = 99;

export class DesktopControl {
  private readonly deps: DesktopControlDeps;
  private readonly display: number;
  private readonly desktopDir: string;
  private session: DesktopSession | null = null;
  private grant: Grant | null = null;
  private viewer: ViewerMode = "view-only";
  private warning: string | null = null;
  private watchdog: WatchdogHandle | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pids: number[] = [];
  private starting = false;
  /** Per start, so a watchdog from an earlier start never reads the next session's pids. */
  private runTag = "none";

  constructor(deps: DesktopControlDeps) {
    this.deps = deps;
    this.display = deps.display ?? DEFAULT_DISPLAY;
    this.desktopDir = join(deps.dataDir, "desktop");
  }

  get pidsFile(): string {
    return join(this.desktopDir, `watchdog-pids-${this.runTag}.json`);
  }

  get stopFile(): string {
    return join(this.desktopDir, `stop-${this.runTag}`);
  }

  /** Current state. Ends the session first if its grant ran out or one of its children exited. */
  async state(now: string): Promise<DesktopState> {
    await this.reconcile(now);
    return this.snapshot();
  }

  async start(opts: { minutes?: unknown; target?: WindowInfo }, now: string): Promise<StartResult> {
    if (this.display === REAL_DESKTOP_DISPLAY) {
      return { ok: false, status: 400, error: `display :${REAL_DESKTOP_DISPLAY} is the owner's real desktop and is refused` };
    }
    await this.reconcile(now);
    if (this.starting || this.session) return { ok: false, status: 409, error: "The virtual desktop is already running. Press Stop first." };
    let warning: string | null = null;
    if (opts.target) {
      const check = checkWindow(opts.target);
      if (check.blocked) return { ok: false, status: 403, error: `Refused: ${check.reason}.` };
      warning = check.extraWarning ?? null;
    }
    const minutes = typeof opts.minutes === "number" ? opts.minutes : DEFAULT_GRANT_MINUTES;
    const grant = startGrant("session", minutes, now);

    this.starting = true;
    this.runTag = randomBytes(4).toString("hex");
    this.grant = grant;
    this.viewer = "view-only";
    this.warning = warning;
    this.pids = [];
    mkdirSync(this.desktopDir, { recursive: true, mode: 0o700 });
    rmSync(this.stopFile, { force: true });
    this.writePids();
    const session = new DesktopSession({ dataDir: this.deps.dataDir, now: () => now, display: this.display, spawn: this.recordingSpawner() });
    this.session = session;
    try {
      this.watchdog = this.deps.launchWatchdog({
        pidsFile: this.pidsFile,
        deadline: grant.expiresAt,
        parentPid: process.pid,
        stopFile: this.stopFile,
        display: this.display,
      });
      this.armTimer(grant, now);
      await session.start();
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      // A start that was stopped from outside has already been cleaned up and audited.
      if (this.session === session) await this.end("stopped", `the desktop did not start: ${message}`);
      return { ok: false, status: 500, error: `The virtual desktop did not start: ${message}` };
    } finally {
      // A newer start owns the flag once this one was stopped from outside.
      if (this.session === session || this.session === null) this.starting = false;
    }
    this.deps.audit("desktop.start", `Virtual desktop started on :${this.display} until ${grant.expiresAt}`, { display: this.display, expiresAt: grant.expiresAt, warning });
    return { ok: true, state: this.snapshot() };
  }

  /** Stops everything. Safe to press twice, and safe while a start is still in progress. */
  async stop(reason: string): Promise<DesktopState> {
    if (this.session) await this.end("stopped", reason);
    return this.snapshot();
  }

  /** Switches the viewer between view-only and takeover. Only while running. */
  async takeover(now: string): Promise<{ ok: true; state: DesktopState } | { ok: false; status: number; error: string }> {
    await this.reconcile(now);
    if (!this.session || this.grant?.state !== "active") return { ok: false, status: 409, error: "The virtual desktop is not running." };
    this.viewer = this.viewer === "view-only" ? "takeover" : "view-only";
    this.deps.audit("desktop.takeover", this.viewer === "takeover" ? "Owner took over the virtual desktop viewer" : "Viewer back to view only", { viewer: this.viewer });
    return { ok: true, state: this.snapshot() };
  }

  private snapshot(): DesktopState {
    return {
      running: this.session !== null,
      grant: this.grant,
      viewer: this.viewer,
      display: this.session ? `:${this.display}` : null,
      warning: this.warning,
      grantWarning: STRIKE_WARNING,
      defaultMinutes: DEFAULT_GRANT_MINUTES,
      maxMinutes: MAX_GRANT_MINUTES,
    };
  }

  private async reconcile(now: string): Promise<void> {
    if (!this.session || !this.grant) return;
    const ticked = tick(this.grant, now);
    if (ticked.state === "expired") {
      this.grant = ticked;
      await this.end("expired", "the time limit ended");
    } else if (!this.starting && !this.session.isRunning()) {
      await this.end("stopped", "a desktop process exited");
    }
  }

  private async end(state: "stopped" | "expired", reason: string): Promise<void> {
    const session = this.session;
    if (!session) return;
    this.session = null;
    this.starting = false;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (this.grant && state === "stopped") this.grant = stopGrant(this.grant);
    this.viewer = "view-only";
    await session.stop();
    try {
      writeFileSync(this.stopFile, "stop\n", { mode: 0o600 });
    } catch {
      // The watchdog is also told directly below.
    }
    this.watchdog?.stop();
    this.watchdog = null;
    rmSync(this.pidsFile, { force: true });
    this.deps.audit("desktop.stop", `Virtual desktop stopped: ${reason}`, { reason, grant: this.grant?.state ?? null });
  }

  private armTimer(grant: Grant, now: string): void {
    const ms = Math.max(0, Date.parse(grant.expiresAt) - Date.parse(now));
    this.timer = setTimeout(() => {
      if (this.grant?.id === grant.id) {
        this.grant = { ...grant, state: "expired" };
        void this.end("expired", "the time limit ended");
      }
    }, ms);
    this.timer.unref?.();
  }

  /** Wraps the spawner so the watchdog learns each child's process group as soon as it exists. */
  private recordingSpawner(): Spawner {
    return async (argv, env): Promise<SpawnedProcess> => {
      const child = await this.deps.spawn(argv, env);
      if (Number.isInteger(child.pid) && child.pid > 1) {
        this.pids.push(child.pid);
        this.writePids();
      }
      return child;
    };
  }

  private writePids(): void {
    writeFileSync(this.pidsFile, JSON.stringify(this.pids), { mode: 0o600 });
  }
}
