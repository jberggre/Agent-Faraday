// Confines one desktop driver process to its own site profile with bubblewrap, and builds the
// helper-side deny list. Pure: it returns argv arrays and never runs bwrap itself.
//
// The driver sees no part of $HOME: the root is rebuilt from a few read-only system folders,
// /tmp is a fresh tmpfs, and the only writable user path is the site profile folder. The
// only X socket bound is the one for the virtual display, never the whole X11 folder.

import { isAbsolute, join } from "node:path";
import type { ExecSandboxSpec } from "@faraday/sys";
import { REAL_DESKTOP_DISPLAY } from "./sessionSpec.ts";

/** The helper sandbox shape is the one apps/sys enforces; denyPaths is masked there after every bind. */
export type SandboxSpec = ExecSandboxSpec;

export type WrapOptions = {
  /** The one site profile folder, mounted read-write. Must be absolute and must exist. */
  profileDir: string;
  /** The virtual display, for example ":99". The real desktop (:1) is refused. */
  display: string;
  /** Extra absolute paths the driver needs, such as the private bus socket. Mounted read-only. */
  bindRO: string[];
};

const SYSTEM_RO = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc"];
const DISPLAY_PATTERN = /^:(\d+)$/;

/** Builds the bubblewrap command line for one desktop driver. */
export function wrapInSandbox(argv: string[], opts: WrapOptions): string[] {
  const match = DISPLAY_PATTERN.exec(opts.display);
  if (!match) throw new RangeError(`display must look like ":99", got ${opts.display}`);
  const displayNumber = Number(match[1]);
  if (displayNumber === REAL_DESKTOP_DISPLAY) {
    throw new Error(`display :${REAL_DESKTOP_DISPLAY} is the owner's real desktop and is refused`);
  }
  if (!isAbsolute(opts.profileDir)) throw new RangeError("profileDir must be an absolute path");
  for (const path of opts.bindRO) {
    if (!isAbsolute(path)) throw new RangeError(`read-only bind must be absolute: ${path}`);
  }
  if (argv.length === 0) throw new RangeError("argv must name a program");

  const xSocket = join("/tmp/.X11-unix", `X${displayNumber}`);
  const out = [
    "bwrap",
    "--die-with-parent",
    "--unshare-pid",
    "--new-session",
    "--dev",
    "/dev",
    "--proc",
    "/proc",
    "--tmpfs",
    "/tmp",
  ];
  for (const path of SYSTEM_RO) out.push("--ro-bind-try", path, path);
  out.push("--bind", xSocket, xSocket);
  out.push("--bind", opts.profileDir, opts.profileDir);
  for (const path of opts.bindRO) out.push("--ro-bind", path, path);
  out.push("--chdir", opts.profileDir, "--", ...argv);
  return out;
}

/**
 * Returns a copy of a helper sandbox spec that denies the desktop profile root.
 * Any bind of that root or of a folder inside it is removed, so the deny cannot be undone by a bind.
 * apps/sys masks every denyPaths entry after all binds (helperSandboxArgs), so the root is unreadable.
 */
export function denyProfile(spec: SandboxSpec, profileRoot: string): SandboxSpec {
  const inside = (p: string) => p === profileRoot || p.startsWith(`${profileRoot}/`);
  const keep = (list: string[] | undefined) => (list ?? []).filter((p) => !inside(p));
  const denied = [...(spec.denyPaths ?? [])];
  if (!denied.includes(profileRoot)) denied.push(profileRoot);
  return {
    ...spec,
    rwBinds: keep(spec.rwBinds),
    roBinds: keep(spec.roBinds),
    denyPaths: denied,
  };
}
