// Pure helpers for the Tool servers panel: how a typed form becomes a server request, which buttons
// a server card shows, and the plain labels it uses. The server does the real checks; these only
// catch obvious mistakes early and read the same rules where that is cheap.

export const MAX_TOOL_SERVERS = 12;

export const APPROVAL_WARNING = "This program will run on your computer inside a sandbox. Only approve programs you trust.";
export const CHANGED_MESSAGE = "This server changed. Review it again.";

const ENV_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;
// Names the server refuses, because they change how a program starts or which code it loads.
const BLOCKED_ENV_NAMES = new Set(["PATH", "HOME", "NODE_OPTIONS", "BASH_ENV", "ENV", "PYTHONSTARTUP", "RUBYOPT", "PERL5OPT"]);

export type ToolServerState = "starting" | "running" | "stopped";

// The shape the status list returns for each server. Env names are optional: the status list does not
// carry them today, so the panel shows them only when the daemon sends them.
export interface ToolServerStatus {
  id: string;
  label: string;
  state: ToolServerState;
  toolCount: number;
  reason: string | null;
  approved: boolean;
  enabled: boolean;
  public?: boolean;
  stderrTail: string;
  hash: string | null;
  approvalText: string;
  envNames?: string[];
}

export interface SplitResult {
  args: string[];
  error: string | null;
}

// Splits one line of arguments the way a shell would for simple cases: spaces separate, single or
// double quotes group, and a backslash escapes the next character outside single quotes.
export function splitArgs(input: string): SplitResult {
  const args: string[] = [];
  let current = "";
  let inToken = false;
  let quote: "'" | '"' | null = null;
  for (let i = 0; i < input.length; i += 1) {
    const ch = input[i] ?? "";
    if (quote === "'") {
      if (ch === "'") quote = null;
      else current += ch;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = null;
      } else if (ch === "\\" && (input[i + 1] === '"' || input[i + 1] === "\\")) {
        current += input[i + 1];
        i += 1;
      } else {
        current += ch;
      }
      continue;
    }
    if (ch === " " || ch === "\t") {
      if (inToken) {
        args.push(current);
        current = "";
        inToken = false;
      }
      continue;
    }
    inToken = true;
    if (ch === "'" || ch === '"') {
      quote = ch;
    } else if (ch === "\\" && i + 1 < input.length) {
      current += input[i + 1];
      i += 1;
    } else {
      current += ch;
    }
  }
  if (quote !== null) return { args: [], error: "A quote is not closed in the arguments." };
  if (inToken) args.push(current);
  return { args, error: null };
}

export interface EnvParse {
  names: string[];
  errors: string[];
}

// Comma separated variable names. Values are never typed here, so a value (anything with "=") is refused.
export function parseEnvNames(input: string): EnvParse {
  const names: string[] = [];
  const errors: string[] = [];
  for (const raw of input.split(",")) {
    const name = raw.trim();
    if (name === "") continue;
    if (!ENV_NAME_RE.test(name)) {
      errors.push(`"${name}" is not a variable name. Use letters, numbers and underscores, and do not start with a number.`);
    } else if (BLOCKED_ENV_NAMES.has(name)) {
      errors.push(`"${name}" cannot be passed to a server.`);
    } else if (!names.includes(name)) {
      names.push(name);
    }
  }
  return { names, errors };
}

export interface ServerFormInput {
  label: string;
  command: string;
  argsText: string;
  envText: string;
}

export interface ServerFormResult {
  errors: string[];
  label: string;
  command: string;
  args: string[];
  envNames: string[];
}

export function validateServerForm(input: ServerFormInput): ServerFormResult {
  const errors: string[] = [];
  const label = input.label.trim();
  const command = input.command.trim();
  if (label === "") errors.push("Give the server a label.");
  if (command === "") {
    errors.push("Enter the command to run.");
  } else if (/\s/.test(command)) {
    errors.push("Put only the program in Command. Put anything else in Arguments.");
  }
  const parsedArgs = splitArgs(input.argsText);
  if (parsedArgs.error !== null) errors.push(parsedArgs.error);
  const env = parseEnvNames(input.envText);
  errors.push(...env.errors);
  return { errors, label, command, args: parsedArgs.args, envNames: env.names };
}

export interface AddServerBody {
  label: string;
  command: string;
  args: string[];
  envNames: string[];
  network: boolean;
  localAddresses?: string[];
}

export function buildAddBody(form: ServerFormResult, network: boolean, localText = ""): AddServerBody {
  const localAddresses = network ? localText.split(/[\s,]+/).filter(Boolean) : [];
  return { label: form.label, command: form.command, args: form.args, envNames: form.envNames, network, ...(localAddresses.length ? { localAddresses } : {}) };
}

export interface StateLabel {
  label: string;
  tone: "ok" | "warn" | "neutral" | "bad";
}

// The state a card shows. The status list does not say "changed" outright: a server that was switched
// on (enabled) but no longer matches its approval has changed since it was approved.
export function stateLabel(server: ToolServerStatus): StateLabel {
  if (server.state === "running") return { label: "Running", tone: "ok" };
  if (server.state === "starting") return { label: "Starting", tone: "neutral" };
  if (server.approved) return { label: "Stopped", tone: "neutral" };
  if (server.enabled) return { label: "Changed since approved", tone: "warn" };
  return { label: "Needs approval", tone: "warn" };
}

export interface ServerActions {
  approve: boolean;
  start: boolean;
  stop: boolean;
  remove: boolean;
}

export function actionsFor(server: ToolServerStatus): ServerActions {
  return {
    approve: !server.approved && server.hash !== null,
    start: server.approved && server.state === "stopped",
    stop: server.state !== "stopped",
    remove: true,
  };
}

export function buildApprovePayload(server: ToolServerStatus): { hash: string } | null {
  return server.hash === null ? null : { hash: server.hash };
}

export function approveErrorMessage(status: number, message: string): string {
  return status === 409 ? CHANGED_MESSAGE : message;
}

export function countText(count: number, max = MAX_TOOL_SERVERS): string {
  return `${count} of ${max} servers`;
}

export function stopAllEnabled(servers: ToolServerStatus[]): boolean {
  return servers.some((server) => server.state !== "stopped");
}
