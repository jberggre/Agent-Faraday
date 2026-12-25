// Usage learning for the model gateway: sets ModelGateway.deps.onProviderCall so hosted calls feed the
// usage ledger (token counts, limit errors with their reset, rate-limit headers, the OpenRouter key
// probe). Off unless FARADAY_SHADOW_ROUTER=1 or FARADAY_PLANS=1 when the daemon starts; with neither
// set the gateway has no observer and nothing changes. The ledger opens lazily on the first call.
// The key for the probe is read through the gateway's own key lookup here and never leaves this file.
import type { DatabaseSync } from "node:sqlite";
import {
  FREE_PROVIDERS,
  LedgerStore,
  handleProviderCall,
  openLedger,
  probeOpenRouterKey,
  type FaradayService,
  type ProviderCallInfo,
} from "@faraday/kernel";

export type UsageWiringOptions = { fetch?: typeof fetch; now?: () => string; log?: (message: string) => void };

type Wired = { db: DatabaseSync | null; ledger: LedgerStore | null; failed: boolean };
const wired = new WeakMap<FaradayService, Wired>();

function isOpenRouterHost(baseUrl: string): boolean {
  try {
    const url = new URL(baseUrl);
    return url.protocol === "https:" && url.hostname === "openrouter.ai";
  } catch {
    return false;
  }
}

/** True when either ledger flag is on. */
export function usageLearningEnabled(): boolean {
  return process.env.FARADAY_SHADOW_ROUTER === "1" || process.env.FARADAY_PLANS === "1";
}

function ledgerFor(service: FaradayService, state: Wired, now: string, log: (m: string) => void): LedgerStore | null {
  if (state.ledger !== null || state.failed) return state.ledger;
  try {
    state.db = openLedger(service.dataDir, now);
    state.ledger = new LedgerStore(state.db);
  } catch (error) {
    state.failed = true;
    log(`usage learning disabled: ${error instanceof Error ? error.name : "error"}`);
  }
  return state.ledger;
}

/** Sets the gateway observer when a ledger flag is on. Returns whether it was set. */
export function attachUsageLearning(service: FaradayService, options: UsageWiringOptions = {}): boolean {
  if (!usageLearningEnabled() || wired.has(service)) return false;
  const state: Wired = { db: null, ledger: null, failed: false };
  wired.set(service, state);
  const now = options.now ?? (() => new Date().toISOString());
  const log = options.log ?? ((message: string) => console.warn(message));
  // Looked up at call time, so a fetch replaced after start (as tests do) is the one used.
  const fetchFn: typeof fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  service.gateway.deps.onProviderCall = (info: ProviderCallInfo) => {
    try {
      const at = now();
      const ledger = ledgerFor(service, state, at, log);
      if (ledger === null) return;
      const usageKind = FREE_PROVIDERS.find((p) => p.id === info.providerId)?.usage;
      const probe = usageKind === "openrouter-key"
        ? async () => {
          const provider = service.config.config.models.providers.find((p) => p.id === info.providerId);
          // The key only ever goes to OpenRouter itself, never to a proxy configured under the same id.
          if (!provider || !isOpenRouterHost(provider.baseUrl)) return;
          const key = service.gateway.deps.keyFor?.(provider.secretId, provider.apiKeyEnv) ?? "";
          for (const pool of ledger.windowsFor(info.providerId, info.model, at)) {
            await probeOpenRouterKey(fetchFn, key, at, ledger, pool.poolId, log);
          }
        }
        : undefined;
      handleProviderCall(ledger, info, { now: at, usageKind, probe, log });
    } catch {
      // Usage learning never breaks a model call.
    }
  };
  return true;
}

/** Removes the observer and closes the ledger handle. Called when the daemon stops. */
export function detachUsageLearning(service: FaradayService): void {
  const state = wired.get(service);
  if (!state) return;
  wired.delete(service);
  service.gateway.deps.onProviderCall = undefined;
  try {
    state.db?.close();
  } catch {
    // Already closed.
  }
}
