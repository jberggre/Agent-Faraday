// Node child_process spawner for the ACP step runner.
// Starts the helper directly (no shell), passes only an allowlisted environment,
// never adds skip-permissions flags, and turns spawn errors into a clean exit.
import { spawn } from "node:child_process";
import type { ExecSandboxSpec } from "../../../../apps/sys/src/index.ts";
import { helperSandboxArgs } from "../../../../apps/sys/src/index.ts";
import type { AcpProcess, AcpSpawner } from "./acpRunner.ts";

export interface NodeAcpSpawnerOptions {
  /** Sandbox spec to wrap the ACP child with bwrap when sandboxProven is true. */
  sandbox?: ExecSandboxSpec;
  /** Whether bubblewrap has been proven available on this machine. */
  sandboxProven?: boolean;
  /** Override path to bwrap binary (defaults to /usr/bin/bwrap). */
  bwrapPath?: string;
  /** Override spawn function (for unit tests). */
  spawnFn?: typeof spawn;
}

const BASE_ENV_KEYS = [
  "PATH",
  "HOME",
  "USER",
  "LOGNAME",
  "LANG",
  "LC_ALL",
  "LC_CTYPE",
  "TMPDIR",
  "TEMP",
  "TMP",
  "TERM",
  "SHELL",
  "XDG_CONFIG_HOME",
  "XDG_DATA_HOME",
  "XDG_CACHE_HOME",
  "XDG_STATE_HOME",
];

function safeAcpEnv(envAllow: readonly string[] = []): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const key of [...BASE_ENV_KEYS, ...envAllow]) {
    const value = process.env[key];
    if (value !== undefined) env[key] = value;
  }
  return env;
}

/** Creates an AcpSpawner backed by child_process.spawn with no shell, an allowlisted env, and optional bwrap sandboxing. */
export function createNodeAcpSpawner(envAllow: readonly string[] = [], options?: NodeAcpSpawnerOptions): AcpSpawner {
  const env = safeAcpEnv(envAllow);
  const spawnFn = options?.spawnFn ?? spawn;
  return (spec): AcpProcess => {
    const useSandbox = Boolean(options?.sandbox && options?.sandboxProven);
    const command = useSandbox ? (options?.bwrapPath ?? "/usr/bin/bwrap") : spec.command;
    const args = useSandbox
      ? helperSandboxArgs(spec.command, [...spec.args], options!.sandbox!)
      : [...spec.args];
    const child = spawnFn(command, args, {
      cwd: spec.cwd,
      stdio: ["pipe", "pipe", "pipe"],
      shell: false,
      env,
    });
    child.stdin.on("error", () => {});
    let exited = false;
    const exitListeners: Array<(code: number | null) => void> = [];
    const notifyExit = (code: number | null): void => {
      if (exited) return;
      exited = true;
      for (const cb of exitListeners) cb(code);
    };
    child.on("exit", (code) => notifyExit(code));
    child.on("error", () => notifyExit(null));
    return {
      send: (data) => {
        if (!child.stdin.destroyed && child.stdin.writable) child.stdin.write(data);
      },
      onStdout: (cb) => child.stdout.on("data", cb),
      onStderr: (cb) => child.stderr.on("data", cb),
      onExit: (cb) => {
        if (exited) cb(null);
        else exitListeners.push(cb);
      },
      kill: () => {
        try {
          child.kill();
        } catch {
          // Process may already be gone.
        }
      },
    };
  };
}
