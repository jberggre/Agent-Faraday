// File-backed MCP server records and owner approvals, kept as config/mcp-servers.json.
// Records hold names only, never environment values. Approval is a hash of the exact spec, so
// any edit to command, args or env names makes a record unapproved until the owner approves again.
import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { addressProblem, approvalFacts, checkSpec, defaultHomePlaces, type HomePlaces } from "./mcpPolicy.ts";

const hashOf = (record: McpServerRecord): string => approvalFacts(record).hash;

export interface McpServerRecord {
  id: string;
  label: string;
  command: string;
  args: string[];
  envNames: string[];
  network: boolean;
  localAddresses?: string[];
  enabled: boolean;
  /** Set by the owner: the approval hash of the version whose results may go to online models. */
  publicHash?: string;
}

export interface McpServerInput {
  label: string;
  command: string;
  args: string[];
  envNames: string[];
  network?: boolean;
  localAddresses?: string[];
}

export interface McpServerPatch {
  label?: string;
  command?: string;
  args?: string[];
  envNames?: string[];
  network?: boolean;
  localAddresses?: string[];
}

export type McpResult = { ok: true } | { ok: false; reason: string };
export type McpAddResult = { ok: true; record: McpServerRecord } | { ok: false; reason: string };

const FILE_NAME = "mcp-servers.json";
const HASH_RE = /^[0-9a-f]{64}$/;

interface StoreFile {
  servers: McpServerRecord[];
  approvedHashes: string[];
}

export class McpStore {
  readonly file: string;
  /** The owner's home and the mcp-servers folder, used by the program rule at approval and start. */
  readonly places: HomePlaces;
  private servers: McpServerRecord[] = [];
  private approvedHashes: string[] = [];

  constructor(configDir: string, places: HomePlaces = defaultHomePlaces(configDir)) {
    this.file = join(configDir, FILE_NAME);
    this.places = places;
    this.load();
  }

  list(): McpServerRecord[] {
    return this.servers.map((record) => ({ ...record, args: [...record.args], envNames: [...record.envNames] }));
  }

  add(input: McpServerInput): McpAddResult {
    const record: McpServerRecord = {
      id: randomUUID().slice(0, 12),
      label: input.label.trim(),
      command: input.command,
      args: [...input.args],
      envNames: [...input.envNames],
      network: input.network === true,
      ...(input.localAddresses?.length ? { localAddresses: [...input.localAddresses] } : {}),
      enabled: false,
    };
    if (record.label === "") return { ok: false, reason: "Label must not be empty." };
    const badAddress = addressProblem(record.localAddresses ?? []);
    if (badAddress) return { ok: false, reason: badAddress };
    const verdict = checkSpec(record, this.servers.length);
    if (!verdict.ok) return verdict;
    this.servers.push(record);
    this.save();
    return { ok: true, record: this.list().find((r) => r.id === record.id) ?? record };
  }

  // Changes a record. Approval follows the spec hash, so a changed command, args or env names
  // leave the record unapproved, and the old hash is forgotten unless another record still uses it.
  update(id: string, patch: McpServerPatch): McpResult {
    const index = this.indexOf(id);
    if (index < 0) return { ok: false, reason: "No such server." };
    const before = this.servers[index];
    if (before === undefined) return { ok: false, reason: "No such server." };
    const next: McpServerRecord = {
      ...before,
      label: patch.label !== undefined ? patch.label.trim() : before.label,
      command: patch.command ?? before.command,
      args: patch.args !== undefined ? [...patch.args] : [...before.args],
      envNames: patch.envNames !== undefined ? [...patch.envNames] : [...before.envNames],
      network: patch.network ?? before.network,
      ...(patch.localAddresses !== undefined ? { localAddresses: [...patch.localAddresses] } : {}),
    };
    if (next.label === "") return { ok: false, reason: "Label must not be empty." };
    const badAddress = addressProblem(next.localAddresses ?? []);
    if (badAddress) return { ok: false, reason: badAddress };
    const others = this.servers.filter((_, i) => i !== index);
    const verdict = checkSpec(next, others.length);
    if (!verdict.ok) return verdict;
    const oldHash = hashOf(before);
    this.servers[index] = next;
    if (hashOf(next) !== oldHash && !this.servers.some((r) => hashOf(r) === oldHash)) {
      this.approvedHashes = this.approvedHashes.filter((h) => h !== oldHash);
    }
    this.save();
    return { ok: true };
  }

  remove(id: string): boolean {
    const index = this.indexOf(id);
    if (index < 0) return false;
    const [gone] = this.servers.splice(index, 1);
    if (gone !== undefined) {
      const hash = hashOf(gone);
      if (!this.servers.some((r) => hashOf(r) === hash)) {
        this.approvedHashes = this.approvedHashes.filter((h) => h !== hash);
      }
    }
    this.save();
    return true;
  }

  approve(id: string): McpResult {
    const record = this.find(id);
    if (record === undefined) return { ok: false, reason: "No such server." };
    const facts = approvalFacts(record);
    if (facts.resolvedPath === null) {
      return { ok: false, reason: `The command "${record.command}" was not found on PATH. Install it or give its full path.` };
    }
    const verdict = checkSpec(record, 0, facts.resolvedPath, this.places);
    if (!verdict.ok) return verdict;
    const hash = facts.hash;
    if (!this.approvedHashes.includes(hash)) {
      this.approvedHashes.push(hash);
      this.save();
    }
    return { ok: true };
  }

  isRecordApproved(id: string): boolean {
    const record = this.find(id);
    return record !== undefined && this.approvedHashes.includes(hashOf(record));
  }

  /** Public results may be sent to online models. It holds for this exact approved version only. */
  setPublic(id: string, value: boolean): McpResult {
    const record = this.servers.find((r) => r.id === id);
    if (record === undefined) return { ok: false, reason: "No such server." };
    if (value && !this.isRecordApproved(id)) return { ok: false, reason: "Approve this server before marking its results public." };
    if (value) record.publicHash = hashOf(record);
    else delete record.publicHash;
    this.save();
    return { ok: true };
  }

  isPublic(id: string): boolean {
    const record = this.find(id);
    return record?.publicHash !== undefined && record.publicHash === hashOf(record) && this.approvedHashes.includes(record.publicHash);
  }

  setEnabled(id: string, enabled: boolean): boolean {
    const record = this.servers.find((r) => r.id === id);
    if (record === undefined) return false;
    record.enabled = enabled;
    this.save();
    return true;
  }

  private find(id: string): McpServerRecord | undefined {
    return this.servers.find((r) => r.id === id);
  }

  private indexOf(id: string): number {
    return this.servers.findIndex((r) => r.id === id);
  }

  private load(): void {
    if (!existsSync(this.file)) return;
    let raw: unknown;
    try {
      raw = JSON.parse(readFileSync(this.file, "utf8"));
    } catch {
      return;
    }
    if (typeof raw !== "object" || raw === null) return;
    const data = raw as Partial<Record<keyof StoreFile, unknown>>;
    const servers = Array.isArray(data.servers) ? data.servers : [];
    this.servers = servers.flatMap((entry) => {
      const record = readRecord(entry);
      return record === null ? [] : [record];
    });
    const hashes = Array.isArray(data.approvedHashes) ? data.approvedHashes : [];
    this.approvedHashes = hashes.filter((h): h is string => typeof h === "string" && HASH_RE.test(h));
  }

  // Temp file, then rename. Only whitelisted fields are written, so an environment value can
  // never reach disk even if a caller smuggles one in.
  private save(): void {
    mkdirSync(join(this.file, ".."), { recursive: true });
    const data: StoreFile = {
      servers: this.servers.map((r) => ({
        id: r.id,
        label: r.label,
        command: r.command,
        args: [...r.args],
        envNames: [...r.envNames],
        network: r.network,
        ...(r.localAddresses?.length ? { localAddresses: [...r.localAddresses] } : {}),
        enabled: r.enabled,
        ...(r.publicHash ? { publicHash: r.publicHash } : {}),
      })),
      approvedHashes: [...this.approvedHashes],
    };
    const tmp = `${this.file}.${process.pid}.${randomUUID()}.tmp`;
    writeFileSync(tmp, `${JSON.stringify(data, null, 2)}\n`, { mode: 0o600 });
    chmodSync(tmp, 0o600);
    renameSync(tmp, this.file);
  }
}

function readRecord(entry: unknown): McpServerRecord | null {
  if (typeof entry !== "object" || entry === null) return null;
  const r = entry as Record<string, unknown>;
  const strings = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string");
  if (typeof r.id !== "string" || typeof r.label !== "string" || typeof r.command !== "string") return null;
  if (!strings(r.args) || !strings(r.envNames)) return null;
  return {
    id: r.id,
    label: r.label,
    command: r.command,
    args: r.args,
    envNames: r.envNames,
    network: r.network === true,
    ...(strings(r.localAddresses) && r.localAddresses.length > 0 ? { localAddresses: r.localAddresses } : {}),
    enabled: r.enabled === true,
    ...(typeof r.publicHash === "string" && HASH_RE.test(r.publicHash) ? { publicHash: r.publicHash } : {}),
  };
}
