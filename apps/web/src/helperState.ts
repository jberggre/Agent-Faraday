// Helper states for Dock and Connect. Pure functions, no React, so tests can import them.
import type { HelperInfo } from "@faraday/protocol";

/** The one definition of "connected" for helpers: installed, proof passed for this version, not blocked. Same as canDelegate. */
export function isConnectedHelper(helper: HelperInfo): boolean {
  return helper.canDelegate === true && !helper.blockedReason;
}

/**
 * What a helper shows as. Only a helper that was never detected (not installed) is hidden.
 * An installed helper that is blocked or whose proof lapsed stays visible as "Needs check".
 */
export function helperDisplayState(helper: HelperInfo): "connected" | "needs-check" | "hidden" {
  if (!helper.installed) return "hidden";
  return isConnectedHelper(helper) ? "connected" : "needs-check";
}

/** What the everyday route really answers with. Faraday always has four routes, so counting them says nothing. */
export function answeringWith(routes: Array<{ route: string; chosen: string; kind: string }>): string {
  const auto = routes.find((r) => r.route === "auto");
  return !auto || auto.kind === "demo" ? "No model ready (demo only)" : auto.chosen;
}
