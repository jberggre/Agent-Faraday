import { buildHandoffPrompt } from "./connect/prompts.ts";
import type { HandoffPrompt } from "./connect/prompts.ts";
import type { Store } from "./store.ts";
import type { HandoffRecord, WrappedAppGrant, WrappedAppInfo, WrappedAppManifest, WrappedAppReceipt } from "@faraday/protocol";
import type { WindowListItem, WindowReadResult, WrappedAppManager } from "./wrappedApps.ts";
import { listWorkspaceFiles } from "./wrappedApps.ts";
import { bindCtx } from "./serviceTypes.ts";

export interface WrappedGlueContext {
  readonly store: Store;
  readonly wrappedApps: WrappedAppManager;
}

/** Stops every window process (SIGTERM, then SIGKILL after the grace period). Call before drainWrappedApps. */
export function stopWindows(ctx: WrappedGlueContext): void {
  ctx.wrappedApps.close();
}

/** Waits for window processes to exit, so a daemon shutdown does not leave them behind. */
export function drainWrappedApps(ctx: WrappedGlueContext): Promise<void> {
  return ctx.wrappedApps.drain();
}

export function listWrappedApps(ctx: WrappedGlueContext): WrappedAppInfo[] {
  return ctx.wrappedApps.list();
}

export function grantWrappedApp(ctx: WrappedGlueContext, appId: string, actions?: string[], minutes?: number): WrappedAppGrant {
  return ctx.wrappedApps.grant(appId, actions, minutes);
}

export function revokeWrappedAppGrant(ctx: WrappedGlueContext, grantId: string): WrappedAppGrant | undefined {
  return ctx.wrappedApps.revoke(grantId);
}

export function handoffWrappedApp(ctx: WrappedGlueContext, appId: string, input: { url?: string; command?: string; open?: boolean; workspace?: string }): HandoffRecord {
  return ctx.wrappedApps.handoff(appId, input);
}

/** Opens the plain shell window for Freebuff or DeepAI Code. The owner's click is the grant. */
export function openWrappedWindow(ctx: WrappedGlueContext, connectorId: string, options: { workspaceId?: string; cwd?: string }): HandoffRecord {
  const cwd = options.workspaceId ? ctx.store.getWorkspace(options.workspaceId)?.path : options.cwd;
  if (options.workspaceId && !cwd) throw new Error("Workspace not found.");
  return ctx.wrappedApps.openWindow(connectorId, { cwd });
}

/** Owner-typed terminal size for a window. Only the authenticated owner route calls this, with source "owner". */
export function resizeHandoff(ctx: WrappedGlueContext, handoffId: string, cols: number, rows: number): HandoffRecord {
  return ctx.wrappedApps.resize(handoffId, cols, rows, "owner");
}

export function listWrappedWindows(ctx: WrappedGlueContext, connectorId?: string): WindowListItem[] {
  return ctx.wrappedApps.listWindows(connectorId);
}

export function reopenWrappedWindow(ctx: WrappedGlueContext, handoffId: string): HandoffRecord {
  return ctx.wrappedApps.reopenWindow(handoffId);
}

export function readWrappedWindow(ctx: WrappedGlueContext, handoffId: string, since: number, rawSince = 0): WindowReadResult {
  return ctx.wrappedApps.readWindow(handoffId, since, rawSince);
}

export function wrappedWindowFiles(ctx: WrappedGlueContext, handoffId: string): string[] {
  return listWorkspaceFiles(ctx.wrappedApps.windowInfo(handoffId).cwd);
}

/** Builds the clean prompt block. Picked files must be listed in the window's workspace. */
export function buildWrappedWindowPrompt(ctx: WrappedGlueContext, handoffId: string, input: { title?: string; task?: string; files?: string[]; constraints?: string[] }): HandoffPrompt {
  const info = ctx.wrappedApps.windowInfo(handoffId);
  const task = String(input.task ?? "").trim();
  if (!task) throw new Error("Write the task first.");
  if (task.length > 8000) throw new Error("The task is too long (8000 characters at most).");
  const listed = new Set(listWorkspaceFiles(info.cwd));
  const files = (input.files ?? []).map(String);
  const unknown = files.filter((file) => !listed.has(file));
  if (unknown.length > 0) throw new Error(`These files are not in the workspace: ${unknown.slice(0, 3).join(", ")}`);
  const constraints = (input.constraints ?? []).map(String).filter((line) => line.trim()).slice(0, 20);
  return buildHandoffPrompt({
    title: String(input.title ?? "").trim().slice(0, 200) || `Task for ${info.connectorId}`,
    task,
    files,
    constraints: constraints.length > 0 ? constraints : ["Work only inside this folder.", "Do not print passwords, tokens or API keys."],
  });
}

export function recordWrappedPromptCopied(ctx: WrappedGlueContext, handoffId: string, format: "markdown" | "plain"): WrappedAppReceipt {
  return ctx.wrappedApps.recordPromptCopied(handoffId, format);
}

export function closeHandoff(ctx: WrappedGlueContext, handoffId: string): HandoffRecord {
  return ctx.wrappedApps.closeHandoff(handoffId);
}

export function proveWrappedApp(ctx: WrappedGlueContext, appId: string): Promise<{ ok: boolean; appId: string; detail: string; receipt: WrappedAppReceipt }> {
  return ctx.wrappedApps.prove(appId);
}

export function wrappedAppManifests(ctx: WrappedGlueContext): WrappedAppManifest[] {
  return ctx.wrappedApps.manifestsList();
}

/** The service.apps namespace: wrapped-app and window glue, with the context bound in. */
export function createAppsApi(ctx: WrappedGlueContext) {
  return {
    stopWindows: bindCtx(ctx, stopWindows),
    drainWrappedApps: bindCtx(ctx, drainWrappedApps),
    listWrappedApps: bindCtx(ctx, listWrappedApps),
    grantWrappedApp: bindCtx(ctx, grantWrappedApp),
    revokeWrappedAppGrant: bindCtx(ctx, revokeWrappedAppGrant),
    handoffWrappedApp: bindCtx(ctx, handoffWrappedApp),
    openWrappedWindow: bindCtx(ctx, openWrappedWindow),
    resizeHandoff: bindCtx(ctx, resizeHandoff),
    listWrappedWindows: bindCtx(ctx, listWrappedWindows),
    reopenWrappedWindow: bindCtx(ctx, reopenWrappedWindow),
    readWrappedWindow: bindCtx(ctx, readWrappedWindow),
    wrappedWindowFiles: bindCtx(ctx, wrappedWindowFiles),
    buildWrappedWindowPrompt: bindCtx(ctx, buildWrappedWindowPrompt),
    recordWrappedPromptCopied: bindCtx(ctx, recordWrappedPromptCopied),
    closeHandoff: bindCtx(ctx, closeHandoff),
    proveWrappedApp: bindCtx(ctx, proveWrappedApp),
    wrappedAppManifests: bindCtx(ctx, wrappedAppManifests),
  };
}
