// Routes of the one-button link for Claude Code and Antigravity. The caller checks who is asking.

import type { FaradayService } from "@faraday/kernel";
import type { LinkStatus } from "@faraday/protocol";

export function routeLink(service: FaradayService, method: string, parts: string[], body: Record<string, unknown>): LinkStatus | LinkStatus[] | null {
  const linker = service.connections.linker;
  const [, , id, action, more] = parts;
  if (method === "GET" && !id) return ["claude", "agy"].map((each) => linker.status(each));
  if (method !== "POST" || !id || more) return null;
  if (action === "start") return linker.start(id, { install: body.install === true });
  if (action === "cancel") return linker.cancel(id);
  if (action === "signed-in") return linker.nudge(id);
  return null;
}
