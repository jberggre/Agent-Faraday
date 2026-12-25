// One policy engine for every action. Every tool call becomes an Action and
// gets a verdict here before any handler runs.

import { KEEPS_AFTER_CHAT } from "./remember.ts";
import { relative, resolve } from "node:path";
import type { AccessMode, Action, ApprovalDecision, Grant, PolicyVerdict, RunMode, Workspace } from "@faraday/protocol";
import { OWNER_ACT_KINDS, SHELL_TOOLS } from "@faraday/protocol";

export interface PolicyContext {
  workspace: Workspace;
  sessionId: string;
  runId: string;
  mode: RunMode;
  access: AccessMode;
  privateMode: boolean;
  sandboxProven: boolean;
  autonomous: boolean;
  grants: Grant[];
  /** What the rules for places outside the project say about this call, when they have a say (reachRun.ts). */
  outside?: PolicyVerdict | null;
}

const PROTECTED_WRITE_PATTERNS = [
  /(^|\/)\.git(\/|$)/,
  /(^|\/)\.ssh(\/|$)/,
  /(^|\/)\.env(\.|$)/,
  /(^|\/)secrets?(\/|$)/i,
  /\.(pem|key|p12|pfx)$/i,
  /(^|\/)id_(rsa|ed25519)(\.pub)?$/,
];

const PROTECTED_READ_PATTERNS = [
  /(^|\/)\.ssh(\/|$)/,
  /(^|\/)\.env(\.|$)/,
  /\.(pem|key|p12|pfx)$/i,
  /(^|\/)id_(rsa|ed25519)$/,
  /(^|\/)secrets?\.(json|ya?ml|env|txt)$/i,
  // Browser stores hold sign-ins, and Faraday's own key once a browser is let in.
  /(^|\/)\.mozilla(\/|$)/,
  /(^|\/)\.config\/(google-chrome[^/]*|chromium|BraveSoftware|microsoft-edge[^/]*|vivaldi|opera)(\/|$)/,
  /(^|\/)(snap\/(firefox|chromium|brave)|\.var\/app)(\/|$)/,
  /(^|\/)Local Storage\/leveldb(\/|$)/,
];

export function isProtectedRead(path: string): boolean {
  return PROTECTED_READ_PATTERNS.some((re) => re.test(path.replaceAll("\\", "/")));
}

/** True for the files a run takes its own rules from: AGENTS.md or CLAUDE.md at the top, and .faraday/rules.md. */
export function isOwnRules(workspacePath: string, path: string): boolean {
  const inside = relative(workspacePath, resolve(workspacePath, path.replaceAll("\\", "/")));
  return /^(AGENTS\.md|CLAUDE\.md|\.faraday(\/rules\.md)?)$/i.test(inside);
}

export function isProtectedWrite(path: string): boolean {
  return PROTECTED_WRITE_PATTERNS.some((re) => re.test(path.replaceAll("\\", "/")));
}

// Tool names of owner-approved MCP servers look like mcp__<serverId>__<tool>.
export function isMcpTool(tool: string): boolean {
  return tool.startsWith("mcp__");
}

export function isReadOnlyMode(mode: RunMode): boolean {
  return mode === "plan" || mode === "review" || mode === "ask" || mode === "research";
}

export function makeOwnerAct(kind: Action["kind"], tool: string, summary: string): boolean {
  return OWNER_ACT_KINDS.includes(kind) || tool === "outbox_send";
}

function hasMatchingGrant(action: Action, ctx: PolicyContext): boolean {
  const now = Math.floor(Date.now() / 1000);
  return ctx.grants.some((grant) => {
    if (grant.tool !== action.tool || grant.kind !== action.kind) return false;
    if (grant.expiresAt && grant.expiresAt < now) return false;
    if (grant.scope === "session") return grant.sessionId === ctx.sessionId;
    if (grant.scope === "project" && !SHELL_TOOLS.has(action.tool)) return grant.workspaceId === ctx.workspace.id;
    return false;
  });
}

export function evaluateAction(action: Action, ctx: PolicyContext): PolicyVerdict {
  const files = action.effects.files ?? [];

  // 1. Hard invariants: owner acts.
  if (action.ownerAct || makeOwnerAct(action.kind, action.tool, action.summary)) {
    if (ctx.autonomous) {
      return {
        verdict: "deny",
        code: "owner_act_autonomous",
        reason: "This act belongs to you and cannot run inside an unattended job.",
        alternative: "Run it interactively when you are ready.",
      };
    }
    return {
      verdict: "ask",
      code: "owner_act",
      reason: "This act belongs to you. No standing grant can cover it.",
      alternative: "Review every field before you approve.",
    };
  }

  // 1b. Protected paths and credentials.
  if (action.kind === "read" || action.kind === "write" || action.kind === "destructive") {
    for (const file of files) {
      if (action.kind === "read" && isProtectedRead(file)) {
        return {
          verdict: "deny",
          code: "protected_read",
          reason: `Faraday will not read a protected secret path: ${file}`,
          alternative: "Ask the owner to provide only the needed, non-secret value.",
        };
      }
      if (action.kind !== "read" && isProtectedWrite(file)) {
        return {
          verdict: "deny",
          code: "protected_write",
          reason: `Faraday will not change a protected path: ${file}`,
          alternative: "Change the file yourself, or make a copy outside the protected path.",
        };
      }
    }
  }

  // 2. Data boundary: private runs never use the network or delegation.
  if (ctx.privateMode && action.tool === "delegate") {
    return {
      verdict: "deny",
      code: "private_delegate",
      reason: "Private sessions never hand work to an external helper.",
    };
  }
  if (ctx.privateMode && action.kind === "network") {
    return {
      verdict: "deny",
      code: "private_network",
      reason: "Private sessions never use the network.",
      alternative: "Switch the route to Auto or Fast to allow a network action with approval.",
    };
  }

  // 2b. A memory, reminder or task outlives the chat, and text on a web page or in a file could ask for one:
  // a yes every time, whatever the access setting, and never from a run nobody watches.
  if (KEEPS_AFTER_CHAT.has(action.tool)) {
    if (ctx.autonomous) return { verdict: "deny", code: "keeps_unattended", reason: "A job that runs alone cannot save memories or set up reminders or tasks." };
    return ctx.outside ?? { verdict: "ask", code: "keeps_after_chat", reason: "This is kept after the chat, so it is asked every time." };
  }

  // 3. Read-only modes.
  // A picture goes into Faraday's own folder, not the project, so a question in Ask mode may be answered with one.
  if (isReadOnlyMode(ctx.mode) && !["read", "network"].includes(action.kind) && !(ctx.mode === "ask" && action.tool === "make_picture")) {
    return {
      verdict: "deny",
      code: "read_only_mode",
      reason: `The ${ctx.mode} mode cannot change files or run commands.`,
      alternative: "Switch to Build mode to make this change.",
    };
  }

  // 4. No sandbox, no commands: one run outside it could read Faraday's own key.
  // An outside server (MCP) has its own rule: it is only ever started inside the sandbox.
  if (action.kind === "execute" && !ctx.sandboxProven && !isMcpTool(action.tool)) {
    return {
      verdict: "deny",
      code: "sandbox_unavailable",
      reason: "The sandbox does not work on this computer, and without it a command could read Faraday's key, so none is run.",
      alternative: "On Linux: sudo apt install bubblewrap, then bash scripts/fix-sandbox.sh in Faraday's folder. Settings shows the check.",
    };
  }

  // 4b. Outside the project, or sending something out after reading the owner's files. No setting or grant skips this.
  if (ctx.outside) return ctx.outside;

  // 4c. A run does not change the rules it follows unless the owner says yes to that. No setting or grant skips this.
  if ((action.kind === "write" || action.kind === "destructive") && files.some((file) => isOwnRules(ctx.workspace.path, file))) {
    return { verdict: "ask", code: "own_rules", reason: "This changes the rules Faraday follows in this project." };
  }

  // 4d. Handing work to an outside helper sends project content online and uses the owner's plan: a yes every time.
  if (action.tool === "delegate") {
    return { verdict: "ask", code: "each_handoff", reason: "This goes online and uses your plan's limits, so it is asked every time." };
  }

  // 5. Mode and grants.
  if (ctx.access === "full") {
    return {
      verdict: "allow",
      code: "full_access",
      reason: "Full access is on for this workspace. Sensitive actions still ask.",
    };
  }

  if (hasMatchingGrant(action, ctx)) {
    return {
      verdict: "allow",
      code: "granted",
      reason: "A session or project grant covers this action.",
    };
  }

  if (action.kind === "read") {
    return { verdict: "allow", code: "read_free", reason: "Reads are free." };
  }

  if (ctx.access === "auto") {
    if (action.kind === "write" && action.reversible && action.risk !== "high") {
      return { verdict: "allow", code: "auto_reversible_write", reason: "Auto allows routine reversible writes inside the workspace." };
    }
    // MCP tools always ask in auto access: an outside server is not the owner's shell command.
    // A program with network access can reach the printer and other machines, so it asks too.
    if (action.kind === "execute" && action.args?.network === true) {
      return { verdict: "ask", code: "network_ask", reason: "This program would run with internet access, so what it can read could be sent out. It still cannot reach this computer or your network.", alternative: "Start it without network and check it in the same command." };
    }
    if (action.kind === "execute" && ctx.sandboxProven && !isMcpTool(action.tool)) {
      return { verdict: "allow", code: "auto_sandboxed_exec", reason: "Auto allows shell commands inside a proven sandbox." };
    }
  }

  if (action.kind === "network" && !ctx.autonomous) {
    return {
      verdict: "ask",
      code: "network_ask",
      reason: "This action would use the network. Approve it if the destination is expected.",
    };
  }

  return {
    verdict: "ask",
    code: "approval_required",
    reason: "This action changes files or runs a command. It needs your approval.",
  };
}

export function approvalExpiry(nowSeconds: number): number {
  return nowSeconds + 30 * 60;
}

export function decisionToScope(decision: ApprovalDecision): "once" | "session" | "project" | "deny" {
  return decision;
}
