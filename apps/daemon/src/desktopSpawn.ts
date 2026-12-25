// Real process starters for the virtual desktop, like mcpSpawn.ts for MCP servers.
// Every child gets exactly the environment it is handed (Node's `env` option replaces the whole
// environment, the same as `env -i`), runs in its own process group, and is checked first:
// display :1 in any spelling, the owner's bus or runtime folder, or any variable outside the clean
// list is refused before anything starts. The viewer (x11vnc) is held back in stage 1: see below.
import { spawn, type ChildProcess } from "node:child_process";
import { trackStarted } from "@faraday/sys";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { alive, groupAlive, type SpawnedProcess, type Spawner, type WatchdogLauncher, type WatchdogOptions } from "@faraday/kernel";

const WATCHDOG = fileURLToPath(new URL("../../../packages/kernel/src/desktop/watchdog.ts", import.meta.url));
const CLEAN_KEYS = new Set(["DISPLAY", "XAUTHORITY", "HOME", "PATH", "DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS"]);
const DISPLAY_FORM = /^[\w.-]*:(\d+)(?:\.\d+)?$/;
const START_TIMEOUT_MS = 5000;
const KILL_GRACE_MS = 1500;

/** Why a launch is refused, or null when it may go ahead. Pure. */
export function checkLaunch(argv: string[], env: Record<string, string>): string | null {
  for (const [key, value] of Object.entries(env)) {
    if (value.includes("/run/user/")) return `${key} points at the owner's session bus or runtime folder; refused`;
  }
  for (const key of Object.keys(env)) {
    if (!CLEAN_KEYS.has(key)) return `${key} is not in the clean desktop environment; refused`;
  }
  if (env.DISPLAY !== undefined) {
    const match = DISPLAY_FORM.exec(env.DISPLAY);
    if (!match) return `DISPLAY ${env.DISPLAY} is not a display name; refused`;
    if (Number(match[1]) === 1) return "display :1 is the owner's real desktop and is refused";
  }
  for (const arg of argv) {
    const match = DISPLAY_FORM.exec(arg);
    if (match && Number(match[1]) === 1) return "display :1 is the owner's real desktop and is refused";
  }
  return null;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function wrap(child: ChildProcess, busAddress?: string): SpawnedProcess {
  const pid = child.pid ?? -1;
  return {
    pid,
    busAddress,
    kill() {
      if (pid <= 1) return;
      try {
        process.kill(-pid, "SIGTERM");
      } catch {
        return;
      }
      const timer = setTimeout(() => {
        if (groupAlive(pid)) {
          try {
            process.kill(-pid, "SIGKILL");
          } catch {
            // Already gone.
          }
        }
      }, KILL_GRACE_MS);
      timer.unref();
    },
    onExit(cb) {
      if (child.exitCode !== null || child.signalCode !== null) cb();
      else child.once("exit", () => cb());
    },
  };
}

/** Resolves with the first stdout line (the private bus address), or rejects on exit or timeout. */
function firstLine(child: ChildProcess): Promise<string> {
  return new Promise((resolve, reject) => {
    let buffer = "";
    const timer = setTimeout(() => reject(new Error("the private bus did not report its address")), START_TIMEOUT_MS);
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => {
      buffer += chunk;
      const end = buffer.indexOf("\n");
      if (end >= 0) {
        clearTimeout(timer);
        resolve(buffer.slice(0, end).trim());
      }
    });
    child.once("exit", () => {
      clearTimeout(timer);
      reject(new Error("the private bus exited before reporting its address"));
    });
  });
}

/** In use: the X socket exists, or the lock names a live process. A lock left by a dead server is
 *  stale, and Xvfb replaces it itself, as X servers do. */
export function displayInUse(display: number): boolean {
  if (existsSync(`/tmp/.X11-unix/X${display}`)) return true;
  try {
    const owner = Number(readFileSync(`/tmp/.X${display}-lock`, "utf8").trim());
    return !Number.isInteger(owner) || owner <= 1 || alive(owner);
  } catch {
    return false;
  }
}

async function startXvfb(argv: string[], env: Record<string, string>): Promise<SpawnedProcess> {
  const display = Number(DISPLAY_FORM.exec(argv[1] ?? "")?.[1] ?? Number.NaN);
  if (!Number.isInteger(display)) throw new Error("Xvfb needs a display name as its first argument");
  const socket = `/tmp/.X11-unix/X${display}`;
  if (displayInUse(display)) {
    throw new Error(`display :${display} is already in use by another program; refusing to share it`);
  }
  const child = spawn(argv[0], argv.slice(1), { env, stdio: "ignore", detached: true });
  child.once("close", trackStarted(child.pid));
  const proc = wrap(child);
  const until = Date.now() + START_TIMEOUT_MS;
  while (!existsSync(socket)) {
    if (child.exitCode !== null || child.signalCode !== null) throw new Error("Xvfb exited while starting");
    if (Date.now() > until) {
      proc.kill();
      throw new Error("Xvfb did not open its display in time");
    }
    await sleep(50);
  }
  return proc;
}

/** The real spawner. Refuses first; never inherits the daemon's environment. */
export const realDesktopSpawn: Spawner = async (argv, env) => {
  const refusal = checkLaunch(argv, env);
  if (refusal) throw new Error(refusal);
  // Held back in stage 1. The x11vnc build here needs a patched libvncserver for -unixsock, and the
  // session spec has no "-rfbport 0", so a real x11vnc would also listen on a local TCP port with no
  // password. The owner decides the viewer transport before it is started. Inert child: no pid.
  if (argv[0] === "x11vnc") return { pid: -1, kill() {}, onExit() {} };
  if (argv[0] === "Xvfb") return startXvfb(argv, env);
  if (argv[0] === "dbus-daemon") {
    const child = spawn(argv[0], argv.slice(1), { env, stdio: ["ignore", "pipe", "ignore"], detached: true });
    child.once("close", trackStarted(child.pid));
    try {
      return wrap(child, await firstLine(child));
    } catch (error) {
      wrap(child).kill();
      throw error;
    }
  }
  const child = spawn(argv[0], argv.slice(1), { env, stdio: "ignore", detached: true });
  child.once("close", trackStarted(child.pid));
  return wrap(child);
};

/** Starts the watchdog in its own session, unreferenced, and records its pid and stop file (0600). */
export const launchWatchdog: WatchdogLauncher = (opts: WatchdogOptions) => {
  if (opts.display === 1) throw new Error("display :1 is the owner's real desktop and is refused");
  const child = spawn(process.execPath, ["--disable-warning=ExperimentalWarning", WATCHDOG, JSON.stringify(opts)], {
    env: { PATH: "/usr/bin:/bin" },
    stdio: "ignore",
    detached: true,
  });
  child.unref();
  const pid = child.pid ?? -1;
  writeFileSync(join(dirname(opts.pidsFile), "watchdog.json"), JSON.stringify({ pid, stopFile: opts.stopFile, pidsFile: opts.pidsFile }), { mode: 0o600 });
  return {
    pid,
    stop() {
      if (pid <= 1) return;
      try {
        process.kill(pid, "SIGTERM");
      } catch {
        // Already gone.
      }
    },
  };
};

const TEST_REFUSAL = "real desktop processes are refused in tests; inject a spawner and a watchdog launcher";

/** Used when the daemon runs under node --test without injected fakes: nothing real may start. */
export const refusingSpawn: Spawner = () => {
  throw new Error(TEST_REFUSAL);
};

export const refusingWatchdog: WatchdogLauncher = () => {
  throw new Error(TEST_REFUSAL);
};
