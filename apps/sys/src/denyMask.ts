// Builds the bwrap arguments that hide denied paths inside a sandbox that starts from a read-only
// root. A folder gets an empty tmpfs over it, a file gets /dev/null bound over it. Each path is
// resolved with realpath first and the real target is masked, so a symlink cannot lead a reader around
// the mask. The given path is masked too when it is not reached through a symlink; when it is, bwrap
// refuses a symlink as a mount point, and every read through the link lands on the masked real target.
// Only a path that does not exist at all is skipped; a dangling symlink is refused.
// These arguments must come after every other bind, or a later bind of a parent folder undoes them.

import { existsSync, lstatSync, readdirSync, realpathSync, statSync } from "node:fs";
import { homedir, userInfo } from "node:os";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";

export const DATA_DIR_DENY_NAMES = [
  "desktop",
  "secrets.json",
  "control.token",
  "control.json",
  "faraday.db",
  "faraday.db-wal",
  "faraday.db-shm",
  "ledger.db",
  "ledger.db-wal",
  "ledger.db-shm",
  "backups",
  "artifacts",
  "attachments",
  "attachments-work",
  "daemon.log",
  "STOP",
  "config",
] as const;

// The one list of where sign-ins, keys and browser logins are kept. File tools, searches, copies for helpers, git, commands
// and plugins all go by it: nothing Faraday starts is shown these, also when the project folder holds them. Only the
// helper that owns one sees it, through binds of its own.

// Where browsers keep what pages stored. Faraday's key is there once a browser is let in.
const BROWSER_STORES = [
  ".config/google-chrome", ".config/google-chrome-beta", ".config/google-chrome-unstable", ".config/chromium", ".config/BraveSoftware",
  ".config/microsoft-edge", ".config/vivaldi", ".config/opera", ".mozilla", ".var/app", "snap/firefox", "snap/chromium", "snap/brave",
];

// Places in a home folder. A project's own file of the same name (its .npmrc, say) is not one of these.
const HOME_SIGN_INS = [
  // AI helpers. .config/Claude is the desktop app's sign-in and cookies.
  ".claude/.credentials.json", ".claude/backups", ".config/Claude", ".gemini", ".antigravity", ".agy", ".config/antigravity",
  ".cache/antigravity", ".local/share/antigravity", ".local/state/antigravity", ".codex", ".copilot", ".config/github-copilot",
  ".config/opencode", ".local/share/opencode", ".qwen", ".hermes", ".cache/huggingface/token", ".cache/huggingface/stored_tokens", ".huggingface",
  // Keys and cloud accounts.
  ".ssh", ".gnupg", ".aws", ".azure", ".config/gcloud", ".kube", ".docker/config.json", ".oci", ".config/doctl", ".config/rclone",
  ".terraform.d/credentials.tfrc.json", ".vault-token", ".boto", ".s3cfg",
  // Code hosts, package registries and databases.
  ".config/gh", ".config/hub", ".config/glab-cli", ".netrc", ".git-credentials", ".config/git/credentials", ".npmrc", ".yarnrc.yml",
  ".pypirc", ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials", ".m2/settings.xml", ".gradle/gradle.properties",
  ".composer/auth.json", ".config/composer/auth.json", ".nuget/NuGet/NuGet.Config", ".pgpass", ".my.cnf",
  ".config/netlify", ".config/vercel", ".local/share/com.vercel.cli", ".wrangler", ".config/.wrangler", ".config/ngrok", ".ngrok2", ".config/configstore",
  // Keyrings, password managers, mail and chat apps.
  ".local/share/keyrings", ".local/share/kwalletd", ".password-store", ".config/Bitwarden", ".config/Bitwarden CLI", ".config/1Password",
  ".config/op", ".config/keepassxc", ".thunderbird", ".config/evolution", ".local/share/evolution", ".config/goa-1.0",
  ".config/Signal", ".config/Slack", ".config/discord",
  ...BROWSER_STORES,
];

/** Names that mean a sign-in wherever they stand, such as in a copy of a home folder kept inside a project. */
const SIGN_IN_NAMES = /(^|\/)(\.claude\.json[^/]*|\.claude\/(\.credentials\.json[^/]*|backups)|\.credentials\.json|\.netrc|\.git-credentials|key4\.db|logins\.json|login data|cookies\.sqlite)(\/|$)/i;

export const namedSignIn = (path: string): boolean => SIGN_IN_NAMES.test(path.replaceAll("\\", "/"));

const under = (path: string, place: string): boolean => path === place || path.startsWith(`${place}/`);

/** The listed places for a home folder, as typed. Tools whose folder was moved by a setting are followed there. */
function signInCandidates(home: string): string[] {
  const out = HOME_SIGN_INS.map((path) => join(home, path));
  if (home === homedir()) {
    const { XDG_CONFIG_HOME: config, CLAUDE_CONFIG_DIR: claude } = process.env;
    if (config && isAbsolute(config)) out.push(...HOME_SIGN_INS.filter((path) => path.startsWith(".config/")).map((path) => join(config, path.slice(8))));
    if (claude && isAbsolute(claude)) out.push(join(claude, ".credentials.json"), join(claude, "backups"));
  }
  return out;
}

export function browserStorePaths(home: string = homedir()): string[] {
  return BROWSER_STORES.map((path) => join(home, path)).filter((path) => existsSync(path));
}

/** What follows a listed name in a copy of it, as in ".claude.json.backup" or ".aws.old". */
const COPY_END = /^(\.|~|[-_ ]\(?(bak|backup|old|orig|copy)\b)/i;
const isCopyOf = (name: string, of: string): boolean => name === of || (name.startsWith(of) && COPY_END.test(name.slice(of.length)));

/** The listed places and copies of them that are there, where they really lead. */
export function signInPlaces(home: string = homedir()): string[] {
  const folders = new Map<string, string[]>();
  const namesIn = (dir: string): string[] => {
    let names = folders.get(dir);
    if (!names) {
      try {
        names = readdirSync(dir);
      } catch {
        names = [];
      }
      folders.set(dir, names);
    }
    return names;
  };
  const found = [...signInCandidates(home), join(home, ".claude.json")].flatMap((path) => namesIn(dirname(path)).filter((name) => isCopyOf(name, basename(path))).map((name) => join(dirname(path), name)));
  // A dangling link has nothing to hide.
  return [...new Set(found.filter((path) => existsSync(path)).map((path) => realpathSync(path)))];
}

/** Is this real path (no links left in it) a sign-in, a key or a browser's logins, or inside one? */
export function isSignInPath(real: string, home?: string): boolean {
  if (namedSignIn(real)) return true;
  const homes = home ? [home] : [...new Set([homedir(), userInfo().homedir])];
  const inCopy = (place: string): boolean => real.startsWith(place) && COPY_END.test(real.slice(place.length));
  return homes.some((own) => [...signInCandidates(own), ...signInCandidates(realOf(own))].some((place) => under(real, place) || inCopy(place)) || signInPlaces(own).some((place) => under(real, place)));
}

export function dataDirDenyPaths(dataDir: string): string[] {
  return DATA_DIR_DENY_NAMES.map((name) => join(dataDir, name));
}

export function denyMaskArgs(paths: readonly string[], keep: (target: string) => boolean = () => true): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const raw of paths) {
    if (!isAbsolute(raw)) throw new RangeError(`denied path must be absolute: ${raw}`);
    const given = resolve(raw);
    let real: string;
    try {
      real = realpathSync(given);
    } catch {
      if (existsAsLink(given)) throw new Error(`denied path is a dangling symlink and is refused: ${given}`);
      continue;
    }
    const isDir = statSync(real).isDirectory();
    // given === real when no symlink is on the way, so masking real masks the given path as well.
    if (seen.has(real) || !keep(real)) continue;
    seen.add(real);
    if (isDir) out.push("--tmpfs", real);
    else out.push("--ro-bind", "/dev/null", real);
  }
  return out;
}

function existsAsLink(path: string): boolean {
  try {
    return lstatSync(path).isSymbolicLink();
  } catch {
    return false;
  }
}

const registered = new Set<string>();

/** A running Faraday names its data folder here, so it is kept out of reach however it was chosen. */
export const protectDataDir = (dir: string): void => void registered.add(resolve(dir));

/** Where a path really leads, also when its end does not exist yet. */
function realOf(path: string): string {
  try {
    return realpathSync(path);
  } catch {
    const up = dirname(path);
    return up === path ? path : join(realOf(up), basename(path));
  }
}

/** Every folder that holds a Faraday's key, records and settings: this one's, and the usual place, so that a second
 *  copy kept elsewhere can't reach the first. The account's own home counts too, when HOME points somewhere else. */
export function dataDirs(): string[] {
  const usual = [homedir(), userInfo().homedir].map((home) => join(home, ".local", "share", "faraday", "v2"));
  const xdg = process.env.XDG_DATA_HOME ? [join(process.env.XDG_DATA_HOME, "faraday", "v2")] : [];
  const chosen = process.env.FARADAY_HOME ? [resolve(process.env.FARADAY_HOME)] : [];
  return [...new Set([...registered, ...chosen, ...xdg, ...usual].map(realOf))];
}
