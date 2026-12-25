import { createHash } from "node:crypto";
import { realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, join, resolve } from "node:path";
import type { McpSpec } from "./mcpClient.ts";
import { WINDOW_CONNECTORS } from "./windowConnectors.ts";

export const MAX_MCP_SERVERS = 12;

// Banned by name, anywhere in the command, an argument, or the real path the command resolves to.
const BANNED = ["freebuff", "deepai"];
const ENV_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;
// Names that change how a program starts or which code it loads. No owner setting may pass them.
const BLOCKED_ENV = new Set(["PATH", "HOME", "NODE_OPTIONS", "BASH_ENV", "ENV", "PYTHONSTARTUP", "RUBYOPT", "PERL5OPT"]);
// Programs that run arbitrary commands or refuse to be sandboxed as plain servers.
const SHELL_NAMES = new Set(["sh", "bash", "zsh", "dash", "env"]);

// Interpreters that run inline code: any argument matching one of these is refused.
const INLINE_FLAGS: Array<{ name: (program: string) => boolean; flag: RegExp }> = [
  { name: (p) => p === "node", flag: /^-[a-zA-Z]*[ep][a-zA-Z]*$|^--(eval|print)(=|$)/ },
  { name: (p) => /^python[0-9.]*$/.test(p), flag: /^-[a-zA-Z]*c[a-zA-Z]*$/ },
  { name: (p) => p === "perl", flag: /^-[a-zA-Z]*[eE][a-zA-Z]*$/ },
  { name: (p) => p === "ruby", flag: /^-[a-zA-Z]*e[a-zA-Z]*$/ },
  { name: (p) => p === "npx", flag: /^-c$|^--call(=|$)/ },
];

// Where the owner's home is and where Faraday's mcp-servers folder sits. A program whose real path is under
// home must sit under serversDir, because the sandbox hides home and binds only that folder back in.
export interface HomePlaces {
  home: string;
  serversDir: string;
}

export function defaultHomePlaces(configDir: string): HomePlaces {
  return { home: homedir(), serversDir: join(resolve(configDir, ".."), "mcp-servers") };
}

export function homeProgramRefusal(resolvedPath: string, places: HomePlaces): string | null {
  const home = realOrResolved(places.home);
  if (home === "" || home === "/") return null;
  const real = realOrResolved(resolvedPath);
  if (!isUnder(real, home)) return null;
  if (isUnder(real, realOrResolved(places.serversDir))) return null;
  return `Programs inside your home folder must be placed in the Faraday mcp-servers folder (${places.serversDir}) so the sandbox can run them.`;
}

function realOrResolved(path: string): string {
  if (path === "") return "";
  try {
    return realpathSync(path);
  } catch {
    return resolve(path);
  }
}

function isUnder(path: string, dir: string): boolean {
  if (dir === "") return false;
  return path === dir || path.startsWith(`${dir}/`);
}

export interface ApprovalSpec extends McpSpec {
  network?: boolean;
  /** "host:port" on this computer or the local network that the owner lets it reach. Only with network on. */
  localAddresses?: string[];
  /** The real path the command resolves to on this machine, or null when it is not found. */
  resolvedPath?: string | null;
}

// The approval fingerprint: command, arguments, env names, the network flag and the resolved program
// path. Changing any of them makes an approved record unapproved until the owner approves it again.
export function specHash(spec: ApprovalSpec): string {
  const sortedEnv = [...spec.envNames].sort();
  const allowed = [...(spec.localAddresses ?? [])].sort();
  // Left out when empty, so servers approved before there was such a list stay approved.
  const payload = JSON.stringify([spec.command, spec.args, sortedEnv, spec.network === true, spec.resolvedPath ?? null, ...(allowed.length > 0 ? [allowed] : [])]);
  return createHash("sha256").update(payload).digest("hex");
}

export function approvalFacts(record: ApprovalSpec): { resolvedPath: string | null; hash: string } {
  const resolvedPath = resolveCommand(record.command);
  return { resolvedPath, hash: specHash({ ...record, resolvedPath }) };
}

export function isApproved(spec: ApprovalSpec, approvedHashes: string[]): boolean {
  return approvedHashes.includes(specHash(spec));
}

// The real file a command names: a PATH lookup for a bare name, or the path itself. Null when nothing
// executable is there. Symlinks are followed, so the result is what would actually run.
export function resolveCommand(command: string): string | null {
  if (command.trim() === "") return null;
  const candidates = command.includes("/")
    ? [command]
    : (process.env.PATH ?? "")
        .split(":")
        .filter((dir) => dir !== "")
        .map((dir) => join(dir, command));
  for (const candidate of candidates) {
    try {
      const real = realpathSync(candidate);
      const info = statSync(real);
      if (info.isFile() && (info.mode & 0o111) !== 0) return real;
    } catch {
      // not at this place
    }
  }
  return null;
}

// Where the connector programs live on this machine, so the MCP sandbox can hide them.
export function wrapperInstallPaths(): string[] {
  const names = new Set<string>([...WINDOW_CONNECTORS, "deepai", "freebuff"]);
  const found = new Set<string>();
  for (const name of names) {
    const real = resolveCommand(name);
    if (real !== null) found.add(real);
  }
  return [...found];
}

/** Why a list of local addresses cannot be used, or null. */
export function addressProblem(addresses: string[]): string | null {
  if (addresses.length > 5) return "At most 5 local addresses.";
  const bad = addresses.find((entry) => !/^[a-z0-9.-]+:\d{1,5}$/i.test(entry) || Number(entry.split(":")[1]) > 65535 || Number(entry.split(":")[1]) < 1);
  return bad === undefined ? null : `"${bad}" is not an address like 127.0.0.1:11434 or printer.lan:80.`;
}

export function checkSpec(
  spec: McpSpec,
  existingCount: number,
  resolvedPath: string | null = resolveCommand(spec.command),
  places?: HomePlaces,
): { ok: true } | { ok: false; reason: string } {
  if (existingCount >= MAX_MCP_SERVERS) {
    return { ok: false, reason: `Server limit reached (max ${MAX_MCP_SERVERS}).` };
  }

  if (!spec.command || spec.command.trim().length === 0) {
    return { ok: false, reason: "Command must not be empty." };
  }

  const lowerCmd = spec.command.toLowerCase();
  const lowerArgs = spec.args.map((a) => a.toLowerCase());

  for (const banned of BANNED) {
    if (lowerCmd.includes(banned)) {
      return { ok: false, reason: `Command contains banned term "${banned}".` };
    }
    for (const arg of lowerArgs) {
      if (arg.includes(banned)) {
        return { ok: false, reason: `Argument contains banned term "${banned}".` };
      }
    }
  }

  if (resolvedPath !== null) {
    const lowerReal = resolvedPath.toLowerCase();
    for (const banned of BANNED) {
      if (lowerReal.includes(banned)) {
        return { ok: false, reason: `The command resolves to a path with the banned term "${banned}".` };
      }
    }
  }

  if (places !== undefined && resolvedPath !== null) {
    const refusal = homeProgramRefusal(resolvedPath, places);
    if (refusal !== null) return { ok: false, reason: refusal };
  }

  const programs = [basename(spec.command), resolvedPath === null ? "" : basename(resolvedPath)].map((name) => name.toLowerCase());
  for (const program of programs) {
    if (program !== "" && SHELL_NAMES.has(program)) {
      return { ok: false, reason: `"${program}" runs shell commands. Name the server program itself.` };
    }
    for (const rule of INLINE_FLAGS) {
      if (program === "" || !rule.name(program)) continue;
      if (spec.args.some((arg) => rule.flag.test(arg))) {
        return { ok: false, reason: `"${program}" with inline code (-e, -c, -p or --eval) is refused. Point it at a script file.` };
      }
    }
  }

  for (const env of spec.envNames) {
    if (!ENV_NAME_RE.test(env)) {
      return { ok: false, reason: `Invalid env name "${env}".` };
    }
    if (BLOCKED_ENV.has(env) || env.startsWith("LD_")) {
      return { ok: false, reason: `Env name "${env}" can change how programs run, so it cannot be passed.` };
    }
  }

  return { ok: true };
}
