// Which outside tools are worth showing: the ones on this computer that can be used, and the two Faraday can hand
// a job to. Pure functions, so tests can import them.
import type { ConnectionView, HelperInfo, WrappedAppInfo } from "@faraday/protocol";

/** Claude Code and the Antigravity CLI: the only tools Faraday hands a job to on its own offer. */
export function isHandOffHelper(tool: Pick<ConnectionView, "id">): boolean {
  return tool.id === "claude" || tool.id === "agy";
}

/** Shown in the marketplace: installed already, or one of the two worth installing. */
export function isOffered(tool: Pick<ConnectionView, "id" | "installed">): boolean {
  return tool.installed || isHandOffHelper(tool);
}

/** Gemini CLI is discontinued and Freebuff is only ever run by hand, so neither is a helper Faraday can use. */
export function canBeUsed(helper: Pick<HelperInfo, "id">): boolean {
  return helper.id !== "gemini" && helper.id !== "freebuff";
}

/** Something the owner has allowed or used, or that is blocked. */
export function isAppInUse(app: Pick<WrappedAppInfo, "grant" | "receipts" | "status">): boolean {
  return Boolean(app.grant) || app.receipts.length > 0 || app.status === "blocked";
}

const CONNECTION_FOR: Record<string, string> = { "claude-code": "claude", antigravity: "agy" };
/** Built into Faraday, so there is nothing to install. */
const BUILT_IN = new Set(["browser-handoff", "terminal-handoff"]);

export function isAppOnThisComputer(
  app: Pick<WrappedAppInfo, "grant" | "receipts" | "status"> & { manifest: { id: string } },
  connections: Array<Pick<ConnectionView, "id" | "installed">>,
): boolean {
  const id = CONNECTION_FOR[app.manifest.id] ?? app.manifest.id;
  return BUILT_IN.has(app.manifest.id) || isAppInUse(app) || connections.some((tool) => tool.id === id && tool.installed);
}
