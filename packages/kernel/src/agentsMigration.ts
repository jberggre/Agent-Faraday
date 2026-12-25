// Add-only migration of agents.json. Older installs froze each built-in role's tool list,
// so tools added to the defaults later never reached them. agents.json stays a bare array
// (older builds read it unchanged after a rollback). The defaults version lives in a separate
// defaults-version.json: missing or invalid = 0, written only after a successful migration.
// Each version adds only read-only tools, runs once per file, keeps a byte backup, and leaves
// a migration note that can be acknowledged or undone.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { AgentRole } from "@faraday/protocol";

export const CURRENT_DEFAULTS_VERSION = 2;

export const AGENTS_FILE = "agents.json";
export const DEFAULTS_VERSION_FILE = "defaults-version.json";
export const MIGRATION_NOTES_FILE = "migration-notes.json";

// Only these tools may ever be added by the migration. No tool that writes without asking is listed here:
// memory_add, remind and schedule_task are asked about every time, whatever the access setting.
export const READ_ONLY_TOOLS: ReadonlySet<string> = new Set([
  "fs_list",
  "fs_read",
  "fs_read_range",
  "fs_outline",
  "fs_search",
  "memory_search",
  "git_status",
  "git_diff",
  "git_log",
  "memory_add",
  "remind",
  "schedule_task",
]);

// Tools added per defaults version. Each one is applied only to built-in roles whose
// current default list contains it.
export const DEFAULTS_MIGRATION_TOOLS: Readonly<Record<number, readonly string[]>> = {
  1: ["fs_outline", "fs_read_range"],
  2: ["memory_search", "memory_add", "remind", "schedule_task"],
};

export interface AddedTools {
  role: string;
  tools: string[];
}

export interface MigrationPlan {
  agents: AgentRole[];
  added: AddedTools[];
}

export interface DefaultsVersionState {
  defaultsVersion: number;
  undone: boolean;
}

export interface MigrationNote {
  version: number;
  added: AddedTools[];
  backupPath: string;
  acknowledged: boolean;
}

// Returns the roles for a bare array, or null for anything else so the caller leaves the file alone.
export function parseAgentsFile(text: string): AgentRole[] | null {
  const data: unknown = JSON.parse(text);
  return Array.isArray(data) ? (data as AgentRole[]) : null;
}

export function serializeAgents(agents: AgentRole[]): string {
  return JSON.stringify(agents, null, 2);
}

// Returns null when the file is missing or invalid; the caller treats that as version 0.
export function readDefaultsVersion(configDir: string): DefaultsVersionState | null {
  const path = join(configDir, DEFAULTS_VERSION_FILE);
  if (!existsSync(path)) return null;
  try {
    const data = JSON.parse(readFileSync(path, "utf8")) as { defaultsVersion?: unknown; undone?: unknown };
    if (typeof data.defaultsVersion !== "number" || !Number.isInteger(data.defaultsVersion) || data.defaultsVersion < 0) {
      return null;
    }
    return { defaultsVersion: data.defaultsVersion, undone: data.undone === true };
  } catch {
    return null;
  }
}

export function writeDefaultsVersion(configDir: string, state: DefaultsVersionState): void {
  writeFileSync(join(configDir, DEFAULTS_VERSION_FILE), JSON.stringify(state, null, 2));
}

// Pure planner. Returns copies of the roles with the eligible tools appended.
export function planDefaultsMigration(
  agents: AgentRole[],
  fromVersion: number,
  builtins: AgentRole[],
  table: Readonly<Record<number, readonly string[]>> = DEFAULTS_MIGRATION_TOOLS,
  target: number = CURRENT_DEFAULTS_VERSION,
): MigrationPlan {
  const next = agents.map((role) => ({ ...role, tools: Array.isArray(role.tools) ? [...role.tools] : role.tools }));
  const addedBy = new Map<string, string[]>();
  for (let version = fromVersion + 1; version <= target; version++) {
    for (const tool of table[version] ?? []) {
      if (!READ_ONLY_TOOLS.has(tool)) continue;
      for (const role of next) {
        const builtin = builtins.find((entry) => entry.id === role.id);
        if (!builtin || !builtin.tools.includes(tool)) continue;
        if (!Array.isArray(role.tools) || role.tools.includes(tool)) continue;
        role.tools.push(tool);
        const list = addedBy.get(role.id) ?? [];
        list.push(tool);
        addedBy.set(role.id, list);
      }
    }
  }
  const added: AddedTools[] = [];
  for (const [role, tools] of addedBy) added.push({ role, tools });
  return { agents: next, added };
}

export function readMigrationNote(configDir: string): MigrationNote | null {
  const path = join(configDir, MIGRATION_NOTES_FILE);
  if (!existsSync(path)) return null;
  try {
    return JSON.parse(readFileSync(path, "utf8")) as MigrationNote;
  } catch {
    return null;
  }
}

export function writeMigrationNote(configDir: string, note: MigrationNote): void {
  writeFileSync(join(configDir, MIGRATION_NOTES_FILE), JSON.stringify(note, null, 2));
}

export interface MigrationResult {
  agents: AgentRole[];
  defaultsVersion: number;
  note: MigrationNote | null;
}

// Runs the migration for one loaded file. Returns null when nothing was changed, because the
// backup could not be written or agents.json could not be rewritten. When nothing needs adding,
// agents.json is left as it is: no backup and no note, only the version is stamped.
export function runDefaultsMigration(
  configDir: string,
  raw: Buffer,
  agents: AgentRole[],
  fromVersion: number,
  builtins: AgentRole[],
  now: Date = new Date(),
): MigrationResult | null {
  const plan = planDefaultsMigration(agents, fromVersion, builtins);
  if (plan.added.length === 0) {
    stampCurrent(configDir, false);
    return { agents: plan.agents, defaultsVersion: CURRENT_DEFAULTS_VERSION, note: null };
  }

  const stamp = now.toISOString().replace(/[:.]/g, "-");
  const backupPath = join(configDir, `${AGENTS_FILE}.bak-before-defaults-v${CURRENT_DEFAULTS_VERSION}-${stamp}`);
  try {
    writeFileSync(backupPath, raw, { flag: "wx" });
  } catch {
    return null;
  }

  try {
    writeFileSync(join(configDir, AGENTS_FILE), serializeAgents(plan.agents));
  } catch {
    return null;
  }

  const note: MigrationNote = { version: CURRENT_DEFAULTS_VERSION, added: plan.added, backupPath, acknowledged: false };
  try {
    writeMigrationNote(configDir, note);
  } catch {
    // The migration itself succeeded; the note is best effort.
  }
  stampCurrent(configDir, false);
  return { agents: plan.agents, defaultsVersion: CURRENT_DEFAULTS_VERSION, note };
}

function stampCurrent(configDir: string, undone: boolean): void {
  try {
    writeDefaultsVersion(configDir, { defaultsVersion: CURRENT_DEFAULTS_VERSION, undone });
  } catch {
    // Best effort: an unstamped file is migrated again only if its tools are still missing.
  }
}

// Restores the exact backup bytes to agents.json. Returns the restored roles, or null.
export function restoreMigrationBackup(configDir: string, note: MigrationNote): AgentRole[] | null {
  try {
    const bytes = readFileSync(note.backupPath);
    const roles = parseAgentsFile(bytes.toString("utf8"));
    if (!roles) return null;
    writeFileSync(join(configDir, AGENTS_FILE), bytes);
    return roles;
  } catch {
    return null;
  }
}
