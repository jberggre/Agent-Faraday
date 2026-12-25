// Turns one hosted provider call, as the model gateway reports it, into ledger learning: a success
// records its token counts (and the headers, for providers whose usage kind is "headers"); a limit
// error records the ledger's limit-error lowering with the parsed reset time; a 401 changes nothing.
// Only ids, a status, token counts and header figures arrive here; never a key or a prompt. Never throws.
import { randomUUID } from "node:crypto";
import { parseLimitError } from "../limitErrors.ts";
import type { LedgerStore } from "./ledgerStore.ts";
import { recordGatewayUsage, recordLimitError, recordRateLimitHeaders, resetFromHeaders, type Log } from "./usageProbes.ts";

/** What the gateway passes for one hosted call. Mirrors ProviderCallInfo in models.ts. */
export type ProviderCall = {
  providerId: string;
  model: string;
  status: number;
  headers: Headers;
  responseId?: string;
  tokensIn?: number;
  tokensOut?: number;
  errorText?: string;
};

export type ProviderCallContext = {
  now: string;
  /** The provider's catalog usage kind; "headers" records rate-limit headers, "openrouter-key" runs the probe. */
  usageKind?: "openrouter-key" | "headers" | "none";
  /** Starts the key probe (itself limited to once per 5 minutes per pool). Called only after a success. */
  probe?: () => Promise<unknown>;
  log?: Log;
};

function isLimit(call: ProviderCall, now: string): { limit: boolean; resetAt?: string } {
  if (call.status === 401) return { limit: false };
  const parsed = parseLimitError(call.errorText ?? `HTTP ${call.status}`, now);
  const limit = call.status === 429 || parsed.kind !== "none";
  return { limit, resetAt: resetFromHeaders(call.headers, now) ?? parsed.resetAt };
}

export function handleProviderCall(ledger: LedgerStore, call: ProviderCall, ctx: ProviderCallContext): void {
  try {
    const pools = ledger.windowsFor(call.providerId, call.model, ctx.now).map((p) => p.poolId);
    if (pools.length === 0) return;
    const ok = call.status >= 200 && call.status < 300;
    if (ok) {
      const key = call.responseId ? `${call.providerId}:${call.responseId}` : `${call.providerId}:${randomUUID()}`;
      recordGatewayUsage(ledger, pools[0], {
        provider: call.providerId,
        model: call.model,
        tokensIn: call.tokensIn ?? 0,
        tokensOut: call.tokensOut ?? 0,
        at: ctx.now,
      }, key);
    } else {
      const verdict = isLimit(call, ctx.now);
      if (verdict.limit) {
        recordLimitError(ledger, {
          provider: call.providerId,
          model: call.model,
          at: ctx.now,
          idemKey: `limit:${call.providerId}:${call.model}:${ctx.now}`,
          resetAt: verdict.resetAt,
        }, ctx.log);
      }
    }
    if (ctx.usageKind === "headers" && call.status !== 401) {
      for (const poolId of pools) recordRateLimitHeaders(ledger, poolId, call.headers, ctx.now, ctx.log);
    }
    if (ok && ctx.usageKind === "openrouter-key" && ctx.probe) {
      ctx.probe().catch(() => undefined);
    }
  } catch {
    // Learning from usage must never break a model call.
  }
}
