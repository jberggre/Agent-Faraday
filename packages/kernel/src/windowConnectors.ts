// Names of the windowed connectors. Kept apart from wrappedApps.ts, which opens terminal windows, so
// modules that only need the names (the MCP policy and sandbox) never load window code.
export const WINDOW_CONNECTORS = ["freebuff", "deepai-code"] as const;
export type WindowConnector = (typeof WINDOW_CONNECTORS)[number];
