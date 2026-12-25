// Read-only AT-SPI look. The helper (atspi.py) runs under system Python 3 with gi and Atspi.
// This file builds the helper's environment from scratch (never from process.env), refuses
// the owner's real session before anything spawns, and parses the helper's JSON lines.
// Processes start through an injected HelperRun, so tests use fakes and never open a display.

import { spawn } from "node:child_process";

export interface WindowInfo {
  id: string;
  title: string;
  app: string;
}

export interface TreeNode {
  role: string;
  name: string;
  text: string;
  id: string;
}

export interface HelperResult {
  code: number;
  stdout: string;
}

/** Runs the helper with exactly this argv and environment, writes stdin, and collects stdout. */
export type HelperRun = (argv: string[], env: Record<string, string>, stdin: string) => Promise<HelperResult>;

export interface AtspiClientOptions {
  run: HelperRun;
  /** Absolute path to atspi.py. */
  helperPath: string;
  /** Absolute path to system Python 3, for example /usr/bin/python3. */
  python: string;
  /** The virtual display, for example :99. The owner's :1 is refused. */
  display: string;
  xauthority: string;
  home: string;
  path: string;
  /** Process id of the driver. The helper refuses apps that are not its descendants. */
  driverPid: number;
}

export interface AtspiClient {
  listWindows(bus: string): Promise<WindowInfo[]>;
  readTree(bus: string, windowId: string, maxNodes: number): Promise<TreeNode[]>;
}

export const MAX_NODES = 500;
export const ROLE_CAP = 64;
export const NAME_CAP = 500;
export const TEXT_CAP = 500;
export const ID_CAP = 64;
export const TITLE_CAP = 500;
const ERROR_CAP = 300;
const OUTPUT_CAP = 1_000_000;
const HELPER_TIMEOUT_MS = 15_000;
const OWNER_BUS_MARK = "/run/user/";

type Json = Record<string, unknown>;

/** Cuts a value to a string of at most cap characters. Anything that is not a string becomes "". */
export function capText(value: unknown, cap: number): string {
  return typeof value === "string" ? value.slice(0, cap) : "";
}

/** Throws when the display or a bus address points at the owner's real session. */
export function assertNotOwnerSession(display: string, bus: string): void {
  const match = /^:(\d+)(\.\d+)?$/.exec(display);
  if (!match) throw new Error("DISPLAY must look like :N for the virtual desktop");
  if (Number(match[1]) === 1) throw new Error("DISPLAY :1 is the owner's real desktop and is refused");
  if (!bus) throw new Error("the private bus address is missing and is refused");
  if (bus.includes(OWNER_BUS_MARK)) throw new Error("a bus under /run/user/ is the owner's session and is refused");
}

/** The helper's whole environment: these six keys and nothing inherited. */
export function buildHelperEnv(opts: AtspiClientOptions, bus: string): Record<string, string> {
  return {
    DISPLAY: opts.display,
    XAUTHORITY: opts.xauthority,
    HOME: opts.home,
    PATH: opts.path,
    DBUS_SESSION_BUS_ADDRESS: bus,
    AT_SPI_BUS_ADDRESS: bus,
  };
}

function parseLine(line: string): Json | null {
  try {
    const value: unknown = JSON.parse(line);
    return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Json) : null;
  } catch {
    return null;
  }
}

/** Finds the first reply line. Malformed lines are skipped; a reply with ok:false throws. */
export function findReply(stdout: string, code: number): Json {
  for (const line of stdout.split("\n")) {
    const reply = parseLine(line);
    if (reply === null || typeof reply.ok !== "boolean") continue;
    if (!reply.ok) throw new Error(`AT-SPI helper refused: ${capText(reply.error, ERROR_CAP)}`);
    return reply;
  }
  throw new Error(`AT-SPI helper gave no reply (exit code ${code})`);
}

export function parseWindows(stdout: string, code = 0): WindowInfo[] {
  const reply = findReply(stdout, code);
  const list = Array.isArray(reply.windows) ? reply.windows : [];
  const windows: WindowInfo[] = [];
  for (const item of list) {
    if (typeof item !== "object" || item === null) continue;
    const entry = item as Json;
    const id = capText(entry.id, ID_CAP);
    if (!id) continue;
    windows.push({ id, title: capText(entry.title, TITLE_CAP), app: capText(entry.app, NAME_CAP) });
  }
  return windows;
}

export function parseTree(stdout: string, maxNodes: number, code = 0): TreeNode[] {
  const reply = findReply(stdout, code);
  const list = Array.isArray(reply.nodes) ? reply.nodes : [];
  const nodes: TreeNode[] = [];
  for (const item of list) {
    if (nodes.length >= maxNodes) break;
    if (typeof item !== "object" || item === null) continue;
    const entry = item as Json;
    const id = capText(entry.id, ID_CAP);
    if (!id) continue;
    nodes.push({
      role: capText(entry.role, ROLE_CAP),
      name: capText(entry.name, NAME_CAP),
      text: capText(entry.text, TEXT_CAP),
      id,
    });
  }
  return nodes;
}

function checkBus(bus: string): string {
  if (typeof bus !== "string" || bus.length === 0) throw new Error("a private bus address is required");
  return bus;
}

function checkMaxNodes(maxNodes: number): number {
  if (!Number.isInteger(maxNodes) || maxNodes < 1) {
    throw new RangeError(`maxNodes must be a positive integer, got ${maxNodes}`);
  }
  return Math.min(maxNodes, MAX_NODES);
}

function checkWindowId(windowId: string): string {
  if (typeof windowId !== "string" || windowId.length === 0 || windowId.length > ID_CAP) {
    throw new RangeError("windowId must be a non-empty string of at most 64 characters");
  }
  return windowId;
}

export function createAtspiClient(opts: AtspiClientOptions): AtspiClient {
  if (!Number.isInteger(opts.driverPid) || opts.driverPid < 1) {
    throw new RangeError("driverPid must be a positive integer");
  }

  async function call(bus: string, command: Json): Promise<HelperResult> {
    const checked = checkBus(bus);
    assertNotOwnerSession(opts.display, checked);
    const argv = [opts.python, "-I", opts.helperPath, "--driver-pid", String(opts.driverPid)];
    return opts.run(argv, buildHelperEnv(opts, checked), `${JSON.stringify(command)}\n`);
  }

  return {
    async listWindows(bus) {
      const result = await call(bus, { cmd: "list_windows" });
      return parseWindows(result.stdout, result.code);
    },
    async readTree(bus, windowId, maxNodes) {
      const limit = checkMaxNodes(maxNodes);
      const id = checkWindowId(windowId);
      const result = await call(bus, { cmd: "read_tree", window: id, max_nodes: limit });
      return parseTree(result.stdout, limit, result.code);
    },
  };
}

/** The real runner. The child gets exactly the env it is given, never this process's env. */
export function spawnHelper(argv: string[], env: Record<string, string>, stdin: string): Promise<HelperResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(argv[0], argv.slice(1), { env, stdio: ["pipe", "pipe", "ignore"], shell: false });
    let stdout = "";
    const timer = setTimeout(() => child.kill("SIGKILL"), HELPER_TIMEOUT_MS);
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      if (stdout.length < OUTPUT_CAP) stdout += chunk;
    });
    child.stdin.on("error", () => {
      // The helper may exit before reading stdin. Its exit code and reply say what happened.
    });
    child.on("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code: code ?? -1, stdout });
    });
    child.stdin.end(stdin);
  });
}
