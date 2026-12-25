// Owns the running MCP tool servers. A server starts only when the owner has switched it on, approved
// its exact command line, and the record still matches that approval at start time. Nothing starts at
// boot. stopAll() is the STOP control and also runs at daemon shutdown. Environment values reach spawn
// only for the names a record lists, and status() never carries them.
import { createMcpClient, type McpCallResult, type McpClient, type McpLimits, type McpProcess, type McpSpec, type McpState, type McpTool } from "./mcpClient.ts";
import { MAX_MCP_SERVERS, approvalFacts, checkSpec, type HomePlaces } from "./mcpPolicy.ts";
import type { McpResult, McpServerRecord, McpStore } from "./mcpStore.ts";

export interface McpSpawnRequest {
  spec: McpSpec;
  /** The approval fingerprint checked at start. The spawn checks it again. */
  approvedHash: string;
  /** Values for spec.envNames only. */
  env: Record<string, string>;
  network: boolean;
  localAddresses?: string[];
  workspaceRoot: string;
  places: HomePlaces;
}

export type McpSpawn = (request: McpSpawnRequest) => McpProcess;

export interface McpManagerOptions {
  store: McpStore;
  spawn: McpSpawn;
  /** Removes the given exact values from text. */
  scrub: (text: string, secrets: string[]) => string;
  workspaceRoot: string;
  passEnv: Record<string, string>;
  /** Optional resolver for secret env values (e.g. from SecretStore). Only requested envNames reach spawn. */
  resolveSecrets?: (envNames: string[]) => Record<string, string>;
  onChange?: () => void;
  limits?: Partial<McpLimits>;
}

export interface McpServerStatus {
  id: string;
  label: string;
  state: McpState;
  toolCount: number;
  reason: string | null;
  approved: boolean;
  enabled: boolean;
  /** True when the owner said its results may go to online models. */
  public: boolean;
  stderrTail: string;
  /** The approval fingerprint of the current record, or null when the command is not found. */
  hash: string | null;
  /** The exact text the owner approves: command line, network setting and resolved program. */
  approvalText: string;
  /** Variable names only; values are never stored or shown. */
  envNames: string[];
}

export interface McpToolEntry {
  /** The name the agent sees: mcp__<serverId>__<tool>. */
  name: string;
  serverId: string;
  serverLabel: string;
  toolName: string;
  description: string;
  inputSchema: unknown;
  running: boolean;
  public: boolean;
}

export interface McpManager {
  readonly store: McpStore;
  /** Faraday's mcp-servers folder: the only place under the owner's home where a server program may sit. */
  readonly serversDir: string;
  /** Removes every secret value passed to a server from text the owner or the model can see. */
  scrubText(text: string): string;
  start(id: string): Promise<McpResult>;
  stop(id: string): McpResult;
  stopAll(): void;
  remove(id: string): boolean;
  setPublic(id: string, value: boolean): McpResult;
  status(): McpServerStatus[];
  /** Every tool of every server started in this process, including stopped ones, so a call still gets an answer. */
  toolEntries(): McpToolEntry[];
  runningToolNames(): string[];
  callTool(serverId: string, toolName: string, args: unknown): Promise<McpCallResult>;
}

interface Entry {
  client: McpClient;
  // Set by the spawn wrapper when the sandbox refuses, so the owner sees why nothing started.
  failure: { message: string | null };
  tools: McpTool[];
}

const TOOL_NAME_RE = /^[A-Za-z0-9_-]{1,40}$/;
const SAFE_ARG_RE = /^[\w@%+=:,./-]+$/;
const TOOL_PREFIX = "mcp__";

export function exposedToolName(serverId: string, toolName: string): string {
  return `${TOOL_PREFIX}${serverId}__${toolName}`;
}

// The text the owner reviews before approving: the command line, the network setting and the real program.
export function approvalText(record: Pick<McpServerRecord, "command" | "args" | "network" | "localAddresses">, resolvedPath: string | null): string {
  return `Command: ${commandLine(record)}\nNetwork: ${record.network ? "on, the internet only" : "off"}\n${record.network && record.localAddresses?.length ? `May also reach on this computer or your network: ${record.localAddresses.join(", ")}\n` : ""}Resolved program: ${resolvedPath ?? "not found on PATH"}`;
}

// The exact command line the owner approves, quoted only where an argument would be ambiguous.
export function commandLine(record: Pick<McpServerRecord, "command" | "args">): string {
  return [record.command, ...record.args].map((part) => (SAFE_ARG_RE.test(part) ? part : JSON.stringify(part))).join(" ");
}

export function createMcpManager(options: McpManagerOptions): McpManager {
  const { store } = options;
  // Every value passed to any server is removed exactly, wherever it could appear in what the owner sees.
  const scrubText = (text: string): string => options.scrub(text, secretValues());
  const entries = new Map<string, Entry>();
  const changed = (): void => options.onChange?.();
  const fail = (reason: string): McpResult => ({ ok: false, reason });

  function secretValues(): string[] {
    const names = [...new Set(store.list().flatMap((record) => record.envNames))];
    const resolved = options.resolveSecrets ? options.resolveSecrets(names) : {};
    const values = names.flatMap((name) => [options.passEnv[name], resolved[name]]);
    return [...new Set(values.filter((value): value is string => typeof value === "string" && value !== ""))];
  }

  function recordOf(id: string): McpServerRecord | undefined {
    return store.list().find((record) => record.id === id);
  }

  function toolEntries(): McpToolEntry[] {
    const found: McpToolEntry[] = [];
    for (const [serverId, entry] of entries) {
      const label = recordOf(serverId)?.label ?? serverId;
      const running = entry.client.status().state === "running";
      const isPublic = store.isPublic(serverId);
      for (const tool of entry.tools) {
        found.push({
          name: exposedToolName(serverId, tool.name),
          serverId,
          serverLabel: label,
          toolName: tool.name,
          description: tool.description,
          inputSchema: tool.inputSchema,
          running,
          public: isPublic,
        });
      }
    }
    return found;
  }

  function runningCount(): number {
    return [...entries.values()].filter((entry) => entry.client.status().state !== "stopped").length;
  }

  async function start(id: string): Promise<McpResult> {
    const record = recordOf(id);
    if (record === undefined) return fail("No such server.");
    const existing = entries.get(id);
    if (existing !== undefined && existing.client.status().state !== "stopped") return fail("This server is already running or starting.");
    if (!store.isRecordApproved(id)) return fail("This server is not approved for its current command line, or it changed after approval. Approve it first.");
    if (!record.enabled) return fail("This server is switched off. Approve it to switch it on.");
    const spec: McpSpec = { command: record.command, args: [...record.args], envNames: [...record.envNames] };
    const verdict = checkSpec(spec, 0, approvalFacts(record).resolvedPath, store.places);
    if (!verdict.ok) return fail(verdict.reason);
    if (runningCount() >= MAX_MCP_SERVERS) return fail(`Only ${MAX_MCP_SERVERS} servers can run at once. Stop one first.`);

    const resolved = options.resolveSecrets ? options.resolveSecrets(record.envNames) : {};
    const env = pickEnv(record.envNames, { ...options.passEnv, ...resolved });
    const approvedHash = approvalFacts(record).hash;
    const failure: { message: string | null } = { message: null };
    const client = createMcpClient({
      spec,
      limits: options.limits,
      scrub: scrubText,
      onStatus: changed,
      spawn: (requested) => {
        try {
          return options.spawn({ spec: requested, approvedHash, env, network: record.network, localAddresses: record.localAddresses, workspaceRoot: options.workspaceRoot, places: store.places });
        } catch (error) {
          failure.message = error instanceof Error ? error.message : String(error);
          throw error;
        }
      },
    });
    const entry: Entry = { client, failure, tools: [] };
    entries.set(id, entry);
    changed();
    const result = await client.start();
    if (!result.ok) {
      changed();
      const detail = failure.message ?? client.status().reason ?? "unknown reason";
      return fail(`The server did not start: ${scrubText(detail)}`);
    }
    entry.tools = result.tools.filter((tool) => TOOL_NAME_RE.test(tool.name));
    changed();
    return { ok: true };
  }

  return {
    store,
    serversDir: store.places.serversDir,
    scrubText,
    start,
    stop(id: string): McpResult {
      if (recordOf(id) === undefined) return fail("No such server.");
      entries.get(id)?.client.stop();
      changed();
      return { ok: true };
    },
    stopAll(): void {
      for (const entry of entries.values()) entry.client.stop();
      changed();
    },
    setPublic(id: string, value: boolean): McpResult {
      const result = store.setPublic(id, value);
      changed();
      return result;
    },
    remove(id: string): boolean {
      if (!store.remove(id)) return false;
      entries.get(id)?.client.stop();
      entries.delete(id);
      changed();
      return true;
    },
    status(): McpServerStatus[] {
      return store.list().map((record) => {
        const entry = entries.get(record.id);
        const state: McpState = entry ? entry.client.status().state : "stopped";
        const reason = state === "running" ? null : (entry?.failure.message ?? entry?.client.status().reason ?? null);
        const facts = approvalFacts(record);
        return {
          id: record.id,
          label: record.label,
          state,
          hash: facts.resolvedPath === null ? null : facts.hash,
          approvalText: scrubText(approvalText(record, facts.resolvedPath)),
          envNames: [...record.envNames],
          toolCount: state === "running" ? (entry?.tools.length ?? 0) : 0,
          reason: reason === null ? null : scrubText(reason),
          approved: store.isRecordApproved(record.id),
          enabled: record.enabled,
          public: store.isPublic(record.id),
          stderrTail: entry ? scrubText(entry.client.stderrTail()) : "",
        };
      });
    },
    toolEntries,
    runningToolNames(): string[] {
      return toolEntries().filter((tool) => tool.running).map((tool) => tool.name);
    },
    callTool(serverId: string, toolName: string, args: unknown): Promise<McpCallResult> {
      const entry = entries.get(serverId);
      if (entry === undefined) return Promise.resolve({ ok: false, text: "The tool server is not known.", truncated: false });
      return entry.client.callTool(toolName, args);
    },
  };
}

function pickEnv(names: string[], passEnv: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of names) {
    const value = passEnv[name];
    if (value !== undefined) out[name] = value;
  }
  return out;
}
