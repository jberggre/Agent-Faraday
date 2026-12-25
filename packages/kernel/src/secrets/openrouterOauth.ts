// OpenRouter sign-in with PKCE (S256). Source page read on 2026-12-20:
// https://openrouter.ai/docs/use-cases/oauth-pkce
// Authorization: https://openrouter.ai/auth with callback_url, code_challenge, code_challenge_method=S256.
// Exchange: POST https://openrouter.ai/api/v1/auth/keys with JSON { code, code_verifier, code_challenge_method: "S256" };
// the key is in the response field "key". Pending states live in memory only, are single-use, and expire after 10 minutes.
import { createHash, randomBytes } from "node:crypto";

const AUTH_URL = "https://openrouter.ai/auth";
const EXCHANGE_URL = "https://openrouter.ai/api/v1/auth/keys";
const EXPIRY_MS = 10 * 60 * 1000;
const EXCHANGE_TIMEOUT_MS = 15_000;

interface Pending {
  verifier: string;
  createdAt: number;
}

const pending = new Map<string, Pending>();

export interface FinishDeps {
  exchange: (code: string, verifier: string) => Promise<{ key: string }>;
  // Saves the key (the route passes a saveProviderKey call bound to the data folder and config).
  save: (key: string) => void;
  now: string;
}

// Only http on localhost or 127.0.0.1, with any port and the callback path. Anything else is refused.
export function isLocalCallback(callbackUrl: string): boolean {
  let parsed: URL;
  try {
    parsed = new URL(callbackUrl);
  } catch {
    return false;
  }
  return parsed.protocol === "http:" && (parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1");
}

// Builds the authorization URL. The state rides inside callback_url, because the documented callback returns only "code".
export function startOpenRouterAuth(callbackUrl: string, now: string): { url: string; state: string } {
  if (!isLocalCallback(callbackUrl)) throw new Error("Sign-in callback must be http://localhost or http://127.0.0.1.");
  const verifier = randomBytes(32).toString("base64url");
  const challenge = createHash("sha256").update(verifier).digest("base64url");
  const state = randomBytes(24).toString("base64url");
  const nowMs = Date.parse(now);
  for (const [key, entry] of pending) {
    if (nowMs - entry.createdAt > EXPIRY_MS) pending.delete(key);
  }
  pending.set(state, { verifier, createdAt: nowMs });
  const back = new URL(callbackUrl);
  back.searchParams.set("state", state);
  const url = new URL(AUTH_URL);
  url.searchParams.set("callback_url", back.toString());
  url.searchParams.set("code_challenge", challenge);
  url.searchParams.set("code_challenge_method", "S256");
  return { url: url.toString(), state };
}

// The state is consumed on first use, so a reused or unknown state is refused without touching the store.
export async function finishOpenRouterAuth(args: { state: string; code: string }, deps: FinishDeps): Promise<"saved" | "refused"> {
  const entry = pending.get(args.state);
  pending.delete(args.state);
  if (!entry) return "refused";
  if (Date.parse(deps.now) - entry.createdAt > EXPIRY_MS) return "refused";
  if (typeof args.code !== "string" || args.code.length === 0) return "refused";
  let key: string;
  try {
    key = (await deps.exchange(args.code, entry.verifier)).key;
    deps.save(key);
  } catch {
    // Errors are not returned: they could echo a key or the code.
    return "refused";
  }
  return "saved";
}

// Real exchange used by the route. Errors never include the code, the verifier or the response body.
export async function exchangeOpenRouterCode(code: string, verifier: string): Promise<{ key: string }> {
  const res = await fetch(EXCHANGE_URL, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ code, code_verifier: verifier, code_challenge_method: "S256" }),
    signal: AbortSignal.timeout(EXCHANGE_TIMEOUT_MS),
  });
  if (!res.ok) throw new Error(`OpenRouter exchange failed (HTTP ${res.status})`);
  const data = (await res.json()) as { key?: unknown };
  if (typeof data.key !== "string" || data.key.length === 0) throw new Error("OpenRouter returned no key");
  return { key: data.key };
}
