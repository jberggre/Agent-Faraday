// Lifecycle of one virtual desktop: Xvfb, then the private D-Bus, then the local viewer.
// Processes start through an injected Spawner, so tests use fakes and never open a display.
// The spec comes from buildSessionSpec; this file only sequences it and owns the cookie file.

import { randomBytes } from "node:crypto";
import { chmod, mkdir, rm, writeFile } from "node:fs/promises";
import { hostname as systemHostname } from "node:os";
import { join } from "node:path";
import { buildSessionSpec, type SessionSpec } from "./sessionSpec.ts";

export type SpawnedProcess = {
  pid: number;
  kill(): void;
  onExit(cb: () => void): void;
  /** Set by the spawner on the dbus child only: the private bus address it reports. */
  busAddress?: string;
};

/** A real spawner may be async: it waits for the bus address or the X socket before it returns. */
export type Spawner = (argv: string[], env: Record<string, string>) => SpawnedProcess | Promise<SpawnedProcess>;

export type DesktopSessionDeps = {
  spawn: Spawner;
  dataDir: string;
  now: () => string;
  /** Defaults to 99. Display 1 is refused by buildSessionSpec. */
  display?: number;
  /** Host name written into the Xauthority record. Defaults to the machine's name. */
  hostname?: () => string;
};

type State = "idle" | "running" | "stopped";

const DEFAULT_DISPLAY = 99;
const FAMILY_LOCAL = 256;
const COOKIE_NAME = "MIT-MAGIC-COOKIE-1";

/** One Xauthority record (libXau layout, big-endian lengths) with a fresh random cookie. */
export function xauthRecord(host: string, display: number): Buffer {
  const fields = [Buffer.from(host), Buffer.from(String(display)), Buffer.from(COOKIE_NAME), randomBytes(16)];
  const family = Buffer.alloc(2);
  family.writeUInt16BE(FAMILY_LOCAL);
  const parts: Buffer[] = [family];
  for (const field of fields) {
    const len = Buffer.alloc(2);
    len.writeUInt16BE(field.length);
    parts.push(len, field);
  }
  return Buffer.concat(parts);
}

async function writeAuthCookie(path: string, record: Buffer): Promise<void> {
  await writeFile(path, record, { mode: 0o600 });
  await chmod(path, 0o600);
}

export class DesktopSession {
  private readonly deps: DesktopSessionDeps;
  private readonly display: number;
  private readonly hostname: () => string;
  private readonly children: SpawnedProcess[] = [];
  private state: State = "idle";
  private spec: SessionSpec | null = null;
  private viewerSocket = "";
  private env: Record<string, string> = {};

  constructor(deps: DesktopSessionDeps) {
    this.deps = deps;
    this.display = deps.display ?? DEFAULT_DISPLAY;
    this.hostname = deps.hostname ?? systemHostname;
  }

  /** Starts Xvfb, the private bus and the viewer. A second call while running changes nothing. */
  async start(): Promise<{ display: string }> {
    const displayName = `:${this.display}`;
    if (this.state === "running") return { display: displayName };

    const desktopDir = join(this.deps.dataDir, "desktop");
    const spec = buildSessionSpec({
      dataDir: this.deps.dataDir,
      display: this.display,
      viewerSocket: join(desktopDir, "viewer.sock"),
    });
    this.spec = spec;
    this.viewerSocket = join(desktopDir, "viewer.sock");
    this.env = { ...spec.env };
    this.state = "running";

    try {
      await mkdir(desktopDir, { recursive: true, mode: 0o700 });
      await writeAuthCookie(spec.authFile, xauthRecord(this.hostname(), this.display));
      await this.launch(spec.xvfb, this.env);
      const bus = await this.launch(spec.dbus, this.env);
      if (!bus.busAddress) throw new Error("dbus-daemon did not report a bus address");
      this.env = { ...this.env, DBUS_SESSION_BUS_ADDRESS: bus.busAddress };
      await this.launch(spec.viewer, this.env);
      return { display: displayName };
    } catch (error) {
      await this.stop();
      throw error;
    }
  }

  /** Kills every child (viewer first), then removes the cookie and the socket. Safe to call twice. */
  async stop(): Promise<void> {
    if (this.state !== "running") return;
    this.state = "stopped";
    for (const child of [...this.children].reverse()) {
      try {
        child.kill();
      } catch {
        // A child that is already gone must not stop the others from being killed.
      }
    }
    this.children.length = 0;
    if (this.spec) {
      await rm(this.spec.authFile, { force: true });
    }
    await rm(this.viewerSocket, { force: true });
  }

  isRunning(): boolean {
    return this.state === "running";
  }

  private async launch(argv: string[], env: Record<string, string>): Promise<SpawnedProcess> {
    const child = await this.deps.spawn(argv, env);
    // Stop was pressed while this child was starting: it must not outlive the session.
    if (this.state !== "running") {
      child.kill();
      throw new Error("the desktop session was stopped while it was starting");
    }
    this.children.push(child);
    // A child that exits on its own takes the whole session down. Kills from stop() also
    // report an exit, and by then the state is "stopped", so this does nothing.
    child.onExit(() => {
      if (this.state === "running") void this.stop();
    });
    return child;
  }
}
