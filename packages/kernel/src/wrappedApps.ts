// Safe wrapping contract for apps that cannot run headlessly.
// The default is user handoff: Faraday prepares context and records a receipt,
// but the owner operates the app. Automation is off unless a manifest allows it
// and the owner gives a time-boxed grant.

import { execFileSync, spawn } from "node:child_process";
import { trackStarted } from "@faraday/sys";
import type { ChildProcessWithoutNullStreams, SpawnOptions } from "node:child_process";
import { readdirSync, statSync } from "node:fs";
import type { Dirent } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import type {
  AutonomyState,
  HandoffRecord,
  WrappedAppGrant,
  WrappedAppInfo,
  WrappedAppManifest,
  WrappedAppReceipt,
  WrappedAppTier,
} from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import type { Store } from "./store.ts";
import { OutputBuffer, RawBuffer, WindowAttention } from "./wrappedOutput.ts";
import { WINDOW_CONNECTORS } from "./windowConnectors.ts";
import type { WindowConnector } from "./windowConnectors.ts";
import type { WindowAttentionState } from "./wrappedOutput.ts";

export interface WrappedAppDeps {
  store: Store;
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => void;
  emit: (sessionId: string, runId: string | undefined, type: "app.granted" | "app.revoked" | "app.handoff" | "app.receipt", data: Record<string, unknown>) => void;
  autonomyState: () => AutonomyState;
  fenceText: (text: string) => { blocked: boolean; reason: string };
  /** Injected in unit tests so no real shell starts. Defaults to child_process.spawn. */
  spawnPty?: (command: string, args: string[], options: SpawnOptions) => ChildProcessWithoutNullStreams;
}

/** Windowed connectors: Faraday opens a plain bash shell for them and never launches their binaries. */
export { WINDOW_CONNECTORS };
export type { WindowConnector };

export interface WindowOptions {
  cwd?: string;
}

export interface WindowState {
  handoffId: string;
  connectorId: WindowConnector;
  cwd: string;
  buffer: OutputBuffer;
  raw: RawBuffer;
  watch: WindowAttention;
}

export interface WindowListItem {
  id: string;
  connectorId: WindowConnector;
  cwd: string;
  state: "open" | "closed";
  actions: Array<"reopen">;
}

export interface WindowReadResult {
  id: string;
  connectorId: WindowConnector;
  cwd: string;
  status: "open" | "closed";
  text: string;
  next: number;
  truncated: boolean;
  /** Raw output with terminal codes, for the xterm view. Redacted, same as the plain text. */
  raw: string;
  rawNext: number;
  attention: WindowAttentionState | null;
}

const MAX_INPUT_CHARS = 4_000;
/** Bounds for the owner's terminal size. Anything outside these is refused. */
const SIZE_LIMITS = { minCols: 20, maxCols: 500, minRows: 5, maxRows: 200 } as const;
const WINDOW_GRANT_MINUTES = 120;
/** A window process that ignores SIGTERM gets SIGKILL this long after the stop. */
const KILL_AFTER_MS = 2_000;
const SECRET_NAME = /(KEY|TOKEN|SECRET|PASSWORD|COOKIE)/i;
const REDACTED = "[redacted]";

/** Values of the daemon's own secret-looking variables, long enough to matter. */
function secretValues(): string[] {
  return Object.entries(process.env)
    .filter((entry): entry is [string, string] => SECRET_NAME.test(entry[0]) && typeof entry[1] === "string" && entry[1].length >= 8)
    .map(([, value]) => value)
    .sort((a, b) => b.length - a.length);
}

/** Replaces the daemon's secret values in text that is about to be stored or shown. */
export function redactSecrets(text: string): string {
  let out = text;
  for (const value of secretValues()) out = out.split(value).join(REDACTED);
  return out;
}

/** Signals the whole process group of a detached child, so background jobs die too. */
function signalGroup(child: ChildProcessWithoutNullStreams, signal: NodeJS.Signals): void {
  if (child.pid !== undefined) {
    try {
      process.kill(-child.pid, signal);
      return;
    } catch {
      // No such group, or not a group leader: fall through to the child itself.
    }
  }
  try {
    child.kill(signal);
  } catch {
    // already gone
  }
}

/** Signals one pid. The window shell is a session leader, so its jobs are not in our process group. */
function signalPid(pid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(pid, signal);
  } catch {
    // already gone
  }
}

/** Every descendant of a pid, found through the process table. Taken before the shell exits, because orphans are reparented. */
function descendantPids(root: number): number[] {
  let table: string;
  try {
    table = execFileSync("ps", ["-A", "-o", "pid=,ppid="], { encoding: "utf8", timeout: 2_000 });
  } catch {
    return [];
  }
  const children = new Map<number, number[]>();
  for (const line of table.split("\n")) {
    const [pid, ppid] = line.trim().split(/\s+/).map(Number);
    if (!Number.isFinite(pid) || !Number.isFinite(ppid)) continue;
    children.set(ppid, [...(children.get(ppid) ?? []), pid]);
  }
  const found: number[] = [];
  const queue = [root];
  while (queue.length > 0) {
    const next = queue.shift() as number;
    for (const child of children.get(next) ?? []) {
      found.push(child);
      queue.push(child);
    }
  }
  return found;
}

/**
 * The terminal device (/dev/pts/N or /dev/ttysNNN) that a window's shell uses. `script` owns the
 * pty; the shell under it is the first descendant with a controlling terminal.
 */
function ptyDeviceFor(root: number): string | null {
  for (const pid of [root, ...descendantPids(root)]) {
    let tty = "";
    try {
      tty = execFileSync("ps", ["-o", "tty=", "-p", String(pid)], { encoding: "utf8", timeout: 2_000 }).trim();
    } catch {
      continue;
    }
    if (/^(pts\/\d+|ttys\d+)$/.test(tty)) return `/dev/${tty}`;
  }
  return null;
}

/**
 * Length of the end of `text` that could be the start of a secret. That tail is held back
 * until the next chunk, so a secret split across two chunks is redacted whole. Usually 0.
 */
function heldTailLength(text: string): number {
  let hold = 0;
  for (const secret of secretValues()) {
    for (let k = Math.min(secret.length - 1, text.length); k > hold; k--) {
      if (text.endsWith(secret.slice(0, k))) {
        hold = k;
        break;
      }
    }
  }
  return hold;
}

/** The grant that lets one window take owner input. It is scoped to that window's id only. */
function windowGrantAppId(handoffId: string): string {
  return `window:${handoffId}`;
}

/**
 * The input barrier for wrapped windows. Only keystrokes from the owner's own browser are accepted.
 * Anything Faraday itself produces (agent, subagent, scheduler, any other source) is refused,
 * so Faraday can never type into a Freebuff or DeepAI Code window.
 */
export function acceptWindowInput(source: string, windowId: string, data: string): boolean {
  return source === "owner-browser" && typeof windowId === "string" && windowId.length > 0 && typeof data === "string";
}

/** Lists files under a workspace for the prompt picker. Dot entries (.env, .ssh, .git) and dependency folders are never listed. */
export function listWorkspaceFiles(root: string, limit = 500): string[] {
  const found: string[] = [];
  const walk = (dir: string, depth: number, prefix: string): void => {
    if (depth > 4 || found.length >= limit) return;
    let entries: Dirent<string>[];
    try {
      entries = readdirSync(dir, { withFileTypes: true, encoding: "utf8" });
    } catch {
      return;
    }
    entries.sort((a, b) => String(a.name).localeCompare(String(b.name)));
    for (const entry of entries) {
      const name = String(entry.name);
      if (name.startsWith(".") || name === "node_modules") continue;
      const rel = prefix ? `${prefix}/${name}` : name;
      const full = join(dir, name);
      if (entry.isDirectory()) walk(full, depth + 1, rel);
      else if (entry.isFile() && statSync(full).isFile()) found.push(rel);
      if (found.length >= limit) return;
    }
  };
  walk(resolve(root), 0, "");
  return found;
}

export interface HandoffInput {
  url?: string;
  command?: string;
  open?: boolean;
  workspace?: string;
}

export interface HandoffProof {
  ok: boolean;
  appId: string;
  detail: string;
  receipt: WrappedAppReceipt;
}

const HANDOFF_COMMANDS = new Set(["sh", "bash", "node", "python3", "python"]);

function openInBrowser(url: string): string {
  if (process.env.FARADAY_NO_BROWSER === "1") return "Browser launch skipped (FARADAY_NO_BROWSER=1).";
  const command = process.platform === "darwin" ? "open" : process.platform === "win32" ? "cmd" : "xdg-open";
  const args = process.platform === "win32" ? ["/c", "start", "", url] : [url];
  try {
    const child = spawn(command, args, { detached: true, stdio: "ignore" });
    child.on("error", () => {
      // The OS opener may be absent in a headless session; the handoff record stays honest.
    });
    child.unref();
    return `Requested the OS browser opener (${command}) for the URL.`;
  } catch (error) {
    return `Could not request the OS browser opener: ${error instanceof Error ? error.message : String(error)}`;
  }
}

function manifest(
  id: string,
  name: string,
  tier: WrappedAppTier,
  policyNote: string,
  options: Partial<WrappedAppManifest> = {},
): WrappedAppManifest {
  return {
    id,
    name,
    tier,
    policyNote,
    authState: "user-session",
    allowedActions: ["handoff"],
    rateLimitPerMinute: 0,
    approvalRule: "user-only",
    killSwitch: "STOP",
    dataClasses: ["workspace"],
    proofCommand: `faraday apps prove ${id}`,
    automationAllowed: false,
    note: "",
    ...options,
  };
}

export function defaultWrappedApps(): WrappedAppManifest[] {
  return [
    manifest("freebuff", "Freebuff CLI", "user-handoff", "Freebuff free mode is for a person typing in a terminal. Automated requests earn account strikes, so Faraday never launches it.", {
      note: "Use Freebuff by hand in your own terminal. Faraday can prepare a prompt and keep a record, but it does not type for you.",
      proofCommand: "faraday apps prove freebuff",
    }),
    manifest("gemini-web", "Gemini web", "browser-cdp", "Web automation needs a policy review first. The old v1 browser-control driver is not enabled in v2.", {
      note: "User handoff only until the policy review and live proof pass. No hidden browser, no credential extraction, no CAPTCHA bypass.",
      allowedActions: ["handoff"],
    }),
    manifest("copilot-web", "GitHub Copilot web", "browser-cdp", "Web automation needs a policy review first. The old v1 browser-control driver is not enabled in v2.", {
      note: "User handoff only until the policy review and live proof pass.",
      allowedActions: ["handoff"],
    }),
    manifest("claude-code", "Claude Code", "headless-cli", "Use the checked command-line helper; its review check must pass before it gets work.", {
      authState: "user-session",
      allowedActions: ["delegate", "handoff"],
      rateLimitPerMinute: 6,
      approvalRule: "per-action",
      automationAllowed: true,
      note: "Headless helper path. Run faraday fleet prove claude first.",
      proofCommand: "faraday fleet prove claude",
    }),
    manifest("antigravity", "Antigravity CLI", "headless-cli", "Use the checked command-line helper; its review check must pass before it gets work.", {
      allowedActions: ["delegate", "handoff"],
      rateLimitPerMinute: 6,
      approvalRule: "per-action",
      automationAllowed: true,
      note: "Headless helper path. Run faraday fleet prove agy first.",
      proofCommand: "faraday fleet prove agy",
    }),
    manifest("opencode", "OpenCode", "headless-cli", "Use the checked command-line helper; its review check must pass before it gets work.", {
      allowedActions: ["delegate", "handoff"],
      rateLimitPerMinute: 6,
      approvalRule: "per-action",
      automationAllowed: true,
      note: "Headless helper path. Run faraday fleet prove opencode first.",
      proofCommand: "faraday fleet prove opencode",
    }),
    manifest("codex", "OpenAI Codex CLI", "headless-cli", "Use the checked command-line helper; its review check must pass before it gets work.", {
      allowedActions: ["delegate", "handoff"],
      rateLimitPerMinute: 6,
      approvalRule: "per-action",
      automationAllowed: true,
      note: "Headless helper path. Run faraday fleet prove codex first.",
      proofCommand: "faraday fleet prove codex",
    }),
    manifest("hermes", "Hermes Agent", "headless-cli", "Use the checked command-line helper; its review check must pass before it gets work.", {
      allowedActions: ["delegate", "handoff"],
      rateLimitPerMinute: 6,
      approvalRule: "per-action",
      automationAllowed: true,
      note: "Headless helper path. Run faraday fleet prove hermes first.",
      proofCommand: "faraday fleet prove hermes",
    }),
    manifest("qwen", "Qwen Code", "headless-cli", "Use the checked command-line helper; its review check must pass before it gets work.", {
      allowedActions: ["delegate", "handoff"],
      rateLimitPerMinute: 6,
      approvalRule: "per-action",
      automationAllowed: true,
      note: "Headless helper path. Run faraday fleet prove qwen first.",
      proofCommand: "faraday fleet prove qwen",
    }),
    manifest("deepai-code", "DeepAI Code", "user-handoff", "DeepAI Code is operated by the owner by hand. Faraday never launches its binary and never types into it.", {
      note: "Open a window in a folder and run DeepAI Code yourself. Faraday can prepare a prompt and keep a record, but it does not type for you.",
      approvalRule: "user-only",
    }),
    manifest("browser-handoff", "Browser handoff", "user-handoff", "Faraday opens a URL in the owner's browser. The owner operates the page; Faraday never types or reads credentials.", {
      allowedActions: ["handoff"],
      rateLimitPerMinute: 0,
      approvalRule: "per-session",
      dataClasses: ["prompt", "page"],
      note: "Prototype: explicit permission, visible browser, record kept. No automated page input, no cookie access, no CAPTCHA bypass.",
    }),
    manifest("terminal-handoff", "Terminal handoff", "pty-handoff", "Faraday hosts a visible terminal panel. Input comes only from the owner; Faraday never types for the user.", {
      allowedActions: ["handoff"],
      rateLimitPerMinute: 0,
      approvalRule: "per-session",
      dataClasses: ["workspace"],
      note: "Prototype: explicit permission, visible terminal, your input only, STOP switch, record kept. Allowed commands: sh, bash, node, python3.",
    }),
  ];
}

function isWindowConnector(appId: string): appId is WindowConnector {
  return (WINDOW_CONNECTORS as readonly string[]).includes(appId);
}

function isDirectory(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

/** The daemon's own FARADAY_* settings (including its token) never reach a shell the owner opens. */
function safeChildEnv(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (key.startsWith("FARADAY_") || SECRET_NAME.test(key) || value === undefined) continue;
    env[key] = value;
  }
  return env;
}

export class WrappedAppManager {
  private readonly deps: WrappedAppDeps;
  private readonly manifests: WrappedAppManifest[];
  private readonly processes = new Map<string, ChildProcessWithoutNullStreams>();
  private readonly actionTimes = new Map<string, number[]>();
  private readonly windows = new Map<string, WindowState>();
  private readonly live = new Set<ChildProcessWithoutNullStreams>();

  constructor(deps: WrappedAppDeps) {
    this.deps = deps;
    this.manifests = defaultWrappedApps();
  }

  /**
   * No process survives a restart, so terminal rows still open from before are closed.
   * Only the daemon calls this at start: a second service on the same folder (the CLI) must not close live windows.
   */
  closeLeftoverHandoffs(): void {
    for (const handoff of this.deps.store.listHandoffs(500)) {
      if (handoff.kind !== "pty" || handoff.status !== "open") continue;
      this.deps.store.updateHandoff(handoff.id, {
        status: "closed",
        closedAt: nowUnix(),
        output: `${handoff.output}\n[closed: the daemon restarted]`.slice(-20_000),
      });
    }
  }

  manifestsList(): WrappedAppManifest[] {
    return this.manifests;
  }

  getManifest(appId: string): WrappedAppManifest | undefined {
    return this.manifests.find((m) => m.id === appId);
  }

  activeGrant(appId: string): WrappedAppGrant | undefined {
    const now = nowUnix();
    return this.deps.store
      .listWrappedAppGrants(appId)
      .find((grant) => !grant.revokedAt && grant.expiresAt > now);
  }

  list(): WrappedAppInfo[] {
    return this.manifests.map((item) => {
      const grant = this.activeGrant(item.id);
      const receipts = this.deps.store.listWrappedAppReceipts(item.id, 12);
      let status: WrappedAppInfo["status"];
      if (item.id === "freebuff") status = "user-only";
      else if (item.tier === "headless-cli") status = grant ? "ready" : "needs-grant";
      else if (item.automationAllowed && !grant) status = "needs-grant";
      else status = grant ? "ready" : item.approvalRule === "user-only" ? "user-only" : "needs-grant";
      return { manifest: item, grant, status, receipts };
    });
  }

  grant(appId: string, actions?: string[], minutes = 30): WrappedAppGrant {
    const item = this.getManifest(appId);
    if (!item) throw new Error("Unknown wrapped app.");
    const wanted = (actions && actions.length > 0 ? actions : item.allowedActions).filter((action) => item.allowedActions.includes(action));
    if (wanted.length === 0) throw new Error(`No allowed action for ${item.name}. Allowed: ${item.allowedActions.join(", ")}.`);
    if (!item.automationAllowed && wanted.some((action) => action !== "handoff")) {
      throw new Error(`${item.name} does not allow automation. Only user handoff can be granted.`);
    }
    const now = nowUnix();
    const grant: WrappedAppGrant = {
      id: newId("appgrant"),
      appId,
      actions: wanted,
      createdAt: now,
      expiresAt: now + Math.max(1, Math.min(480, Math.floor(minutes))) * 60,
    };
    this.deps.store.addWrappedAppGrant(grant);
    this.deps.audit("app.grant", `Granted ${item.name}: ${wanted.join(", ")} for ${minutes} min`, { data: { appId, grantId: grant.id, actions: wanted } });
    this.receipt(appId, "grant", `Granted ${wanted.join(", ")} for ${minutes} min`, true, "granted");
    this.emit(appId, "app.granted", { grantId: grant.id, actions: wanted, expiresAt: grant.expiresAt });
    return grant;
  }

  revoke(grantId: string): WrappedAppGrant | undefined {
    const grant = this.deps.store.revokeWrappedAppGrant(grantId);
    if (grant) {
      this.deps.audit("app.revoke", `Revoked wrapped app grant ${grantId}`, { data: { appId: grant.appId, grantId } });
      this.receipt(grant.appId, "revoke", `Revoked grant ${grantId}`, true, "revoked");
      this.emit(grant.appId, "app.revoked", { grantId });
    }
    return grant;
  }

  private requireGrant(appId: string, action: string): WrappedAppGrant {
    const item = this.getManifest(appId);
    if (!item) throw new Error("Unknown wrapped app.");
    if (this.deps.autonomyState().stopped) throw new Error("STOP switch is on. Wrapped app handoffs are paused.");
    const grant = this.activeGrant(appId);
    if (!grant) throw new Error(`${item.name} needs an explicit owner grant first. Run: faraday apps grant ${appId}`);
    if (!grant.actions.includes(action)) throw new Error(`The active grant for ${item.name} does not include "${action}".`);
    return grant;
  }

  private checkRate(appId: string, action: string): void {
    const item = this.getManifest(appId);
    const limit = item?.rateLimitPerMinute ?? 0;
    if (limit <= 0) return;
    const now = Date.now();
    const key = `${appId}:${action}`;
    const times = (this.actionTimes.get(key) ?? []).filter((at) => now - at < 60_000);
    if (times.length >= limit) throw new Error(`${item?.name ?? appId} rate limit reached (${limit}/min). Wait before trying again.`);
    times.push(now);
    this.actionTimes.set(key, times);
  }

  handoff(appId: string, input: HandoffInput): HandoffRecord {
    const item = this.getManifest(appId);
    if (!item) throw new Error("Unknown wrapped app.");
    if (isWindowConnector(appId)) {
      // A command or URL is never accepted here: the only thing Faraday opens for these apps is a plain shell.
      if (input.command || input.url) {
        throw new Error(`${item.name} is user-operated only. Faraday does not launch it. Open the window and run it yourself.`);
      }
      return this.openWindow(appId, { cwd: input.workspace });
    }
    this.requireGrant(appId, "handoff");
    this.checkRate(appId, "handoff");
    const now = nowUnix();
    if (item.tier === "browser-cdp" || item.tier === "user-handoff" || appId === "browser-handoff") {
      const url = (input.url ?? "").trim();
      if (!/^https?:\/\//i.test(url)) throw new Error("Browser handoff needs an http(s) URL.");
      const fence = this.deps.fenceText(url);
      if (fence.blocked) throw new Error(`Privacy checks blocked this browser handoff: ${fence.reason}`);
      const launch = input.open === false ? "Browser launch skipped for this safety test." : openInBrowser(url);
      const record: HandoffRecord = {
        id: newId("handoff"),
        appId,
        kind: "browser",
        url,
        status: "open",
        output: "",
        createdAt: now,
        note: `${launch} Faraday does not type, click or read credentials.`,
      };
      this.deps.store.createHandoff(record);
      this.receipt(appId, "handoff", `Browser handoff record created for ${url}`, true, "open");
      this.deps.audit("app.handoff", `Browser handoff for ${item.name}: ${url}`, { data: { appId, handoffId: record.id } });
      this.emit(appId, "app.handoff", { handoffId: record.id, kind: "browser", url });
      return record;
    }
    if (item.tier === "pty-handoff") {
      const command = (input.command ?? "").trim();
      if (!command) throw new Error("Terminal handoff needs a command.");
      const first = command.split(/\s+/)[0];
      if (!HANDOFF_COMMANDS.has(first)) {
        throw new Error(`Terminal handoff only allows these commands in the prototype: ${[...HANDOFF_COMMANDS].join(", ")}.`);
      }
      const fence = this.deps.fenceText(command);
      if (fence.blocked) throw new Error(`Privacy checks blocked this terminal handoff: ${fence.reason}`);
      const record: HandoffRecord = {
        id: newId("handoff"),
        appId,
        kind: "pty",
        command,
        status: "open",
        output: "",
        createdAt: now,
        note: "Visible PTY panel. Input comes only from the owner. Faraday never types for you.",
      };
      this.deps.store.createHandoff(record);
      this.startPty(record);
      this.receipt(appId, "handoff", `Terminal handoff opened: ${command}`, true, "open");
      this.deps.audit("app.handoff", `Terminal handoff for ${item.name}: ${command}`, { data: { appId, handoffId: record.id } });
      this.emit(appId, "app.handoff", { handoffId: record.id, kind: "pty", command });
      return record;
    }
    throw new Error(`${item.name} uses the headless helper path. Run: ${item.proofCommand}`);
  }

  /** Opens a plain bash shell in a folder for Freebuff or DeepAI Code. The owner types into it; Faraday only reads it. */
  openWindow(connectorId: string, options: WindowOptions = {}): HandoffRecord {
    if (!isWindowConnector(connectorId)) throw new Error("This app does not have a wrapped window.");
    const item = this.getManifest(connectorId);
    if (!item) throw new Error("Unknown wrapped app.");
    if (this.deps.autonomyState().stopped) throw new Error("STOP switch is on. Wrapped windows are paused.");
    const cwd = resolve(options.cwd && options.cwd.trim() ? options.cwd.trim() : homedir());
    if (!isDirectory(cwd)) throw new Error(`Workspace folder not found: ${cwd}`);
    // The owner's click is the grant. It covers this one window only: it does not renew or
    // touch the terminal-handoff grant, so the generic command route stays closed.
    const handoffId = newId("handoff");
    const now = nowUnix();
    this.deps.store.addWrappedAppGrant({
      id: newId("appgrant"),
      appId: windowGrantAppId(handoffId),
      actions: ["handoff"],
      createdAt: now,
      expiresAt: now + WINDOW_GRANT_MINUTES * 60,
    });
    this.deps.audit("app.grant", `Window opened for ${item.name} in ${cwd}`, { data: { appId: connectorId, handoffId, source: "owner", minutes: WINDOW_GRANT_MINUTES } });
    const record: HandoffRecord = {
      id: handoffId,
      appId: connectorId,
      kind: "pty",
      command: "bash",
      status: "open",
      output: "",
      createdAt: nowUnix(),
      note: `Visible window in ${cwd}. Input comes only from the owner. Faraday never types for you.`,
      cwd,
    };
    this.deps.store.createHandoff(record);
    this.windows.set(record.id, {
      handoffId: record.id,
      connectorId,
      cwd,
      buffer: new OutputBuffer(),
      raw: new RawBuffer(),
      watch: new WindowAttention(),
    });
    this.startPty(record, cwd);
    this.receipt(connectorId, "open", `Window opened in ${cwd}`, true, "open");
    this.deps.audit("app.window.open", `${item.name} window opened in ${cwd}`, { data: { appId: connectorId, handoffId: record.id, source: "owner" } });
    this.emit(connectorId, "app.handoff", { handoffId: record.id, kind: "window", cwd });
    return record;
  }

  private startPty(record: HandoffRecord, cwd: string = process.cwd()): void {
    const command = record.command ?? "";
    const env = safeChildEnv();
    const spawnFn = this.deps.spawnPty ?? ((cmd: string, args: string[], options: SpawnOptions) => spawn(cmd, args, options) as ChildProcessWithoutNullStreams);
    // detached gives the shell its own process group, so closing can stop everything it started.
    let child: ChildProcessWithoutNullStreams;
    try {
      child = spawnFn("script", ["-qefc", command, "/dev/null"], {
        cwd,
        env: { ...env, TERM: "xterm-256color" },
        stdio: ["pipe", "pipe", "pipe"],
        detached: true,
      });
    } catch {
      child = spawnFn("sh", ["-c", command], { cwd, env, stdio: ["pipe", "pipe", "pipe"], detached: true });
    }
    child.once("close", trackStarted(child.pid));
    this.processes.set(record.id, child);
    this.live.add(child);
    const window = this.windows.get(record.id);
    // A tail that could be the start of a secret is held back, so a secret split across chunks is seen whole.
    let pending = "";
    const emitText = (text: string): void => {
      if (text === "") return;
      if (window) {
        window.raw.append(text);
        window.watch.observe(window.buffer.append(text), Date.now());
      }
      try {
        const current = this.deps.store.getHandoff(record.id);
        if (!current || current.status !== "open") return;
        const output = redactSecrets(`${current.output}${text}`).slice(-20_000);
        this.deps.store.updateHandoff(record.id, { output });
      } catch {
        // The store can close while the PTY child is shutting down.
      }
    };
    const append = (chunk: Buffer): void => {
      const combined = pending + chunk.toString("utf8");
      const cut = combined.length - heldTailLength(combined);
      pending = combined.slice(cut);
      emitText(redactSecrets(combined.slice(0, cut)));
    };
    child.stdout.on("data", append);
    child.stderr.on("data", append);
    child.on("error", (error) => {
      try {
        const current = this.deps.store.getHandoff(record.id);
        if (current) this.deps.store.updateHandoff(record.id, { output: `${current.output}\n[handoff error] ${error.message}`.slice(-20_000) });
      } catch {
        // store already closed
      }
    });
    child.on("close", (code) => {
      this.processes.delete(record.id);
      this.live.delete(child);
      try {
        emitText(redactSecrets(pending));
        pending = "";
        if (this.windows.has(record.id)) this.forgetWindow(record.id);
        const current = this.deps.store.getHandoff(record.id);
        if (current && current.status === "open") {
          this.deps.store.updateHandoff(record.id, {
            status: "closed",
            closedAt: nowUnix(),
            output: `${current.output}\n[closed with code ${code ?? "?"}]`.slice(-20_000),
          });
        }
      } catch {
        // store already closed
      }
    });
  }

  /**
   * The only place that writes to a terminal. The HTTP route calls it with
   * source "owner" from the authenticated owner API; nothing else in Faraday does.
   */
  input(handoffId: string, text: string, source: "owner"): HandoffRecord {
    const barrierSource = source === "owner" ? "owner-browser" : "faraday";
    if (!acceptWindowInput(barrierSource, handoffId, text)) throw new Error("Only the owner can type into a terminal.");
    const record = this.deps.store.getHandoff(handoffId);
    if (!record) throw new Error("Handoff not found.");
    if (record.kind !== "pty") throw new Error("Only a terminal handoff accepts input.");
    if (record.status !== "open") throw new Error("This handoff is closed.");
    if (text.length > MAX_INPUT_CHARS) throw new Error(`Input is too long (${MAX_INPUT_CHARS} characters at most).`);
    if (this.deps.autonomyState().stopped) throw new Error("STOP switch is on. Handoff input is paused.");
    const item = this.getManifest(record.appId);
    if (!item) throw new Error("Unknown wrapped app.");
    const grant = this.activeGrant(this.windows.has(handoffId) ? windowGrantAppId(handoffId) : record.appId);
    if (!grant || !grant.actions.includes("handoff")) {
      throw new Error(`${item.name} needs an active owner grant for handoff input.`);
    }
    this.checkRate(record.appId, "input");
    const child = this.processes.get(handoffId);
    if (!child) throw new Error("The terminal process is not running.");
    child.stdin.write(text);
    const window = this.windows.get(handoffId);
    if (window) window.watch.ownerTyped();
    this.deps.audit("app.handoff.input", `Owner sent ${text.length} character(s) to ${window ? window.connectorId : item.name} handoff ${handoffId}`, {
      data: { appId: record.appId, handoffId, source: "owner" },
    });
    // A window records receipts only at open, prompt copy and close. Typing is audited, not receipted.
    if (!window) this.receipt(record.appId, "input", `Owner sent ${text.length} character(s) to the visible handoff.`, true, "sent");
    return record;
  }

  /** Plain-text output after `since`, plus the current attention badge. Only for windows. */
  readWindow(handoffId: string, since = 0, rawSince = 0): WindowReadResult {
    const window = this.windows.get(handoffId);
    if (!window) {
      const closed = this.deps.store.getHandoff(handoffId);
      if (closed?.status === "closed") throw new Error("This window is closed. Its transcript is kept on the handoff record.");
      throw new Error("Not a wrapped window.");
    }
    const record = this.deps.store.getHandoff(handoffId);
    if (!record) throw new Error("Handoff not found.");
    const slice = window.buffer.read(since);
    const rawSlice = window.raw.read(rawSince);
    const { attention } = window.watch.check(Date.now());
    return {
      id: handoffId,
      connectorId: window.connectorId,
      cwd: window.cwd,
      status: record.status,
      text: slice.text,
      next: slice.next,
      truncated: slice.truncated,
      raw: rawSlice.raw,
      rawNext: rawSlice.rawNext,
      attention,
    };
  }

  /**
   * Every wrapped window on record, open or closed. Closed rows come from before a restart
   * (or from a closed window) and can be reopened in the same folder by the owner.
   */
  listWindows(connectorId?: string): WindowListItem[] {
    return this.deps.store
      .listHandoffs(500)
      .filter((row) => row.kind === "pty" && isWindowConnector(row.appId) && (!connectorId || row.appId === connectorId))
      .map((row) => {
        const closed = row.status === "closed";
        return {
          id: row.id,
          connectorId: row.appId as WindowConnector,
          cwd: row.cwd ?? "",
          state: closed ? "closed" : "open",
          actions: closed ? ["reopen"] : [],
        };
      });
  }

  /** Opens a new window in the folder of a closed one. The owner's click is the grant; the old row stays closed. */
  reopenWindow(handoffId: string): HandoffRecord {
    const row = this.deps.store.getHandoff(handoffId);
    if (!row || row.kind !== "pty" || !isWindowConnector(row.appId)) throw new Error("Not a wrapped window.");
    if (row.status !== "closed") throw new Error("Only a closed window can be reopened.");
    if (!row.cwd) throw new Error("This window has no folder on record, so it cannot be reopened.");
    return this.openWindow(row.appId, { cwd: row.cwd });
  }

  windowInfo(handoffId: string): { connectorId: WindowConnector; cwd: string } {
    const window = this.windows.get(handoffId);
    if (!window) throw new Error("Not a wrapped window.");
    return { connectorId: window.connectorId, cwd: window.cwd };
  }

  /** The owner reports that they copied a prompt. Faraday cannot see the clipboard, so the receipt says what was reported. */
  recordPromptCopied(handoffId: string, format: "markdown" | "plain"): WrappedAppReceipt {
    const window = this.windows.get(handoffId);
    if (!window) throw new Error("Not a wrapped window.");
    this.deps.audit("app.window.prompt", `Owner copied the ${format} prompt for ${window.connectorId}`, { data: { appId: window.connectorId, handoffId, source: "owner" } });
    return this.receipt(window.connectorId, "prompt-copied", `Owner copied the ${format} prompt`, true, "copied");
  }

  /**
   * Sets the window's pty size so full-screen programs redraw at the owner's panel size.
   * Same barrier as input: only the owner's browser passes. It never writes to the window's stdin;
   * the size is set on the terminal device itself with stty.
   */
  resize(handoffId: string, cols: number, rows: number, source: "owner"): HandoffRecord {
    const barrierSource = source === "owner" ? "owner-browser" : "faraday";
    if (!acceptWindowInput(barrierSource, handoffId, "resize")) throw new Error("Only the owner can resize a terminal.");
    const record = this.deps.store.getHandoff(handoffId);
    if (!record) throw new Error("Handoff not found.");
    if (record.kind !== "pty") throw new Error("Only a terminal handoff has a size.");
    if (record.status !== "open") throw new Error("This handoff is closed.");
    if (!Number.isInteger(cols) || !Number.isInteger(rows)
      || cols < SIZE_LIMITS.minCols || cols > SIZE_LIMITS.maxCols
      || rows < SIZE_LIMITS.minRows || rows > SIZE_LIMITS.maxRows) {
      throw new Error(`Terminal size is out of range (${SIZE_LIMITS.minCols}-${SIZE_LIMITS.maxCols} columns, ${SIZE_LIMITS.minRows}-${SIZE_LIMITS.maxRows} rows).`);
    }
    if (this.deps.autonomyState().stopped) throw new Error("STOP switch is on. Handoff input is paused.");
    const child = this.processes.get(handoffId);
    if (!child || child.pid === undefined) throw new Error("The terminal process is not running.");
    const device = ptyDeviceFor(child.pid);
    if (!device) throw new Error("The terminal device could not be found, so its size was not changed.");
    execFileSync("stty", [process.platform === "darwin" ? "-f" : "-F", device, "cols", String(cols), "rows", String(rows)], {
      stdio: "ignore",
      timeout: 2_000,
    });
    return record;
  }

  closeHandoff(handoffId: string, reason = "closed by owner"): HandoffRecord {
    const record = this.deps.store.getHandoff(handoffId);
    if (!record) throw new Error("Handoff not found.");
    const child = this.processes.get(handoffId);
    if (child) {
      this.stopChild(child);
      this.processes.delete(handoffId);
    }
    const updated = this.deps.store.updateHandoff(handoffId, {
      status: "closed",
      closedAt: nowUnix(),
      output: record.kind === "pty" ? `${record.output}\n[${reason}]`.slice(-20_000) : record.output,
    }) ?? record;
    const window = this.windows.get(handoffId);
    const owner = window ? window.connectorId : record.appId;
    if (window) this.forgetWindow(handoffId);
    this.deps.audit("app.handoff.close", `Closed handoff ${handoffId} (${reason})`, { data: { appId: owner } });
    this.receipt(owner, "close", `Closed handoff ${handoffId}: ${reason}`, true, "closed");
    return updated;
  }

  /** Drops the live window state and its window-scoped grant. */
  private forgetWindow(handoffId: string): void {
    this.windows.delete(handoffId);
    for (const grant of this.deps.store.listWrappedAppGrants(windowGrantAppId(handoffId))) {
      if (!grant.revokedAt) this.deps.store.revokeWrappedAppGrant(grant.id);
    }
  }

  /** SIGTERM the group now; SIGKILL it after a grace period, even if the shell has already exited. */
  private stopChild(child: ChildProcessWithoutNullStreams): void {
    // Snapshot the tree first: once the shell dies its jobs are reparented and cannot be found by parent.
    const victims = child.pid !== undefined ? [child.pid, ...descendantPids(child.pid)] : [];
    for (const pid of victims) signalPid(pid, "SIGTERM");
    signalGroup(child, "SIGTERM");
    setTimeout(() => {
      for (const pid of victims) signalPid(pid, "SIGKILL");
      signalGroup(child, "SIGKILL");
    }, KILL_AFTER_MS);
  }

  closeAll(reason: string): void {
    for (const handoff of this.deps.store.listHandoffs(200)) {
      if (handoff.status === "open") this.closeHandoff(handoff.id, reason);
    }
  }

  close(): void {
    for (const [id, child] of this.processes) {
      this.stopChild(child);
      this.processes.delete(id);
    }
  }

  /** Resolves when every window process has exited, or after the grace period plus a margin. */
  async drain(): Promise<void> {
    const exits = [...this.live].map((child) => new Promise<void>((resolve) => child.once("close", () => resolve())));
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<void>((resolve) => {
      timer = setTimeout(resolve, KILL_AFTER_MS + 500);
    });
    await Promise.race([Promise.all(exits), timeout]);
    clearTimeout(timer);
  }

  async prove(appId: string): Promise<HandoffProof> {
    const item = this.getManifest(appId);
    if (!item) throw new Error("Unknown wrapped app.");
    const now = nowUnix();
    const make = (ok: boolean, detail: string): HandoffProof => {
      const receipt: WrappedAppReceipt = {
        id: newId("apprcpt"),
        appId,
        action: "prove",
        at: now,
        summary: detail,
        approved: ok,
        result: ok ? "pass" : "fail",
        canary: true,
      };
      this.deps.store.addWrappedAppReceipt(receipt);
      this.deps.audit("app.prove", `${item.name} handoff check ${ok ? "passed" : "did not pass"}: ${detail}`, { data: { appId, receiptId: receipt.id } });
      this.emit(appId, "app.receipt", { receiptId: receipt.id, ok, detail });
      return { ok, appId, detail, receipt };
    };
    if (item.id === "freebuff") {
      const blocked = (() => {
        try {
          this.handoff(appId, { command: "sh -c 'printf canary'" });
          return false;
        } catch (error) {
          return /user-operated only/i.test(error instanceof Error ? error.message : String(error));
        }
      })();
      return make(blocked, blocked ? "Freebuff refuses automated launch; user handoff only." : "Freebuff launch was not blocked.");
    }
    if (item.tier === "headless-cli") {
      return make(false, `${item.name} uses the headless helper path. Run: ${item.proofCommand}`);
    }
    if (item.id === "browser-handoff") {
      const grant = this.grant(appId, ["handoff"], 5);
      try {
        const record = this.handoff(appId, { url: "https://example.invalid/faraday-handoff-canary", open: false });
        this.closeHandoff(record.id);
        return make(true, "Browser handoff record created and closed with an explicit permission; OS launch skipped in the safety test; no page input was sent.");
      } finally {
        this.revoke(grant.id);
      }
    }
    if (item.id === "terminal-handoff") {
      const grant = this.grant(appId, ["handoff"], 5);
      try {
        const record = this.handoff(appId, { command: "sh -c 'printf FARADAY_HANDOFF_CANARY'" });
        const deadline = Date.now() + 5000;
        let output = "";
        while (Date.now() < deadline) {
          const current = this.deps.store.getHandoff(record.id);
          output = current?.output ?? "";
          if (output.includes("FARADAY_HANDOFF_CANARY")) break;
          await new Promise((resolvePromise) => setTimeout(resolvePromise, 50));
        }
        this.closeHandoff(record.id);
        const ok = output.includes("FARADAY_HANDOFF_CANARY");
        return make(ok, ok ? "Terminal handoff ran a safety-test command in a visible terminal and captured its output." : "Terminal handoff did not capture the safety-test output.");
      } finally {
        this.revoke(grant.id);
      }
    }
    return make(false, `${item.name} is user-operated only. Faraday can open a handoff after an explicit grant, but it does not automate the app.`);
  }

  private receipt(appId: string, action: string, summary: string, approved: boolean, result: string): WrappedAppReceipt {
    const receipt: WrappedAppReceipt = {
      id: newId("apprcpt"),
      appId,
      action,
      at: nowUnix(),
      summary,
      approved,
      result,
    };
    this.deps.store.addWrappedAppReceipt(receipt);
    this.emit(appId, "app.receipt", { receiptId: receipt.id, action, summary, approved, result });
    return receipt;
  }

  private emit(appId: string, type: Parameters<WrappedAppDeps["emit"]>[2], data: Record<string, unknown>): void {
    this.deps.emit(`app:${appId}`, undefined, type, { appId, ...data });
  }
}
