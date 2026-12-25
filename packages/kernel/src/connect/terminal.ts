// The window the vendor's own sign-in runs in. Faraday only opens it: nothing typed there comes back to Faraday.

import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { LinkId } from "./link.ts";

/** How each terminal is told which program to run. */
const TERMINALS: Array<[string, string[]]> = [
  ["gnome-terminal", ["--"]],
  ["ptyxis", ["--"]],
  ["kgx", ["--"]],
  ["konsole", ["-e"]],
  ["xfce4-terminal", ["-x"]],
  ["mate-terminal", ["-x"]],
  ["kitty", []],
  ["foot", []],
  ["alacritty", ["-e"]],
  ["x-terminal-emulator", ["-e"]],
  ["xterm", ["-e"]],
];

/** The program line for the window. The home folder and PATH are passed on, because a terminal that is already open
 *  would otherwise give the program its own. */
export function signInCommand(id: LinkId, binary: string, env: { HOME?: string; PATH?: string }, folder: string): string[] {
  const set = [`HOME=${env.HOME ?? ""}`, `PATH=${env.PATH ?? ""}`];
  // Antigravity would keep its sign-in in the desktop's password keyring, which a shut-in program cannot reach. Without
  // the keyring it uses a file in its own folder, which is where Faraday's shut-in runs can read it.
  if (id === "agy") set.push("DBUS_SESSION_BUS_ADDRESS=disabled:");
  const program = id === "claude" ? [binary, "auth", "login"] : [binary];
  // A fresh empty folder, so nothing of the owner's is what the program first looks at.
  // The script leaves its process number behind so Cancel can close the window, and does nothing if Cancel came first.
  const script = 'echo $$ > "$1/pid"; [ -e "$1/cancelled" ] && exit; cd "$1" || exit; shift; "$@"; : > done; printf "\\nFinished. Press Enter to close this window."; read -r _';
  return ["/usr/bin/env", ...set, "/bin/sh", "-c", script, "sh", folder, ...program];
}

export function terminalArgv(find: (name: string) => string | null, env: NodeJS.ProcessEnv, platform: string, command: string[]): string[] | null {
  if (platform !== "linux" || !(env.DISPLAY || env.WAYLAND_DISPLAY)) return null;
  for (const [name, before] of TERMINALS) {
    const path = find(name);
    if (path) return [path, ...before, ...command];
  }
  return null;
}

function read(path: string): string {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return "";
  }
}

/** Every process below this one. */
function below(pid: number): number[] {
  const parents = new Map<number, number>();
  for (const name of readdirSync("/proc")) {
    if (!/^\d+$/.test(name)) continue;
    const stat = read(`/proc/${name}/stat`);
    if (stat) parents.set(Number(name), Number(stat.slice(stat.lastIndexOf(")") + 2).split(" ")[1]));
  }
  const found = [pid];
  for (let at = 0; at < found.length; at += 1) for (const [child, parent] of parents) if (parent === found[at]) found.push(child);
  return found.slice(1);
}

function signal(pid: number, name: NodeJS.Signals): void {
  try {
    process.kill(pid, name);
  } catch {
    // already gone
  }
}

/** Closes the sign-in window made for this folder by ending its script and what the script started. Only a process whose
 *  command line names the folder is ended. False when the window has not said which process it is, or cannot be looked at. */
export function closeSignInWindow(folder: string): boolean {
  try {
    writeFileSync(join(folder, "cancelled"), "");
    const pid = Number(read(join(folder, "pid")));
    if (!Number.isInteger(pid) || pid <= 1 || process.platform !== "linux") return false;
    const command = read(`/proc/${pid}/cmdline`);
    // Gone already: the window's program has ended.
    if (!command) return true;
    if (!command.split("\0").includes(folder)) return false;
    const rest = below(pid);
    // The script first, so it does not go on to its "press Enter" line.
    signal(pid, "SIGHUP");
    for (const child of rest) signal(child, "SIGTERM");
    // For a program that does not listen.
    setTimeout(() => {
      for (const child of rest) if (read(`/proc/${child}/cmdline`)) signal(child, "SIGKILL");
    }, 1000).unref();
    return true;
  } catch {
    return false;
  }
}

/** What the sign-in window made for this folder is doing: its program still running, ended with the window waiting for
 *  Enter, or the window gone. Null before it has said which process it is. */
export function signInWindowState(folder: string): "open" | "finished" | "closed" | null {
  const pid = Number(read(join(folder, "pid")));
  if (!Number.isInteger(pid) || pid <= 1) return null;
  if (!read(`/proc/${pid}/cmdline`).split("\0").includes(folder)) return "closed";
  return existsSync(join(folder, "done")) ? "finished" : "open";
}
