// Folders where unattended work happens. A command in a confined folder sees the system's programs, that folder and
// the extra folders listed for it, and nothing else: no home folder, no other disks, and no service sockets, so it
// cannot reach the desktop, the printer or Docker. The file tools use insideConfined, because they run outside the sandbox.

import { existsSync, lstatSync, readlinkSync, realpathSync } from "node:fs";
import { dirname, resolve, sep } from "node:path";

const SYSTEM_FOLDERS = ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt"];
const confined = new Map<string, string[]>();

const within = (path: string, root: string): boolean => path === root || path.startsWith(root.endsWith(sep) ? root : root + sep);

/** Confines a folder for the life of this process. Calling it again replaces the extra folders its commands may read. */
export function confineWorkspace(root: string, readable: string[] = []): void {
  confined.set(resolve(root), readable.filter((path) => existsSync(path)).map((path) => realpathSync(path)));
}

export function isConfined(root: string): boolean {
  return confined.has(resolve(root));
}

/** Throws when a path in a confined folder leads out of it through a link, including a link to something not there yet. */
export function insideConfined(root: string, full: string): void {
  if (!isConfined(root)) return;
  const realRoot = realpathSync(resolve(root));
  for (let at = full; ; at = dirname(at)) {
    try {
      lstatSync(at);
    } catch {
      if (at === dirname(at)) return;
      continue;
    }
    let real = "";
    try {
      real = realpathSync(at);
    } catch {
      // A link to nothing: writing through it would create a file somewhere else.
    }
    if (!real || !within(real, realRoot)) throw new Error("This path leads out of the draft folder.");
    return;
  }
}

/** The program that runs Faraday is also the one projects are checked with. It is often installed in the home folder. */
function nodeFolder(): { bin: string; mount: string | null } {
  const program = realpathSync(process.execPath);
  const bin = dirname(program);
  if (SYSTEM_FOLDERS.some((folder) => within(program, folder))) return { bin, mount: null };
  return { bin, mount: /\/bin$/.test(bin) && existsSync(`${dirname(bin)}/lib/node_modules`) ? dirname(bin) : program };
}

/** bwrap arguments for a confined folder. Built from an empty root, so anything not named here does not exist inside. */
export function confinedPrefix(root: string): string[] {
  const workspace = resolve(root);
  const out = ["--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-net", "--new-session"];
  for (const folder of SYSTEM_FOLDERS) {
    if (!existsSync(folder)) continue;
    if (lstatSync(folder).isSymbolicLink()) out.push("--symlink", readlinkSync(folder), folder);
    else out.push("--ro-bind", folder, folder);
  }
  out.push("--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp");
  const node = nodeFolder();
  for (const path of [...(node.mount ? [node.mount] : []), ...(confined.get(workspace) ?? [])]) out.push("--ro-bind", path, path);
  out.push("--bind", workspace, workspace);
  out.push("--setenv", "HOME", "/tmp", "--setenv", "TMPDIR", "/tmp", "--setenv", "PATH", `${node.bin}:/usr/local/bin:/usr/bin:/bin`);
  out.push("--chdir", workspace);
  return out;
}
