// The one place that says what Faraday may look at outside a project, and which models may see it. The owner's rules:
//  - look at everything the owner's own account can see, except secrets and photos;
//  - what is found there goes to models on this computer only;
//  - change something outside the project only after a yes to that exact change.
// Used by the file tools, the command sandbox (apps/sys/src/reachSandbox.ts) and the suggestions scan. It imports no tools and no daemon.

import { dataDirs, isSignInPath, namedSignIn } from "@faraday/sys";
import { existsSync, lstatSync, readFileSync, readdirSync, readlinkSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, resolve, sep } from "node:path";
import { defaultDataDir } from "./paths.ts";
import { redactSecretValues } from "./fenceFloor.ts";
import { isProtectedRead } from "./policy.ts";

/** ok: may be read, on this computer only. outside: not a place to read files from, such as /proc, a service socket or a missing file. */
export type ReadVerdict = "ok" | "secret" | "photo" | "outside";

export interface ReadRules {
  home?: string;
  /** Faraday's own data folder: chats, keys and settings. */
  dataDir?: string;
  /** True once the owner wants help with photos. */
  photos?: boolean;
}

/** Folders in the home folder that hold installed programs, so commands can use them. Everything else that starts with a dot
 *  stays hidden: that is where logins, keys, browser profiles, wallets and chat apps keep their data. */
export const HOME_PROGRAMS = [
  ".local/bin", ".local/lib", ".local/share/pipx", ".local/share/uv", ".local/share/pnpm", ".local/share/fnm", ".local/share/mise", ".local/share/applications",
  ".nvm", ".fnm", ".volta", ".bun", ".deno/bin", ".pyenv", ".rbenv", ".cargo/bin", ".cargo/registry", ".rustup", ".dotnet", ".sdkman", ".npm-global",
  ".cache/ms-playwright", ".cache/puppeteer",
];

/** Snap keeps each app's data, browsers and password managers included, in this folder. */
const APP_DATA_FOLDERS = new Set(["snap"]);
const SYSTEM_PLACES = ["/proc", "/sys", "/dev", "/run", "/var/run", "/tmp"];
const SECRET_NAME = /(^|[^a-z])(passw(or)?ds?|passphrases?|credentials?|secrets?|recovery[-_ ]?(codes?|keys?|phrases?)|backup[-_ ]?codes?|seed[-_ ]?(phrases?|words?)|(api|private|access)[-_ ]?keys?|auth[-_ ]?tokens?|emergency[-_ ]?kit|2fa|otp|authenticator)([^a-z]|$)/i;
const SECRET_FILE = /\.(kdbx?|1pux|opvault|agilekeychain|keychain|keystore|jks|ppk|gpg|asc|token|wallet|ovpn)$|^(wallet\.dat|shadow|gshadow|key4\.db|logins\.json|cookies(\.sqlite)?|login data)$/i;
/** Copies of settings and keys end up in backups, inside archives that cannot be checked. */
const BACKUP_FOLDER = /^backups?$/i;
const PHOTO_FOLDER = /^(pictures|photos|dcim|camera|camera roll|photo library|.*\.photoslibrary)$/i;
const PHOTO_FILE = /\.(jpe?g|heic|heif|raw|cr2|cr3|nef|arw|dng|orf|rw2)$/i;

export const within = (path: string, root: string): boolean => path === root || path.startsWith(root.endsWith(sep) ? root : root + sep);

/** Where a path really leads, following every link, also one that points at something not there yet. */
export function realTarget(path: string, depth = 0): string {
  const full = resolve(path);
  try {
    return realpathSync(full);
  } catch {
    // Not there, or a link to something not there. Follow what exists and keep the rest of the name.
  }
  if (depth > 20 || full === dirname(full)) return full;
  let link: string | null = null;
  try {
    link = readlinkSync(full);
  } catch {
    // not a link
  }
  if (link !== null) return realTarget(resolve(dirname(full), link), depth + 1);
  return join(realTarget(dirname(full), depth + 1), basename(full));
}

/** The folder the desktop calls Pictures, whatever its name is. */
function picturesFolder(home: string): string | null {
  try {
    const found = /^XDG_PICTURES_DIR="?(?:\$HOME\/)?([^"\n]+)"?/m.exec(readFileSync(join(home, ".config", "user-dirs.dirs"), "utf8"));
    const path = found ? resolve(home, found[1]) : home;
    return path === home ? null : path;
  } catch {
    return null;
  }
}

/** Judges a path by its name and place alone. `path` must already be a real path, with no links left in it. */
function judge(path: string, home: string, dataDir: string, pictures: string | null, photos: boolean): ReadVerdict {
  if (SYSTEM_PLACES.some((place) => within(path, place))) return "outside";
  if ([realTarget(dataDir), ...dataDirs()].some((data) => within(path, data))) return "secret";
  if (isSignInPath(path, home)) return "secret";
  let rest = path;
  if (within(path, home)) {
    rest = path.slice(home.length + 1);
    const program = HOME_PROGRAMS.some((folder) => within(rest, folder));
    const first = rest.split(sep)[0];
    if (!program && (first.startsWith(".") || APP_DATA_FOLDERS.has(first))) return "secret";
  } else if (within(path, "/root") || /^\/home\/[^/]+/.test(path)) {
    return "secret";
  }
  const parts = rest.split(sep).filter(Boolean);
  if (isProtectedRead(rest) || parts.some((part) => SECRET_NAME.test(part) || SECRET_FILE.test(part) || BACKUP_FOLDER.test(part) || part === ".gnupg")) return "secret";
  if (!photos && ((pictures && within(path, pictures)) || parts.some((part) => PHOTO_FOLDER.test(part)) || PHOTO_FILE.test(path))) return "photo";
  return "ok";
}

/** Judges a real path that may not exist yet, such as a file about to be written. */
export function placeVerdict(realPath: string, rules: ReadRules = {}): ReadVerdict {
  const home = realTarget(rules.home ?? homedir());
  return judge(realPath, home, realTarget(rules.dataDir ?? defaultDataDir()), picturesFolder(home), rules.photos === true);
}

/** May Faraday read this file, or look inside this folder? Follows links first and never opens anything. A missing path is "outside". */
export function readVerdict(absPath: string, rules: ReadRules = {}): ReadVerdict {
  if (!isAbsolute(absPath)) throw new RangeError(`readVerdict needs a full path: ${absPath}`);
  const home = realTarget(rules.home ?? homedir());
  const real = realTarget(absPath);
  const verdict = judge(real, home, realTarget(rules.dataDir ?? defaultDataDir()), picturesFolder(home), rules.photos === true);
  if (verdict !== "ok") return verdict;
  try {
    const stat = statSync(real);
    return stat.isFile() || stat.isDirectory() ? "ok" : "outside";
  } catch {
    return "outside";
  }
}

/** True for a file name that says it holds passwords or keys, such as ".env" or "passwords.txt". */
export const looksSecretName = (name: string): boolean => isProtectedRead(name) || SECRET_NAME.test(name) || SECRET_FILE.test(name);

/** Names that mean a sign-in, a key or a browser's logins wherever they stand, also written relative to a folder. */
const SIGN_IN_PATH = /(^|\/)(\.ssh|\.gnupg|\.aws|id_rsa|id_ed25519|\.credentials\.json|\.claude\.json|\.netrc|\.git-credentials|key4\.db|logins\.json|login data|cookies\.sqlite)(\/|$)/i;

/** The first word of a command that names a sign-in, key or browser-login file, or null. Such a command is refused, not
 *  asked about. This reads the text only and can be got round: the sandbox's hidden folders are what keeps the files. */
export function namedSecret(root: string, command: string, rules: ReadRules = {}): string | null {
  const home = rules.home ?? homedir();
  const words = command.replace(/\b[a-z][a-z0-9+.-]*:\/\/\S*/gi, " ").split(/[\s"'`;|&<>()=,]+/);
  for (const word of words) {
    // "HEAD:.claude.json" names the file as git stores it.
    if (SIGN_IN_PATH.test(word) || namedSignIn(word.slice(word.lastIndexOf(":") + 1))) return word;
    const full = word.replace(/^(~|\$HOME|\$\{HOME\})(?=\/|$)/, home);
    if (!isAbsolute(full)) continue;
    const real = realTarget(full);
    if (within(real, realTarget(root))) continue;
    // Outside the home folder a name that is not there is more likely an address or a pattern than a file.
    if (!within(real, realTarget(home)) && !existsSync(real)) continue;
    if (placeVerdict(real, { ...rules, photos: true }) === "secret") return word;
  }
  return null;
}

const HIDDEN = "(hidden)";
const NAMED_SECRET = String.raw`[\w-]*(?:passw(?:or)?d|passphrase|passcode|secret|token|api[-_ ]?key|private[-_ ]?key|access[-_ ]?key|recovery (?:code|key)|seed phrase)s?[\w-]*`;

/** Blanks out passwords, keys and tokens inside ordinary text, such as a note that holds a password. */
export function hideSecrets(text: string): string {
  return redactSecretValues(text).text
    .replace(/\b(sk-|gh[opusr]_|xox[abprs]-|glpat-|hf_|npm_)[A-Za-z0-9_-]{12,}/g, HIDDEN)
    .replace(/\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*/g, HIDDEN)
    .replace(/\b(Bearer|Basic)\s+[\w.~+/=-]{8,}/gi, `$1 ${HIDDEN}`)
    .replace(/(\b[a-z][a-z0-9+.-]*:\/\/[^\s:/@]*:)[^\s@/]+@/gi, `$1${HIDDEN}@`)
    // A name such as "wifi password", then ":" or "=", then the rest of the line, because a passphrase has spaces.
    .replace(new RegExp(String.raw`(${NAMED_SECRET}["']?[ \t]*(?:=|:)[ \t]*)(\S[^\n]*)`, "gi"), `$1${HIDDEN}`)
    .replace(new RegExp(String.raw`(\b${NAMED_SECRET}[ \t]+(?:is|was)[ \t]+)(\S+)`, "gi"), `$1${HIDDEN}`);
}

/** Names that Ollama lists as running on another machine, whatever they are called here. */
const runsElsewhere = new Set<string>();
const listed = (model: string): string => model.trim().toLowerCase().replace(/:latest$/, "");

export function noteOllamaModel(name: string, remote: boolean): void {
  if (remote) runsElsewhere.add(listed(name));
  else runsElsewhere.delete(listed(name));
}

/** True only when the text really stays on this computer. A "local" adapter can point at another machine, and Ollama runs
 *  models whose names end in "cloud" online although its address is this computer. */
export function isLocalModel(adapter: { kind: string; model: string; baseUrl?: string }): boolean {
  if (adapter.kind === "demo") return true;
  if (adapter.kind !== "local" || /[-:]cloud$/i.test(adapter.model.trim()) || runsElsewhere.has(listed(adapter.model))) return false;
  if (adapter.baseUrl === undefined) return true;
  try {
    const host = new URL(adapter.baseUrl).hostname.replace(/^\[|\]$/g, "").toLowerCase();
    return host === "localhost" || host === "::1" || /^127\.\d+\.\d+\.\d+$/.test(host);
  } catch {
    return false;
  }
}

/** Put in front of anything read outside the project. The send check below looks for it. */
export const PERSONAL_MARK = "[From outside the project. Stays on this computer.]";

/** The last check before text goes to a model. Every adapter that reaches the internet calls it. */
export function assertMaySend(adapter: { kind: string; model: string; baseUrl?: string }, messages: ReadonlyArray<{ content: string }>): void {
  if (isLocalModel(adapter) || !messages.some((message) => message.content.includes(PERSONAL_MARK))) return;
  throw new Error(`Not sent: this contains something read from your own files, and ${adapter.model} runs online. Use the Private route.`);
}

const MAX_ENTRIES = 60_000;
const MAX_HIDDEN = 1000;
const walked = new Map<string, { at: number; folders: Array<[string, number]>; hide: string[] }>();
const changedAt = (dir: string): number => {
  try {
    return statSync(dir).mtimeMs;
  } catch {
    return -1;
  }
};

/** Everything inside a folder that must be hidden before a command may see that folder. A folder too big to check in full is
 *  hidden where the check stopped, never shown unchecked. The answer is kept until any folder in it
 *  changes, because every command asks. */
export function hiddenInside(folder: string, rules: ReadRules = {}): string[] {
  const home = realTarget(rules.home ?? homedir());
  const dataDir = realTarget(rules.dataDir ?? defaultDataDir());
  const pictures = picturesFolder(home);
  const photos = rules.photos === true;
  const key = [folder, home, dataDir, photos].join("\n");
  const known = walked.get(key);
  if (known?.folders.every(([dir, at]) => at < known.at && changedAt(dir) === at)) return known.hide;
  const folders: Array<[string, number]> = [];
  // Folder times are a little coarse, so a folder changed just before this look is looked at again next time.
  const at = Date.now() - 50;
  const hide: string[] = [];
  const queue: Array<{ dir: string; project: boolean }> = [{ dir: folder, project: false }];
  let seen = 0;
  while (queue.length > 0) {
    const { dir, project } = queue.shift() as { dir: string; project: boolean };
    if (seen > MAX_ENTRIES || hide.length > MAX_HIDDEN) {
      if (queue.length + hide.length > MAX_HIDDEN * 2) {
        hide.splice(0, hide.length, folder);
        break;
      }
      hide.push(dir);
      continue;
    }
    let names: string[];
    folders.push([dir, changedAt(dir)]);
    try {
      names = readdirSync(dir);
    } catch {
      continue; // The owner's account cannot open it, so a command cannot either.
    }
    // JPG files inside a project are its artwork, not the owner's photos.
    const inProject = project || names.includes(".git") || names.includes("package.json");
    for (const name of names) {
      seen += 1;
      const full = join(dir, name);
      let stat;
      try {
        stat = lstatSync(full);
      } catch {
        continue;
      }
      // A link shows nothing by itself: what it leads to is judged where it really is.
      if (stat.isSymbolicLink()) continue;
      const verdict = judge(full, home, dataDir, pictures, photos);
      const artwork = verdict === "photo" && inProject && stat.isFile() && /\.jpe?g$/i.test(name);
      if ((verdict === "secret" || verdict === "photo") && !artwork) hide.push(full);
      else if (stat.isDirectory() && name !== "node_modules" && name !== ".git") queue.push({ dir: full, project: inProject });
      else if (!stat.isFile() && !stat.isDirectory()) hide.push(full);
    }
  }
  walked.set(key, { at, folders, hide });
  return hide;
}
