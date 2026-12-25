// What a command can see. Built from an empty root, so anything not named here does not exist inside:
//  - project: installed programs, the project, the rest of the same git project, and folders added to Faraday;
//  - computer: also the owner's own files, without secrets and photos (packages/kernel/src/reach.ts decides which);
//  - services: the project view plus the printer's socket.
// Only the project itself, and the git data a commit needs, can be changed.

import { execFileSync } from "node:child_process";
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, readlinkSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { basename, dirname, join, relative, resolve, sep } from "node:path";
import { HOME_PROGRAMS, hiddenInside, readVerdict, within } from "../../../packages/kernel/src/reach.ts";
import { denyMaskArgs, dataDirs } from "./denyMask.ts";

export interface CommandReach {
  view: "project" | "computer" | "services";
  /** Other folders the owner added to Faraday. Commands can read them. */
  folders: string[];
  /** Folders that must not be seen, such as private projects while an online model is in use. */
  hidden: string[];
  photos?: boolean;
}

export const NO_REACH: CommandReach = { view: "project", folders: [], hidden: [] };

const SYSTEM_FOLDERS = ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt", "/snap", "/sys", "/home/linuxbrew"];
const HOME_FOLDERS_OF_PYTHON = ["miniconda3", "anaconda3", "miniforge3", "go/bin", "bin"];

function real(path: string): string | null {
  try {
    return realpathSync(path);
  } catch {
    return null;
  }
}
const isFolder = (path: string): boolean => existsSync(path) && statSync(path).isDirectory();
const isLink = (path: string): boolean => {
  try {
    return lstatSync(path).isSymbolicLink();
  } catch {
    return false;
  }
};

export interface ProjectGit {
  /** The rest of the same project: the main folder of a worktree, or the repository this folder is part of. */
  readable: string[];
  /** Git data outside the project folder that a commit writes to. */
  writable: string[];
  /** Files and folders that make git run programs. A command must not change them. */
  locked: string[];
  /** Repository folders inside the project. A command may write in them but not move them. */
  pinned: string[];
}

/** The git data of a worktree, only when that repository agrees that this folder is its worktree. A command can write any
 *  text it likes into the ".git" file, so the file alone must not open somebody else's repository. */
function worktreeData(root: string): { own: string; common: string } | null {
  try {
    const own = realpathSync(resolve(root, /^gitdir: (.+)$/m.exec(readFileSync(join(root, ".git"), "utf8"))?.[1].trim() ?? "missing"));
    const common = realpathSync(resolve(own, readFileSync(join(own, "commondir"), "utf8").trim()));
    const back = realpathSync(resolve(own, readFileSync(join(own, "gitdir"), "utf8").trim()));
    return dirname(own) === join(common, "worktrees") && back === realpathSync(join(root, ".git")) ? { own, common } : null;
  } catch {
    return null;
  }
}

function lockedIn(gitFolder: string): string[] {
  const hooks = join(gitFolder, "hooks");
  try {
    // An empty folder is needed to cover it: otherwise a command could make one and put a hook in it.
    if (!existsSync(hooks)) mkdirSync(hooks);
  } catch {
    // not ours to change, so a command cannot either
  }
  return [hooks, join(gitFolder, "config"), join(gitFolder, "config.worktree")].filter((path) => existsSync(path) && !isLink(path));
}

/** Repositories in the project folder and up to two levels below it. */
function repositoriesIn(root: string, depth = 2): string[] {
  const git = join(root, ".git");
  const found = isFolder(git) && !isLink(git) ? [git] : [];
  if (depth === 0) return found;
  try {
    for (const entry of readdirSync(root, { withFileTypes: true })) {
      if (entry.isDirectory() && entry.name !== "node_modules" && entry.name !== ".git") found.push(...repositoriesIn(join(root, entry.name), depth - 1));
    }
  } catch {
    // unreadable: nothing to protect that a command could reach
  }
  return found;
}

export function projectGit(folder: string, home = homedir()): ProjectGit {
  const root = real(folder) ?? resolve(folder);
  const repositories = repositoriesIn(root);
  const out: ProjectGit = { readable: [], writable: [], locked: repositories.flatMap(lockedIn), pinned: repositories };
  const tooWide = (path: string) => within(home, path) || path === "/";
  const git = join(root, ".git");
  if (existsSync(git)) {
    const tree = isFolder(git) ? null : worktreeData(root);
    if (!tree || within(tree.common, root)) return out;
    const main = dirname(tree.common);
    if (basename(tree.common) === ".git" && !tooWide(main)) out.readable.push(main);
    out.writable.push(tree.common);
    out.locked.push(...lockedIn(tree.common), git, join(tree.own, "commondir"), join(tree.own, "gitdir"));
    return out;
  }
  for (let at = dirname(root); !tooWide(at); at = dirname(at)) {
    if (!existsSync(join(at, ".git"))) continue;
    out.readable.push(at);
    break;
  }
  return out;
}

/** Folders a command may read besides the project: the rest of the same project, and what the owner added. */
export function readableFolders(folder: string, reach: Pick<CommandReach, "folders" | "hidden">, home = homedir()): string[] {
  const root = real(folder) ?? resolve(folder);
  const all = [...projectGit(root, home).readable, ...reach.folders].map(real).filter((path): path is string => path !== null);
  return [...new Set(all)].filter((path) => path !== "/" && !within(home, path) && !within(path, root) && !reach.hidden.some((hidden) => within(path, hidden)));
}

let gitSettings: { stamp: string; path: string | null } | null = null;

/** The owner's git name and a few harmless preferences in a file of their own. The real file can hold logins. */
function safeGitSettings(home: string): string | null {
  const files = [join(home, ".gitconfig"), join(home, ".config", "git", "config")];
  const stamp = files.map((file) => (existsSync(file) ? `${file}:${statSync(file).mtimeMs}:${statSync(file).size}` : "")).join("\n");
  if (gitSettings?.stamp === stamp && (gitSettings.path === null || existsSync(gitSettings.path))) return gitSettings.path;
  let path: string | null = null;
  try {
    const listed = execFileSync("git", ["config", "--global", "--includes", "--list", "-z"], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 5000, env: { PATH: process.env.PATH, HOME: home } });
    const kept = listed.split("\0").map((entry) => [entry.slice(0, entry.indexOf("\n")), entry.slice(entry.indexOf("\n") + 1)]).filter(([key]) => /^(user\.(name|email)|init\.defaultbranch|core\.(autocrlf|eol|quotepath|filemode)|safe\.directory|pull\.(rebase|ff)|merge\.conflictstyle)$/.test(key));
    const body = kept.map(([key, value]) => `[${key.slice(0, key.indexOf("."))}]\n\t${key.slice(key.indexOf(".") + 1)} = "${value.replace(/["\\]/g, "\\$&").replace(/\n/g, " ")}"\n`).join("");
    const dir = mkdtempSync(join(tmpdir(), "faraday-git-"));
    process.once("exit", () => rmSync(dir, { recursive: true, force: true }));
    path = join(dir, "gitconfig");
    writeFileSync(path, body);
  } catch {
    // No git, or no settings: commits then need a name set in the project.
  }
  gitSettings = { stamp, path };
  return path;
}

/** Programs in the home folder: the usual places, folders on PATH, and the Node that runs Faraday. */
function homePrograms(home: string): string[] {
  const onPath = (process.env.PATH ?? "").split(":").filter((path) => path.startsWith(`${home}/`) && path !== home);
  const node = realpathSync(process.execPath);
  const nodeRoot = /\/bin$/.test(dirname(node)) && existsSync(`${dirname(dirname(node))}/lib/node_modules`) ? dirname(dirname(node)) : node;
  const wanted = [...[...HOME_PROGRAMS, ...HOME_FOLDERS_OF_PYTHON].map((path) => join(home, path)), ...onPath, ...(SYSTEM_FOLDERS.some((folder) => within(node, folder)) ? [] : [nodeRoot])];
  return [...new Set(wanted)].filter((path) => existsSync(path) && !within(home, real(path) ?? "/"));
}

/** Everything of the owner's outside the home folder: other disks and shared folders. */
function otherPlaces(): string[] {
  const inside = (dir: string): string[] => {
    try {
      return readdirSync(dir).map((name) => join(dir, name)).filter((path) => !isLink(path) && isFolder(path));
    } catch {
      return [];
    }
  };
  return [...inside("/mnt"), ...inside("/srv"), ...inside("/media").flatMap(inside), ...inside("/var/tmp")];
}

export interface PrefixOptions {
  root: string;
  dataDir: string;
  dataDirSecrets: string[];
  network: boolean;
  reach: CommandReach;
  home?: string;
}

/** The bwrap arguments up to "--". Later binds cover earlier ones, so the order is: hide, show, allow changes, lock, hide secrets. */
export function reachPrefix(options: PrefixOptions): string[] {
  const { reach } = options;
  const home = real(options.home ?? homedir()) ?? "/nonexistent";
  const root = resolve(options.root);
  const realRoot = real(root) ?? root;
  const out = ["--die-with-parent", "--unshare-pid", "--unshare-ipc", "--new-session"];
  if (!options.network) out.push("--unshare-net");
  for (const folder of SYSTEM_FOLDERS) {
    if (isLink(folder)) out.push("--symlink", readlinkSync(folder), folder);
    else if (existsSync(folder)) out.push("--ro-bind", folder, folder);
  }
  out.push("--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp");
  // "services" is the printer and nothing else. The rest of /run holds sockets that hand out the owner's whole
  // account: the desktop and systemd buses start programs outside any sandbox and unlock saved passwords, and
  // Docker's gives administrator rights.
  if (reach.view === "services") out.push("--tmpfs", "/run", "--symlink", "/run", "/var/run", "--ro-bind-try", "/run/cups", "/run/cups");
  else {
    out.push("--tmpfs", "/run", "--symlink", "/run", "/var/run");
    // The name servers' addresses are a link into /run on Ubuntu.
    const names = options.network ? real("/etc/resolv.conf") : null;
    if (names?.startsWith("/run/")) out.push("--ro-bind", names, names);
  }
  if (home !== "/" && !within(root, "/nonexistent")) out.push("--tmpfs", home);

  const show = new Map<string, string>();
  for (const path of homePrograms(home)) show.set(path, real(path) as string);
  const masks: string[] = [];
  const rules = { home, dataDir: options.dataDir, photos: reach.photos };
  if (reach.view === "computer") {
    if (existsSync("/var/log")) show.set("/var/log", "/var/log");
    const mine = readdirSync(home).map((name) => join(home, name));
    // A place that holds the home folder is left out: the home folder is shown piece by piece.
    for (const path of [...mine, ...otherPlaces().filter((place) => !within(home, place))]) {
      if (isLink(path) || readVerdict(path, rules) !== "ok") continue;
      show.set(path, path);
      if (isFolder(path)) masks.push(...hiddenInside(path, rules));
    }
  }
  const folders = readableFolders(realRoot, reach, home);
  for (const path of folders) {
    show.set(path, path);
    // These are projects, so their pictures are artwork.
    masks.push(...hiddenInside(path, { ...rules, photos: true }));
  }
  for (const [path, source] of [...show].sort(([a], [b]) => a.length - b.length)) out.push("--ro-bind", source, path);

  // Hidden things go over what was shown, but never over the project itself or a folder it sits in.
  const hide = [...masks.filter((path) => !folders.includes(path)), ...reach.hidden, ...options.dataDirSecrets].filter((path) => !within(realRoot, real(path) ?? path) && !within(path, realRoot) && !isLink(path));
  const shown = [...show.keys()];
  out.push(...denyMaskArgs(hide.filter((path) => shown.some((folder) => within(path, folder)))));

  const git = projectGit(realRoot, home);
  out.push("--bind", realRoot, root);
  if (realRoot !== root) out.push("--bind", realRoot, realRoot);
  for (const path of git.writable) out.push("--bind", path, path);
  // A project opened through a link is in view under both names, so what is pinned or locked is so under both.
  const names = (path: string) => (realRoot !== root && within(path, realRoot) ? [path, join(root, relative(realRoot, path))] : [path]);
  // A repository folder that is itself a mount point cannot be moved aside and replaced with one whose settings are open.
  for (const path of git.pinned) for (const at of names(path)) out.push("--bind", path, at);
  for (const path of git.locked) for (const at of names(path)) out.push("--ro-bind", path, at);
  out.push(...denyMaskArgs(options.dataDirSecrets.filter((path) => within(path, realRoot))));
  // Faraday's data folder can be moved anywhere, also under a system folder that commands are shown whole.
  for (const data of dataDirs()) {
    if (existsSync(data) && SYSTEM_FOLDERS.some((folder) => within(data, folder))) out.push("--tmpfs", data);
  }
  // A project that holds a data folder gets an empty folder in its place: nothing in there is read or written.
  for (const data of dataDirs()) {
    if (!within(data, realRoot) || !existsSync(data)) continue;
    // Each folder on the way is pinned too. Otherwise a command moves one aside and puts its own data folder in its place.
    const parts = relative(realRoot, data).split(sep).slice(0, -1);
    for (let n = 1; n <= parts.length; n += 1) {
      const folder = join(realRoot, ...parts.slice(0, n));
      out.push("--bind", folder, join(root, ...parts.slice(0, n)));
      if (realRoot !== root) out.push("--bind", folder, folder);
    }
    out.push("--tmpfs", join(realRoot, relative(realRoot, data)));
    if (realRoot !== root) out.push("--tmpfs", join(root, relative(realRoot, data)));
  }
  const settings = safeGitSettings(home);
  if (settings && !within(home, realRoot)) out.push("--ro-bind", settings, join(home, ".gitconfig"));
  out.push("--setenv", "TMPDIR", "/tmp", "--chdir", root);
  return out;
}

const PRINTER_COMMANDS = /(^|[\s;&|(])(lp|lpr|lpstat|lpadmin|lpoptions|lpq|cancel)(\s|$)/;
const SERVICE_COMMANDS = /(^|[\s;&|(])(docker|podman|systemctl|journalctl|loginctl|notify-send|xdg-open|xdotool|wmctrl|xrandr|gsettings|dbus-send|gdbus|busctl|nmcli)(\s|$)/;

/** For a command that failed: what it named that it could not see, and how to ask for it. Null when nothing was out of reach. */
export function outOfReach(command: string, root: string, reach: CommandReach, home = homedir()): string | null {
  const printer = PRINTER_COMMANDS.exec(command);
  if (printer && reach.view !== "services") return `${printer[2]} talks to the printer. If the task needs it, run the command again with reach "services"; the owner is asked first.`;
  const service = SERVICE_COMMANDS.exec(command);
  if (service) return `${service[2]} talks to a service on this computer, which Faraday's commands cannot reach. Give the owner the exact command to run.`;
  if (reach.view === "computer") return null;
  const realRoot = real(root) ?? resolve(root);
  const visible = [realRoot, ...readableFolders(realRoot, reach, home), ...SYSTEM_FOLDERS, "/dev", "/proc", "/tmp", "/run", ...homePrograms(home)];
  for (const [, raw] of command.matchAll(/(?:^|[\s"'=:(<>])((?:~|\$HOME|\/)[^\s"';|&<>()]*)/g)) {
    const path = raw.replace(/^(~|\$HOME)(?=\/|$)/, home).replace(/\/+$/, "");
    if (path === "" || !existsSync(path)) continue;
    const target = real(path) ?? path;
    if (visible.some((folder) => within(target, folder))) continue;
    return `${path} is outside this project, so the command could not see it. To read it, use fs_read with its full path, or run the command again with reach "computer". To change it, use fs_write or fs_patch with its full path; the owner is asked first.`;
  }
  return null;
}
