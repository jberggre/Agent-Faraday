// The real computer behind the link button: finding the programs, running the vendor's installer, asking whether
// someone is signed in, and opening the window they sign in through.

import { spawn } from "node:child_process";
import { accessSync, constants, lstatSync, mkdtempSync, readdirSync, rmSync, statSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { delimiter, isAbsolute, join } from "node:path";
import { redactSignIn } from "./redact.ts";
import { runExec, trackStarted } from "@faraday/sys";
import { helperProgram, helperRefusal, helperSandbox, safeHelperEnv } from "../orchestrator.ts";
import { getHelperAdapter } from "../helperRegistry.ts";
import { LINKABLE, type LinkHost, type LinkId } from "./link.ts";
import { closeSignInWindow, signInCommand, signInWindowState, terminalArgv } from "./terminal.ts";

const INSTALL_LIMIT_MS = 5 * 60_000;
/** The installer gets these and nothing else of Faraday's environment, so never its key. */
const INSTALL_ENV = ["HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "TERM", "SHELL", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"];

/** A relative entry would mean "whatever the current folder holds", so it is never searched. */
const absolutePath = (): string[] => (process.env.PATH ?? "").split(delimiter).filter((dir) => isAbsolute(dir));

function onPath(name: string): string | null {
  const preferred = helperProgram(name);
  if (preferred !== name) return preferred;
  for (const dir of absolutePath()) {
    const file = join(dir, name);
    try {
      accessSync(file, constants.X_OK);
      if (statSync(file).isFile()) return file;
    } catch {
      // next
    }
  }
  return null;
}

/** Where both installers put the program. */
const vendorFolder = (): string => join(homedir(), ".local", "bin");

/** A service started by the desktop may not look in the installers' folder, so it is added last: nothing already on PATH
 *  is replaced. helperProgram is what prefers a program installed there, for claude and agy alone. */
export function includeVendorFolder(): void {
  const folder = vendorFolder();
  const dirs = (process.env.PATH ?? "").split(delimiter).filter(Boolean);
  if (!dirs.includes(folder)) process.env.PATH = [...dirs, folder].join(delimiter);
}

function occupied(path: string): boolean {
  try {
    lstatSync(path);
    return true;
  } catch {
    return false;
  }
}

/** How long a terminal may take to start the program in its window. */
const WINDOW_START_MS = 20_000;

/** When Antigravity last wrote its sign-in file, or 0. Only the date is looked at: the file is never opened. */
function antigravitySignInWritten(): number {
  const folder = join(homedir(), ".gemini", "antigravity-cli");
  try {
    return Math.max(0, ...readdirSync(folder).filter((name) => name.startsWith("antigravity-oauth-token")).map((name) => statSync(join(folder, name)).mtimeMs));
  } catch {
    return 0;
  }
}

export type ComputerLinkParts = Pick<LinkHost, "check" | "proven" | "lastNote"> & { dataDir: string };

export function computerLinkHost(parts: ComputerLinkParts): LinkHost {
  const windows = new Map<LinkId, { folder: string; at: number }>();
  return {
    check: parts.check,
    proven: parts.proven,
    lastNote: parts.lastNote,
    refusal: (id) => helperRefusal(id, LINKABLE[id].name),
    find: (id) => onPath(id),
    target: (id) => ({ path: join(vendorFolder(), id), exists: occupied(join(vendorFolder(), id)) }),
    closeSignIn: (id) => {
      const window = windows.get(id);
      return window ? closeSignInWindow(window.folder) : false;
    },
    signInWindow: (id) => {
      const window = windows.get(id);
      if (!window) return "open";
      return signInWindowState(window.folder) ?? (Date.now() - window.at < WINDOW_START_MS ? "open" : "closed");
    },
    signInSaved: (id) => {
      const window = windows.get(id);
      const written = id === "agy" && window ? antigravitySignInWritten() : 0;
      // File times can lag the clock by a little.
      return window && written > window.at - 1000 ? written : 0;
    },
    async install(id: LinkId, signal: AbortSignal) {
      const env: NodeJS.ProcessEnv = {};
      for (const key of INSTALL_ENV) if (process.env[key] !== undefined) env[key] = process.env[key];
      env.PATH = absolutePath().join(delimiter);
      const result = await runExec({ file: "/bin/bash", args: ["-o", "pipefail", "-c", LINKABLE[id].install], cwd: homedir(), env, timeoutMs: INSTALL_LIMIT_MS, signal });
      includeVendorFolder();
      const output = redactSignIn(`${result.stdout}\n${result.stderr}`.trim()).slice(-1500);
      return { ok: result.exitCode === 0 && !result.timedOut, output: result.timedOut ? `${output}\nStopped after 5 minutes.` : output };
    },
    async signedIn(id, signal) {
      // Antigravity has no command that answers this, so only a whole check can tell.
      const adapter = getHelperAdapter(id);
      if (id !== "claude" || !adapter || !onPath(adapter.command)) return null;
      const folder = mkdtempSync(join(tmpdir(), "faraday-signed-in-"));
      try {
        // Shut in like every run of it. Only yes or no is read: the answer also names the account, which is dropped.
        const result = await runExec({ file: helperProgram(adapter.command), args: ["auth", "status"], cwd: folder, env: safeHelperEnv(adapter), sandbox: helperSandbox(folder, adapter.command, parts.dataDir, id), timeoutMs: 15_000, signal });
        if (/"loggedIn"\s*:\s*false/.test(result.stdout)) return false;
        return result.exitCode === 0 && /"loggedIn"\s*:\s*true/.test(result.stdout) ? true : null;
      } finally {
        rmSync(folder, { recursive: true, force: true });
      }
    },
    async openSignIn(id) {
      const binary = onPath(id);
      if (!binary) return false;
      const folder = mkdtempSync(join(tmpdir(), "faraday-sign-in-"));
      windows.set(id, { folder, at: Date.now() });
      const argv = terminalArgv(onPath, process.env, process.platform, signInCommand(id, binary, process.env, folder));
      if (!argv) return false;
      const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("FARADAY_")));
      return new Promise<boolean>((resolve) => {
        const child = spawn(argv[0], argv.slice(1), { env, stdio: "ignore", detached: true });
        child.once("error", () => resolve(false));
        child.once("spawn", () => {
          child.once("close", trackStarted(child.pid));
          child.unref();
          resolve(true);
        });
      });
    },
    pause: (ms, signal) =>
      new Promise<void>((resolve) => {
        const done = () => {
          clearTimeout(timer);
          signal.removeEventListener("abort", done);
          resolve();
        };
        const timer = setTimeout(done, ms);
        signal.addEventListener("abort", done, { once: true });
      }),
    now: () => Date.now(),
  };
}
