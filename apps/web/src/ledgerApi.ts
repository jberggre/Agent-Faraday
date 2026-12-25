// Read-only request for the Allowances table and owner-approved fit update actions. Response types live here, not in the daemon, so the page stays self-contained.
import { apiGet, apiPost } from "./api.ts";

export interface LedgerWindow {
  name: string;
  remainingFraction: number | null;
  basis: "none" | "counted" | "reported";
  limit: number;
  unit: string;
  resetAt: string | null;
  limitSource: string;
}

export interface LedgerPool {
  id: string;
  label: string;
  kind: string;
  windows: LedgerWindow[];
  lastEventAt: string | null;
  link: { state: "ready" | "unchecked" | "off"; label: string; connect: "provider" | "marketplace" | null; hint?: string };
}

export interface FitUpdate {
  id: string;
  stepKind: string;
  providerId: string;
  newValue: number;
  source: string;
  reason: string;
  proposedAt: string;
}

/** GET /api/ledger/pools. The daemon answers an empty list, not an error, when the ledger cannot be read. */
export async function loadLedgerPools(): Promise<LedgerPool[]> {
  const res = await apiGet<{ pools: LedgerPool[] }>("/ledger/pools");
  return res.pools;
}

/** GET /api/ledger/fit-updates. Returns pending outcome-driven score updates. */
export async function loadPendingFitUpdates(): Promise<FitUpdate[]> {
  const res = await apiGet<{ updates: FitUpdate[] }>("/ledger/fit-updates");
  return res.updates;
}

/** POST /api/ledger/fit-updates/:id/apply. Applies one pending score update. */
export async function applyFitUpdateRequest(id: string): Promise<void> {
  await apiPost(`/ledger/fit-updates/${encodeURIComponent(id)}/apply`);
}

/** POST /api/ledger/fit-updates/:id/dismiss. Dismisses one pending score update. */
export async function dismissFitUpdateRequest(id: string): Promise<void> {
  await apiPost(`/ledger/fit-updates/${encodeURIComponent(id)}/dismiss`);
}
