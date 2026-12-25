import { existsSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join, resolve } from "node:path";
import { newId, nowUnix } from "@faraday/protocol";
import type { SessionRecord, Workspace } from "@faraday/protocol";
import { SandboxUnavailableError, runSandboxedCommand } from "@faraday/sys";
import type { CommandResult } from "@faraday/sys";
import { ConfigStore } from "./config.ts";
import { Store } from "./store.ts";
import { cleanManualTitle } from "./sessionTitle.ts";
import { bindCtx, isDir } from "./serviceTypes.ts";
import type { FaradayService } from "./service.ts";

export interface SessionsContext {
  readonly store: Store;
  readonly config: ConfigStore;
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => unknown;
  /** Stays on the class. Passed as a closure so the event sequence is unchanged. */
  emitEvent: FaradayService["emitEvent"];
}

export function addWorkspace(ctx: SessionsContext, input: { path: string; name?: string; private?: boolean; create?: boolean }): Workspace {
  if (!input.path || typeof input.path !== "string") throw new Error("A folder path is required.");
  const typed = input.path === "~" || input.path.startsWith("~/") ? join(homedir(), input.path.slice(1)) : input.path;
  const full = isAbsolute(typed) ? resolve(typed) : resolve(process.cwd(), typed);
  if (!isDir(full)) {
    if (existsSync(full)) throw new Error(`${full} is a file, not a folder.`);
    // Only on the owner's yes: the form asks "Create this folder?" first.
    if (!input.create) throw new Error(`Folder does not exist: ${full}`);
    mkdirSync(full, { recursive: true });
  }
  const existing = ctx.store.getWorkspaceByPath(full);
  if (existing) {
    ctx.store.setWorkspaceRemoved(existing.id, null);
    if (input.private !== undefined) {
      const updated = ctx.store.setWorkspacePrivate(existing.id, Boolean(input.private));
      ctx.audit("workspace.privacy", `Set private=${Boolean(input.private)} on ${existing.name}`, {});
      return updated ?? existing;
    }
    return existing;
  }
  const name = input.name?.trim() || full.split("/").filter(Boolean).slice(-1)[0] || "Workspace";
  const isPrivate =
    Boolean(input.private) ||
    (ctx.config.config.privacy.checks && ctx.config.config.privacy.privateProjects.some((entry) => entry !== "" && (entry === name || full.includes(entry))));
  const workspace: Workspace = {
    id: newId("ws"),
    name,
    path: full,
    isGit: existsSync(join(full, ".git")),
    private: isPrivate,
    createdAt: nowUnix(),
  };
  ctx.store.addWorkspace(workspace);
  ctx.audit("workspace.add", `Added workspace ${name} at ${full}`, { data: { path: full, private: isPrivate } });
  return workspace;
}

export function setWorkspacePrivate(ctx: SessionsContext, id: string, flag: boolean): Workspace {
  const workspace = ctx.store.setWorkspacePrivate(id, flag);
  if (!workspace) throw new Error("Workspace not found.");
  ctx.audit("workspace.privacy", `Set private=${flag} on ${workspace.name}`, {});
  return workspace;
}

/** Takes a project off the list. The folder and its chats are not touched, and adding the folder again brings it back. */
export function removeWorkspace(ctx: SessionsContext, id: string): Workspace {
  const workspace = ctx.store.getWorkspace(id);
  if (!workspace) throw new Error("Workspace not found.");
  if (ctx.store.listRuns(200).some((run) => run.workspaceId === id && !["done", "failed", "cancelled"].includes(run.status))) throw new Error(`Faraday is still working in ${workspace.name}. Stop that task first.`);
  const job = ctx.store.listJobs().find((entry) => entry.workspaceId === id && entry.enabled);
  if (job) throw new Error(`The scheduled job "${job.title}" uses ${workspace.name}. Turn it off or delete it first.`);
  ctx.store.setWorkspaceRemoved(id, nowUnix());
  ctx.audit("workspace.remove", `Took ${workspace.name} off the list. Its files were not touched.`, { data: { path: workspace.path } });
  return workspace;
}

// Owner terminal. Runs only inside the bubblewrap sandbox and audits every
// run, including refusals when the sandbox is not proven.
export async function runOwnerCommand(ctx: SessionsContext, workspaceId: string, command: string, timeoutMs?: number): Promise<CommandResult> {
  const workspace = ctx.store.getWorkspace(workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const text = command.trim();
  if (!text) throw new Error("Command is empty.");
  try {
    const result = await runSandboxedCommand({ workspaceRoot: workspace.path, command: text, timeoutMs });
    ctx.audit("terminal.run", `Owner ran a sandboxed command in ${workspace.name} (exit ${result.exitCode ?? "null"})`, {
      data: { workspaceId, command: text.slice(0, 500), exitCode: result.exitCode, timedOut: result.timedOut, durationMs: result.durationMs },
    });
    return result;
  } catch (error) {
    if (error instanceof SandboxUnavailableError) {
      ctx.audit("terminal.refused", `Owner terminal refused in ${workspace.name}: sandbox unavailable`, {
        data: { workspaceId, command: text.slice(0, 500) },
      });
    }
    throw error;
  }
}

export function createSession(ctx: SessionsContext, workspaceId: string, title?: string): SessionRecord {
  const workspace = ctx.store.getWorkspace(workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const session: SessionRecord = {
    id: newId("ses"),
    workspaceId,
    title: title?.trim().slice(0, 120) || "New session",
    createdAt: nowUnix(),
    updatedAt: nowUnix(),
  };
  ctx.store.createSession(session);
  ctx.emitEvent(session.id, undefined, "session.created", { workspaceId, title: session.title });
  return session;
}

/** Discards a session that never got a message. Anything with activity is refused and kept. */
export function discardEmptySession(ctx: SessionsContext, id: string): "missing" | "not-empty" | "deleted" {
  const result = ctx.store.deleteEmptySession(id);
  if (result === "deleted") ctx.audit("session.discard", `Discarded empty session ${id}`, {});
  return result;
}

export function getSession(ctx: SessionsContext, id: string): SessionRecord | undefined {
  return ctx.store.getSession(id);
}

/** Manual rename. A manual title is never replaced by the automatic one. */
export function renameSession(ctx: SessionsContext, sessionId: string, title: string): SessionRecord {
  const session = ctx.store.getSession(sessionId);
  if (!session) throw new Error("Session not found.");
  const clean = cleanManualTitle(title);
  ctx.store.updateSession(sessionId, { title: clean });
  ctx.emitEvent(sessionId, undefined, "session.titled", { title: clean, source: "manual" });
  ctx.audit("session.rename", `Renamed a session`, { sessionId });
  return ctx.store.getSession(sessionId) ?? { ...session, title: clean };
}

/** The service.sessions namespace: bound to the service context, so callers pass no ctx. */
export function createSessionsApi(ctx: SessionsContext) {
  return {
    addWorkspace: bindCtx(ctx, addWorkspace),
    setWorkspacePrivate: bindCtx(ctx, setWorkspacePrivate),
    removeWorkspace: bindCtx(ctx, removeWorkspace),
    runOwnerCommand: bindCtx(ctx, runOwnerCommand),
    createSession: bindCtx(ctx, createSession),
    discardEmptySession: bindCtx(ctx, discardEmptySession),
    getSession: bindCtx(ctx, getSession),
    renameSession: bindCtx(ctx, renameSession),
  };
}
