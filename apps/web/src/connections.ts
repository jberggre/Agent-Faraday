// Client for the connections routes: install commands to copy, and the existing
// proof on click. Claude Code and Antigravity are set up with one button instead (linkApi.ts).

import { useCallback, useEffect, useState } from "react";
import type { ConnectionCheckResult, ConnectionInstallPlan, ConnectionView } from "@faraday/protocol";
import { apiGet, apiPost } from "./api.ts";

export function useConnections() {
  const [connections, setConnections] = useState<ConnectionView[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setConnections(await apiGet<ConnectionView[]>("/connections"));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { connections, error, reload };
}

export function checkConnection(id: string): Promise<ConnectionCheckResult> {
  return apiPost<ConnectionCheckResult>("/connections/check", { id });
}

export function installPlan(id: string): Promise<ConnectionInstallPlan> {
  return apiPost<ConnectionInstallPlan>("/connections/install", { id });
}

export { isConnectedHelper, helperDisplayState } from "./helperState.ts";

export const CONNECTION_STATE_LABEL: Record<ConnectionView["state"], string> = {
  not_installed: "Not installed",
  installed: "Installed, not tested yet",
  needs_login: "Needs sign-in",
  connected: "Connected",
};
