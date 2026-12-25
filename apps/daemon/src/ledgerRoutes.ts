// Read-only route for the usage ledger. Pure: routeLedger returns a status and a JSON body, or null for any path it does not own.
// The ledger lives at <dataDir>/ledger.db. It is opened through openLedger (the same opener shadow mode uses), which migrates and seeds safely; opening creates the file on first view.
// Any failure to open or read gives an empty list, so no error text or folder path reaches the browser.
import { DatabaseSync } from "node:sqlite";
import { SecretStore, canonicalIso, nextReset, openLedger, providerNeedsSignIn, readPool, remainingFraction, type FaradayService, type PoolKind } from "@faraday/kernel";
import { applyFitUpdate, dismissFitUpdate } from "../../../packages/kernel/src/ledger/routingConfig.ts";

export type LedgerRouteResult =
  | { status: number; body: { ok: true; pools: LedgerPoolView[] } | { ok: false; error: string; pools: [] } }
  | { status: number; body: { ok: true; updates: FitUpdateView[] } | { ok: false; error: string; updates: [] } }
  | { status: number; body: { ok: true; applied: string } | { ok: false; error: string } }
  | { status: number; body: { ok: true; dismissed: string } | { ok: false; error: string } };

export interface FitUpdateView {
  id: string;
  stepKind: string;
  providerId: string;
  newValue: number;
  source: string;
  reason: string;
  proposedAt: string;
}

export interface LedgerPoolView {
  id: string;
  label: string;
  kind: PoolKind;
  windows: LedgerWindowView[];
  lastEventAt: string | null;
  link: PoolLink;
}

export interface PoolLink {
  /** ready: connected. unchecked: there, but never proven to work. off: not connected. */
  state: "ready" | "unchecked" | "off";
  label: string;
  /** Where to connect it from, or null when the hint is all there is. */
  connect: "provider" | "marketplace" | null;
  hint?: string;
}

export interface LedgerService {
  dataDir: string;
  /** true when a key for this online provider is saved and has not been rejected. */
  hasKey?: (provider: string) => boolean;
  helperState?: (helper: string) => "not_installed" | "installed" | "needs_login" | "connected";
}

export interface LedgerWindowView {
  name: string;
  /** null when nothing has been counted or reported, or the service is not connected. */
  remainingFraction: number | null;
  basis: "none" | "counted" | "reported";
  limit: number;
  unit: string;
  resetAt: string | null;
  limitSource: string;
}

interface PoolRow {
  id: string;
  label: string;
  kind: PoolKind;
  owner_reserve: number;
}

const PATH = "/api/ledger/pools";
const FIT_UPDATES_PATH = "/api/ledger/fit-updates";
const APPLY_FIT_UPDATE_RE = /^\/api\/ledger\/fit-updates\/([^/]+)\/apply$/;
const DISMISS_FIT_UPDATE_RE = /^\/api\/ledger\/fit-updates\/([^/]+)\/dismiss$/;

/** What the allowances table needs to know about a running Faraday. Keys are only checked for presence. */
export function ledgerService(service: FaradayService): LedgerService {
  return {
    dataDir: service.dataDir,
    hasKey: (id) => {
      const provider = service.config.config.models.providers.find((p) => p.id === id);
      if (!provider || providerNeedsSignIn(id)) return false;
      return Boolean(process.env[provider.apiKeyEnv]) || (provider.secretId !== undefined && new SecretStore(service.dataDir).has(provider.secretId));
    },
    helperState: (id) => service.connections.connections().find((c) => c.id === id)?.state ?? "not_installed",
  };
}

/** Answers GET /api/ledger/pools, GET /api/ledger/fit-updates, and POST /api/ledger/fit-updates/:id/{apply,dismiss}. */
export function routeLedger(
  service: LedgerService,
  method: string,
  path: string,
  now: string = new Date().toISOString(),
): LedgerRouteResult | null {
  if (method === "GET" && path === PATH) {
    try {
      return { status: 200, body: { ok: true, pools: listPools(service, now) } };
    } catch {
      return { status: 500, body: { ok: false, error: "Could not read usage ledger.", pools: [] } };
    }
  }
  if (method === "GET" && path === FIT_UPDATES_PATH) {
    try {
      return { status: 200, body: { ok: true, updates: listPendingFitUpdates(service.dataDir, now) } };
    } catch {
      return { status: 500, body: { ok: false, error: "Could not read suggested score updates.", updates: [] } };
    }
  }
  const applyMatch = method === "POST" ? APPLY_FIT_UPDATE_RE.exec(path) : null;
  if (applyMatch) {
    let id: string;
    try {
      id = decodeURIComponent(applyMatch[1]!);
    } catch {
      return { status: 400, body: { ok: false, error: "Invalid score update id." } };
    }
    return handleApplyFitUpdate(service.dataDir, id, now);
  }
  const dismissMatch = method === "POST" ? DISMISS_FIT_UPDATE_RE.exec(path) : null;
  if (dismissMatch) {
    let id: string;
    try {
      id = decodeURIComponent(dismissMatch[1]!);
    } catch {
      return { status: 400, body: { ok: false, error: "Invalid score update id." } };
    }
    return handleDismissFitUpdate(service.dataDir, id, now);
  }
  return null;
}

interface FitUpdateRow {
  id: string;
  step_kind: string;
  provider_id: string;
  new_value: number;
  source: string;
  reason: string;
  proposed_at: string;
}

function listPendingFitUpdates(dataDir: string, now: string): FitUpdateView[] {
  let db: DatabaseSync | undefined;
  try {
    const handle = openLedger(dataDir, canonicalIso(now));
    db = handle;
    const rows = handle
      .prepare(
        `SELECT id, step_kind, provider_id, new_value, source, reason, proposed_at
         FROM fit_update WHERE status = 'pending' ORDER BY proposed_at DESC, id`,
      )
      .all() as unknown as FitUpdateRow[];
    return rows.map((r) => ({
      id: r.id,
      stepKind: r.step_kind,
      providerId: r.provider_id,
      newValue: r.new_value,
      source: r.source,
      reason: r.reason,
      proposedAt: r.proposed_at,
    }));
  } finally {
    db?.close();
  }
}

function handleApplyFitUpdate(dataDir: string, id: string, now: string): LedgerRouteResult {
  let db: DatabaseSync | undefined;
  try {
    const handle = openLedger(dataDir, canonicalIso(now));
    db = handle;
    applyFitUpdate(handle, id, canonicalIso(now));
    return { status: 200, body: { ok: true, applied: id } };
  } catch (err) {
    const msg = err instanceof Error ? err.message : "";
    if (msg.startsWith("no fit update ")) {
      return { status: 404, body: { ok: false, error: "Score update not found." } };
    }
    if (msg.includes(" is already ")) {
      return { status: 409, body: { ok: false, error: "Score update was already applied." } };
    }
    return { status: 500, body: { ok: false, error: "Could not apply score update." } };
  } finally {
    db?.close();
  }
}

function handleDismissFitUpdate(dataDir: string, id: string, now: string): LedgerRouteResult {
  let db: DatabaseSync | undefined;
  try {
    const handle = openLedger(dataDir, canonicalIso(now));
    db = handle;
    dismissFitUpdate(handle, id);
    return { status: 200, body: { ok: true, dismissed: id } };
  } catch (err) {
    const msg = err instanceof Error ? err.message : "";
    if (msg.startsWith("no fit update ")) {
      return { status: 404, body: { ok: false, error: "Score update not found." } };
    }
    if (msg.includes(" is already ")) {
      return { status: 409, body: { ok: false, error: "Score update was already handled." } };
    }
    return { status: 500, body: { ok: false, error: "Could not dismiss score update." } };
  } finally {
    db?.close();
  }
}

/**
 * How a pool can be reached today. null means there is nothing to show: it is not connected and Faraday has no way to
 * connect it (the Gemini CLI is discontinued, and SambaNova is not a provider that can be added here).
 */
function linkOf(service: LedgerService, members: string[]): PoolLink | null {
  if (members.some((m) => service.hasKey?.(m))) return { state: "ready", label: "Key saved", connect: null };
  const states = members.map((m) => service.helperState?.(m) ?? "not_installed");
  if (states.includes("connected")) return { state: "ready", label: "Connected", connect: null };
  if (states.includes("needs_login")) return { state: "unchecked", label: "Needs sign-in", connect: "marketplace" };
  if (states.includes("installed")) return { state: "unchecked", label: "Installed, not tested yet", connect: "marketplace" };
  const off = { state: "off", label: "Not connected" } as const;
  if (members.includes("openrouter")) return { ...off, connect: "provider" };
  if (members.includes("agy")) return { ...off, connect: "marketplace" };
  if (members.includes("copilot")) return { ...off, connect: null, hint: "Install the GitHub Copilot CLI and sign in. It then shows in the Marketplace." };
  return null;
}

/** Opens the ledger, seeding it only when the file is new. Throws when it cannot be opened or read. */
function listPools(service: LedgerService, now: string): LedgerPoolView[] {
  let db: DatabaseSync | undefined;
  try {
    const handle = openLedger(service.dataDir, canonicalIso(now));
    db = handle;
    const at = canonicalIso(now);
    const rows = handle.prepare("SELECT id, label, kind, owner_reserve FROM pool WHERE enabled = 1 ORDER BY id").all() as unknown as PoolRow[];
    return rows.flatMap((row) => {
      const members = handle.prepare("SELECT provider FROM pool_member WHERE pool_id = ?").all(row.id) as Array<{ provider: string }>;
      const link = linkOf(service, members.map((m) => m.provider));
      return link ? [viewOf(handle, row, at, link)] : [];
    });
  } finally {
    db?.close();
  }
}

function viewOf(db: DatabaseSync, row: PoolRow, at: string, link: PoolLink): LedgerPoolView {
  const read = readPool(db, row, at);
  const windows = read.windows.map((w) => ({
    name: w.state.name,
    remainingFraction: link.state !== "off" && w.basis !== "none" ? remainingFraction(w.limit, w.state.used) : null,
    basis: w.basis,
    limit: w.limit,
    unit: w.unit,
    resetAt: nextReset(w.state.anchor, at),
    limitSource: w.limitSource,
  }));
  const last = db
    .prepare(
      `SELECT MAX(at) AS last FROM (
         SELECT e.at AS at FROM usage_event e
          WHERE e.at <= ?1 AND EXISTS (SELECT 1 FROM pool_member m WHERE m.pool_id = ?2 AND m.provider = e.provider
                                       AND (m.model = '*' OR m.model = e.model))
         UNION ALL
         SELECT c.at FROM usage_correction c JOIN window_instance i ON i.id = c.window_instance_id
           JOIN pool_window w ON w.id = i.window_id WHERE w.pool_id = ?2 AND c.at <= ?1)`,
    )
    .get(at, row.id) as { last: string | null } | undefined;
  return { id: row.id, label: row.label, kind: row.kind, windows, lastEventAt: last?.last ?? null, link };
}
