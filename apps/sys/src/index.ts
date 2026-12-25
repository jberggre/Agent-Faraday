// faraday-sys: the only place that touches the operating system boundary.
// It wraps bubblewrap on Linux and reports honest proof results. When no
// sandbox proof passes, autonomous execution stays off.

import { spawn } from "node:child_process";
import { access, mkdtemp, rm, writeFile, readFile } from "node:fs/promises";
import { constants } from "node:fs";
import { homedir, tmpdir, platform, release, arch } from "node:os";
import { join, resolve } from "node:path";
import { confinedPrefix, isConfined } from "./confine.ts";
import { browserStorePaths, dataDirDenyPaths, dataDirs, denyMaskArgs, signInPlaces } from "./denyMask.ts";
import { NO_REACH, reachPrefix } from "./reachSandbox.ts";
import type { CommandReach } from "./reachSandbox.ts";
import { INSIDE_RELAY, INSIDE_SOCKET, RELAY_SCRIPT, startEgress } from "./egress.ts";
import { trackStarted } from "./keyGuard.ts";
import { openWayOut } from "./wayOut.ts";
export { BROWSER_CHECK_AGENT, mayHaveKey, trackStarted } from "./keyGuard.ts";
export { isPrivateAddress } from "./publicAddress.ts";
export { publicTarget } from "./egress.ts";

export { confineWorkspace, insideConfined, isConfined } from "./confine.ts";
export { DATA_DIR_DENY_NAMES, browserStorePaths, dataDirDenyPaths, dataDirs, denyMaskArgs, isSignInPath, namedSignIn, protectDataDir, signInPlaces } from "./denyMask.ts";
export { NO_REACH, outOfReach, readableFolders } from "./reachSandbox.ts";
export type { CommandReach } from "./reachSandbox.ts";

export interface SandboxProbe {
  backend: string;
  proven: boolean;
  detail: string;
  version?: string;
  checks: Array<{ id: string; ok: boolean; detail: string }>;
}

/** true: out through Faraday's way out (wayOut.ts). "shared" puts this computer's own network in the sandbox; only tests
 *  of the second lock use it. */
export type Network = boolean | "shared";

export interface CommandInput {
  workspaceRoot: string;
  command: string;
  timeoutMs?: number;
  sandboxed?: boolean;
  network?: Network;
  env?: Record<string, string>;
  onOutput?: (chunk: string) => void;
  /** What the command can see. Left out: the project only. */
  reach?: CommandReach;
}

export interface CommandResult {
  exitCode: number | null;
  stdout: string;
  stderr: string;
  timedOut: boolean;
  sandboxed: boolean;
  durationMs: number;
}

export interface ExecSandboxSpec {
  workspaceDir: string;
  rwBinds?: string[];
  roBinds?: string[];
  // Paths the helper must never read. Each existing one is masked after every bind.
  denyPaths?: string[];
  /** Build the view from nothing instead of from the whole disk, with no network but the way out in egress.ts.
   *  Used for online coding helpers. It does not run at all where the sandbox does not work. */
  closed?: { dataDir: string; egressSocket?: string };
}

export interface ExecInput {
  file: string;
  args: string[];
  cwd?: string;
  timeoutMs?: number;
  env?: NodeJS.ProcessEnv;
  sandbox?: ExecSandboxSpec;
  signal?: AbortSignal;
  onOutput?: (chunk: string) => void;
}

export interface ExecResult {
  exitCode: number | null;
  stdout: string;
  stderr: string;
  timedOut: boolean;
  durationMs: number;
  sandboxed: boolean;
}

function runProcess(
  file: string,
  args: string[],
  options: { cwd?: string; timeoutMs?: number; env?: NodeJS.ProcessEnv; onOutput?: (s: string) => void; signal?: AbortSignal },
): Promise<{ exitCode: number | null; stdout: string; stderr: string; timedOut: boolean }> {
  if (options.signal?.aborted) {
    return Promise.resolve({ exitCode: null, stdout: "", stderr: "", timedOut: false });
  }
  return new Promise((resolvePromise) => {
    const child = spawn(file, args, {
      cwd: options.cwd,
      env: options.env,
      stdio: ["ignore", "pipe", "pipe"],
      detached: true,
    });
    child.once("close", trackStarted(child.pid));
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    const killChild = () => {
      try {
        if (child.pid) process.kill(-child.pid, "SIGKILL");
      } catch {
        try {
          child.kill("SIGKILL");
        } catch {
          // already gone
        }
      }
    };
    const onAbort = () => {
      killChild();
    };
    const cleanup = () => {
      clearTimeout(timer);
      options.signal?.removeEventListener("abort", onAbort);
    };
    const timer = setTimeout(() => {
      timedOut = true;
      killChild();
    }, options.timeoutMs ?? 30_000);
    options.signal?.addEventListener("abort", onAbort, { once: true });
    child.stdout.on("data", (buf: Buffer) => {
      const text = buf.toString("utf8");
      stdout += text;
      options.onOutput?.(text);
      if (stdout.length > 400_000) stdout = stdout.slice(-400_000);
    });
    child.stderr.on("data", (buf: Buffer) => {
      const text = buf.toString("utf8");
      stderr += text;
      options.onOutput?.(text);
      if (stderr.length > 200_000) stderr = stderr.slice(-200_000);
    });
    child.on("error", (error) => {
      cleanup();
      resolvePromise({ exitCode: 127, stdout, stderr: `${stderr}${error.message}`, timedOut });
    });
    child.on("close", (code) => {
      cleanup();
      resolvePromise({ exitCode: code, stdout, stderr, timedOut });
    });
  });
}

async function canExecute(path: string): Promise<boolean> {
  try {
    await access(path, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

let cachedProbe: SandboxProbe | null = null;

export function bwrapAvailable(): boolean {
  for (const candidate of ["/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap"]) {
    try {
      if (requireExists(candidate)) return true;
    } catch {
      // try next
    }
  }
  return false;
}

function requireExists(path: string): boolean {
  try {
    // accessSync is enough for the probe selection; async proof follows.
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const fs = process.getBuiltinModule("node:fs") as typeof import("node:fs");
    return fs.existsSync(path);
  } catch {
    return false;
  }
}

/** What to do about a sandbox that is not proven, or null when nothing is needed or known. */
export function sandboxFix(probe: Pick<SandboxProbe, "backend" | "proven">): string | null {
  if (probe.proven) return null;
  if (probe.backend === "bwrap-missing") return "Install bubblewrap: sudo apt install bubblewrap (on Fedora: sudo dnf install bubblewrap).";
  if (probe.backend === "bubblewrap") return "Ubuntu 24.04 and later can block bubblewrap. In Faraday's folder, run: bash scripts/fix-sandbox.sh";
  return null;
}

export async function probeSandbox(fresh = false): Promise<SandboxProbe> {
  if (cachedProbe && !fresh) return cachedProbe;
  // Switches the sandbox off, to try what happens on a computer without one. It can only make Faraday stricter.
  if (process.env.FARADAY_SANDBOX_OFF === "1") return (cachedProbe = { backend: "off", proven: false, detail: "the sandbox was switched off with FARADAY_SANDBOX_OFF.", checks: [] });
  const checks: Array<{ id: string; ok: boolean; detail: string }> = [];
  const bwrap = "/usr/bin/bwrap";
  if (platform() !== "linux" || !(await canExecute(bwrap))) {
    cachedProbe = {
      backend: platform() === "linux" ? "bwrap-missing" : `none-${platform()}`,
      proven: false,
      detail:
        platform() === "linux"
          ? "bubblewrap is not installed; autonomous execution stays off."
          : `no sandbox backend is proven on ${platform()} yet; autonomous execution stays off.`,
      checks: [{ id: "binary", ok: false, detail: "bwrap executable not found" }],
    };
    return cachedProbe;
  }

  const work = await mkdtemp(join(tmpdir(), "faraday-proof-"));
  try {
    await writeFile(join(work, "canary.txt"), "inside", "utf8");
    const versionRun = await runProcess(bwrap, ["--version"], { timeoutMs: 5000 });
    const version = versionRun.stdout.trim() || versionRun.stderr.trim() || "unknown";
    checks.push({ id: "binary", ok: versionRun.exitCode === 0, detail: version });

    const proofScript = [
      "set -eu",
      "echo inside > proof.txt",
      "test \"$(cat proof.txt)\" = inside",
      "if touch /etc/faraday-proof-escape 2>/dev/null; then echo OUTSIDE_ALLOWED; else echo OUTSIDE_DENIED; fi",
      `if timeout 2 node -e "fetch('http://1.1.1.1').then(()=>process.exit(0)).catch(()=>process.exit(7))" >/dev/null 2>&1; then echo NETWORK_ALLOWED; else echo NETWORK_DENIED; fi`,
    ].join("; ");

    const proof = await runProcess(
      bwrap,
      [
        "--die-with-parent",
        "--unshare-net",
        "--unshare-pid",
        "--new-session",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--bind",
        work,
        work,
        "--chdir",
        work,
        "--",
        "/bin/sh",
        "-c",
        proofScript,
      ],
      { timeoutMs: 15_000 },
    );
    const combined = `${proof.stdout}\n${proof.stderr}`;
    const insideOk = combined.includes("OUTSIDE_DENIED") && proof.exitCode === 0;
    const netOk = combined.includes("NETWORK_DENIED");
    checks.push({
      id: "filesystem",
      ok: insideOk,
      detail: insideOk ? "write inside workspace works; write outside workspace is denied" : combined.trim().slice(0, 300),
    });
    checks.push({
      id: "network",
      ok: netOk,
      detail: netOk ? "network access is denied inside the sandbox" : combined.trim().slice(0, 300),
    });
    const proven = insideOk && netOk && proof.exitCode === 0;
    cachedProbe = {
      backend: "bubblewrap",
      proven,
      detail: proven
        ? `bubblewrap proof passed on ${platform()} ${release()} (${arch()})`
        : "bubblewrap is installed but its proof did not pass",
      version,
      checks,
    };
    return cachedProbe;
  } catch (error) {
    cachedProbe = {
      backend: "bubblewrap",
      proven: false,
      detail: `sandbox check failed: ${error instanceof Error ? error.message : String(error)}`,
      checks,
    };
    return cachedProbe;
  } finally {
    await rm(work, { recursive: true, force: true });
  }
}

// The only environment a spawned or run command inherits. Daemon secrets such as
// FARADAY_TOKEN or provider API keys in the parent process stay out. Callers add
// their own explicit variables on top.
export function minimalEnv(workspaceRoot: string, extra: Record<string, string> = {}): NodeJS.ProcessEnv {
  return {
    PATH: process.env.PATH ?? "/usr/local/bin:/usr/bin:/bin",
    HOME: process.env.HOME ?? workspaceRoot,
    LANG: process.env.LANG ?? "C.UTF-8",
    TERM: process.env.TERM ?? "xterm-256color",
    ...Object.fromEntries(["USER", "SHELL", "TMPDIR"].flatMap((k) => (process.env[k] ? [[k, process.env[k]]] : []))),
    ...extra,
  };
}

function defaultDataDir(): string {
  if (process.env.FARADAY_HOME) return process.env.FARADAY_HOME;
  const xdg = process.env.XDG_DATA_HOME;
  return xdg ? join(xdg, "faraday", "v2") : join(homedir(), ".local", "share", "faraday", "v2");
}

function sandboxPrefix(workspaceRoot: string, dataDir: string | undefined = defaultDataDir()): string[] {
  if (isConfined(workspaceRoot)) return confinedPrefix(workspaceRoot);
  const out = [
    "--die-with-parent",
    "--unshare-pid",
    "--new-session",
    "--ro-bind",
    "/",
    "/",
    "--dev",
    "/dev",
    "--proc",
    "/proc",
    "--tmpfs",
    "/tmp",
    "--bind",
    workspaceRoot,
    workspaceRoot,
  ];
  if (dataDir) out.push(...denyMaskArgs([dataDir, ...dataDirs()].flatMap(dataDirDenyPaths)));
  out.push("--chdir", workspaceRoot);
  return out;
}

export function sandboxArgs(workspaceRoot: string, command: string, network: boolean, dataDir?: string): string[] {
  const args = sandboxPrefix(workspaceRoot, dataDir);
  if (!network) args.push("--unshare-net");
  args.push("--", "/bin/sh", "-c", command);
  return args;
}

// The sandbox for commands a model wrote. sandboxArgs above shows the whole disk, so it is kept for the owner's own terminal.
export function commandArgs(workspaceRoot: string, command: string, network: boolean, reach: CommandReach = NO_REACH): string[] {
  // A draft's folder is shut in further: nothing but that folder and what was listed for it.
  if (isConfined(workspaceRoot)) return [...confinedPrefix(workspaceRoot), "--", "/bin/sh", "-c", command];
  const dataDir = defaultDataDir();
  return [...reachPrefix({ root: workspaceRoot, dataDir, dataDirSecrets: [...dataDirDenyPaths(dataDir), ...signInPlaces()], network, reach }), "--", "/bin/sh", "-c", command];
}

// Same confinement as sandboxArgs, but the program and its arguments go to bubblewrap as an argv
// list: nothing is handed to a shell, so no quoting is needed.
export function sandboxExecArgs(workspaceRoot: string, file: string, args: string[], network: boolean, dataDir?: string): string[] {
  const out = sandboxPrefix(workspaceRoot, dataDir);
  if (!network) out.push("--unshare-net");
  out.push("--", file, ...args);
  return out;
}

// The last proof result, synchronously. Null until probeSandbox has run once in this process.
export function cachedSandboxProbe(): SandboxProbe | null {
  return cachedProbe;
}

export function helperSandboxArgs(file: string, args: string[], sandbox: ExecSandboxSpec): string[] {
  // Shut in: the view starts empty, so nothing of the owner's exists inside but the copy and what is bound below.
  const closed = sandbox.closed;
  const out = closed
    ? reachPrefix({ root: sandbox.workspaceDir, dataDir: closed.dataDir, dataDirSecrets: [...dataDirDenyPaths(closed.dataDir), ...browserStorePaths()], network: false, reach: NO_REACH })
    : [
    "--die-with-parent",
    "--unshare-pid",
    "--new-session",
    "--ro-bind",
    "/",
    "/",
    "--dev",
    "/dev",
    "--proc",
    "/proc",
    "--tmpfs",
    "/tmp",
    "--bind",
    sandbox.workspaceDir,
    sandbox.workspaceDir,
  ];
  for (const path of sandbox.rwBinds ?? []) out.push("--bind", path, path);
  for (const path of sandbox.roBinds ?? []) out.push("--ro-bind", path, path);
  out.push(...denyMaskArgs(sandbox.denyPaths ?? []));
  if (!closed) out.push("--chdir", sandbox.workspaceDir);
  if (closed?.egressSocket) {
    // Its own empty network, plus a small relay to the outbound proxy. Without the socket there is no network at all.
    out.push("--ro-bind", closed.egressSocket, INSIDE_SOCKET, "--ro-bind", RELAY_SCRIPT, INSIDE_RELAY, "--", process.execPath, INSIDE_RELAY, INSIDE_SOCKET, file, ...args);
  } else {
    out.push("--", file, ...args);
  }
  return out;
}

// Execute a helper process. When a sandbox spec is given and bubblewrap is
// available and proven, the process runs in bubblewrap: read-only root, the
// disposable copy as the only writable workspace, isolated tmp, allowed
// auth/config paths writable, network shared for provider access (closed sandboxes: outbound proxy only).
export async function runExec(input: ExecInput): Promise<ExecResult> {
  const started = Date.now();
  let file = input.file;
  let args = input.args;
  let sandboxed = false;
  let egress: Awaited<ReturnType<typeof startEgress>> | undefined;
  if (input.sandbox) {
    const proof = await probeSandbox();
    if (!proof.proven) throw noSandbox(proof.detail);
    if (proof.proven) {
      let sandbox = input.sandbox;
      if (sandbox.closed) {
        egress = startEgress();
        sandbox = { ...sandbox, closed: { ...sandbox.closed, egressSocket: egress.socketPath } };
      }
      args = helperSandboxArgs(input.file, input.args, sandbox);
      file = "/usr/bin/bwrap";
      sandboxed = true;
    }
  }
  let result: Awaited<ReturnType<typeof runProcess>>;
  try {
    result = await runProcess(file, args, { cwd: input.cwd, timeoutMs: input.timeoutMs ?? 30_000, env: input.env, signal: input.signal, onOutput: input.onOutput });
  } finally {
    egress?.close();
  }
  return { ...result, durationMs: Date.now() - started, sandboxed };
}

export interface BackgroundInput {
  workspaceRoot: string;
  command: string;
  sandboxed?: boolean;
  network?: Network;
  env?: Record<string, string>;
  reach?: CommandReach;
}

export interface BackgroundHandle {
  pid?: number;
  command: string;
  sandboxed: boolean;
  startedAt: number;
  logs(): string;
  isRunning(): boolean;
  exitCode(): number | null;
  stop(): void;
}

// Start a long-running command (dev server, watcher, job) in its own process
// group. Output stays in a capped buffer that the owner or agent can read.
/** The bwrap arguments for a model's command, and how to shut the way out again. */
function shutCommand(workspaceRoot: string, input: { command: string; network?: Network; reach?: CommandReach }, inbound: boolean): { args: string[]; close(): void } {
  const args = commandArgs(workspaceRoot, input.command, input.network === "shared", input.reach);
  if (input.network !== true || isConfined(workspaceRoot)) return { args, close: () => {} };
  const way = openWayOut({ inbound });
  const end = args.lastIndexOf("--");
  return { args: [...args.slice(0, end), ...way.args, "--", ...way.run(args[end + 1], args.slice(end + 2))], close: way.close };
}

export async function spawnCommand(input: BackgroundInput): Promise<BackgroundHandle> {
  const workspaceRoot = resolve(input.workspaceRoot);
  // It would keep running after the draft is finished, and could change files while they are being checked.
  if (isConfined(workspaceRoot)) throw new Error("Background programs are not available while making a draft.");
  const wantSandbox = input.sandboxed !== false;
  const proof = wantSandbox ? await probeSandbox() : null;
  const useSandbox = Boolean(wantSandbox && proof?.proven);
  if (wantSandbox && !useSandbox) throw noSandbox(proof?.detail);
  const env: NodeJS.ProcessEnv = minimalEnv(workspaceRoot, {
    ...input.env,
    FARADAY_SANDBOXED: useSandbox ? "1" : "0",
  });
  const file = useSandbox ? "/usr/bin/bwrap" : "/bin/sh";
  const shut = useSandbox ? shutCommand(workspaceRoot, input, true) : null;
  const args = shut?.args ?? ["-c", input.command];
  const child = spawn(file, args, {
    cwd: workspaceRoot,
    env,
    stdio: ["ignore", "pipe", "pipe"],
    detached: true,
  });
  let buffer = "";
  let exitCode: number | null = null;
  let running = true;
  const append = (chunk: Buffer): void => {
    buffer += chunk.toString("utf8");
    if (buffer.length > 120_000) buffer = buffer.slice(-120_000);
  };
  child.stdout?.on("data", append);
  child.stderr?.on("data", append);
  child.on("error", (error) => {
    buffer += `\n[spawn error] ${error.message}`;
    exitCode = 127;
    running = false;
  });
  child.on("close", (code) => {
    exitCode = code;
    running = false;
  });
  child.once("close", trackStarted(child.pid));
  if (shut) child.once("close", shut.close);
  return {
    pid: child.pid,
    command: input.command,
    sandboxed: useSandbox,
    startedAt: Date.now(),
    logs: () => buffer,
    isRunning: () => running,
    exitCode: () => exitCode,
    stop: () => {
      if (!running) return;
      try {
        if (child.pid) process.kill(-child.pid, "SIGTERM");
      } catch {
        try {
          child.kill("SIGTERM");
        } catch {
          // already gone
        }
      }
      setTimeout(() => {
        if (!running) return;
        try {
          if (child.pid) process.kill(-child.pid, "SIGKILL");
        } catch {
          try {
            child.kill("SIGKILL");
          } catch {
            // already gone
          }
        }
      }, 1500).unref();
    },
  };
}

export async function runCommand(input: CommandInput): Promise<CommandResult> {
  const started = Date.now();
  const workspaceRoot = resolve(input.workspaceRoot);
  const wantSandbox = input.sandboxed !== false;
  const proof = wantSandbox ? await probeSandbox() : null;
  const useSandbox = Boolean(wantSandbox && proof?.proven);
  // `sandboxed: false` is for Faraday's own tests. Everything else runs shut in or not at all.
  if (!useSandbox && isConfined(workspaceRoot)) throw new Error("The safe sandbox is not working on this computer, so nothing was run.");
  if (wantSandbox && !useSandbox) throw noSandbox(proof?.detail);
  const timeoutMs = input.timeoutMs ?? 30_000;
  const env: NodeJS.ProcessEnv = minimalEnv(workspaceRoot, {
    ...input.env,
    FARADAY_SANDBOXED: useSandbox ? "1" : "0",
  });

  let result: { exitCode: number | null; stdout: string; stderr: string; timedOut: boolean };
  if (useSandbox) {
    const shut = shutCommand(workspaceRoot, input, false);
    try {
      result = await runProcess("/usr/bin/bwrap", shut.args, { cwd: workspaceRoot, timeoutMs, env, onOutput: input.onOutput });
    } finally {
      shut.close();
    }
  } else {
    result = await runProcess("/bin/sh", ["-c", input.command], {
      cwd: workspaceRoot,
      timeoutMs,
      env,
      onOutput: input.onOutput,
    });
  }
  return {
    ...result,
    sandboxed: useSandbox,
    durationMs: Date.now() - started,
  };
}

/** How to get a sandbox, said wherever something is refused for want of one. */
export const SANDBOX_FIX = "On Linux: sudo apt install bubblewrap, then bash scripts/fix-sandbox.sh in Faraday's folder. On macOS and Windows Faraday cannot run commands yet.";

const noSandbox = (detail = "not checked"): SandboxUnavailableError => new SandboxUnavailableError(detail);

export class SandboxUnavailableError extends Error {
  constructor(detail: string) {
    super(`Nothing was run: the sandbox does not work on this computer (${detail}), and without it a command could read Faraday's key. ${SANDBOX_FIX}`);
    this.name = "SandboxUnavailableError";
  }
}

export const OWNER_COMMAND_TIMEOUT_MS = 60_000;
export const OWNER_COMMAND_OUTPUT_CAP = 40_000;

export interface OwnerCommandInput {
  workspaceRoot: string;
  command: string;
  timeoutMs?: number;
  probe?: () => Promise<SandboxProbe>;
  /** Set when the command runs something a model wrote: it then sees the project only, like run_command. */
  modelWrote?: boolean;
}

// Owner terminal: the only path that runs an owner-typed command. The workspace
// is writable, the rest of the disk is read-only, there is no network, tmp is
// isolated, and it never falls back to an unsandboxed shell. When the sandbox is not proven it refuses.
export async function runSandboxedCommand(input: OwnerCommandInput): Promise<CommandResult> {
  const workspaceRoot = resolve(input.workspaceRoot);
  const proof = await (input.probe ?? probeSandbox)();
  if (!proof.proven) throw new SandboxUnavailableError(proof.detail);
  const started = Date.now();
  const timeoutMs = Math.min(Math.max(1000, input.timeoutMs ?? OWNER_COMMAND_TIMEOUT_MS), OWNER_COMMAND_TIMEOUT_MS);
  const result = await runProcess("/usr/bin/bwrap", input.modelWrote ? commandArgs(workspaceRoot, input.command, false) : sandboxArgs(workspaceRoot, input.command, false), {
    cwd: workspaceRoot,
    timeoutMs,
    // Only these reach the owner's shell; daemon secrets such as FARADAY_TOKEN stay out.
    env: minimalEnv(workspaceRoot, { FARADAY_SANDBOXED: "1" }),
  });
  const cap = (text: string): string => (text.length > OWNER_COMMAND_OUTPUT_CAP ? `${text.slice(0, OWNER_COMMAND_OUTPUT_CAP)}\n[output capped]` : text);
  return {
    exitCode: result.exitCode,
    stdout: cap(result.stdout),
    stderr: cap(result.stderr),
    timedOut: result.timedOut,
    sandboxed: true,
    durationMs: Date.now() - started,
  };
}

export async function sysInfo(): Promise<{
  platform: string;
  release: string;
  arch: string;
  node: string;
  cpus: number;
  memoryGb: number;
  bwrap: boolean;
}> {
  const os = await import("node:os");
  return {
    platform: platform(),
    release: release(),
    arch: arch(),
    node: process.version,
    cpus: os.cpus().length,
    memoryGb: Math.round((os.totalmem() / 1024 ** 3) * 10) / 10,
    bwrap: await canExecute("/usr/bin/bwrap"),
  };
}

export async function readTextIfExists(path: string): Promise<string | null> {
  try {
    return await readFile(path, "utf8");
  } catch {
    return null;
  }
}
