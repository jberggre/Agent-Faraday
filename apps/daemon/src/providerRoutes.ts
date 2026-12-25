// Owner routes for adding a free provider and saving its key. Pure: each call returns a status and a JSON body.
// The key arrives only in PUT .../secret, is written through saveProviderKey, and is never returned or audited.
import { FREE_PROVIDERS, SecretStore, addProvider, clearNeedsSignIn, exchangeOpenRouterCode, finishOpenRouterAuth, isLocalCallback, markNeedsSignIn, saveProviderKey, scrubSecrets, startOpenRouterAuth } from "@faraday/kernel";
import type { FaradayService, FreeProvider } from "@faraday/kernel";

type Json = Record<string, unknown>;

export interface ProviderRouteResult {
  status: number;
  body: Json;
  // Set only for a browser redirect (the OAuth callback).
  redirect?: string;
}

// origin is the daemon's own address (http://host:port); query is the request's search parameters.
export interface ProviderRouteContext {
  origin: string;
  query: URLSearchParams;
}

const ITEM_PATH = /^\/api\/providers\/([a-z0-9-]+)(?:\/(add|secret|test))?$/;
const TEST_TIMEOUT_MS = 15_000;

export async function routeProviders(service: FaradayService, method: string, path: string, body: Json, ctx?: ProviderRouteContext): Promise<ProviderRouteResult | null> {
  if (method === "GET" && path === "/api/providers/catalog") return catalog(service);
  if (method === "POST" && path === "/api/providers/openrouter/oauth/start") return openRouterStart(ctx);
  if (method === "GET" && path === "/api/providers/openrouter/oauth/callback") return openRouterCallback(service, ctx);
  const match = ITEM_PATH.exec(path);
  if (!match) return null;
  const id = match[1] ?? "";
  const action = match[2];
  const entry = FREE_PROVIDERS.find((item) => item.id === id);
  if (!entry) return fail(404, "No such provider.");
  if (method === "POST" && action === "add") return add(service, entry, body);
  if (method === "PUT" && action === "secret") return saveKey(service, entry, body);
  if (method === "DELETE" && action === "secret") {
    new SecretStore(service.dataDir).delete(entry.id);
    service.audit("provider.secret.remove", `secret removed for ${entry.id}`, {});
    return done(200, { hasSecret: false });
  }
  if (method === "POST" && action === "test") return testProvider(service, entry);
  return null;
}

function catalog(service: FaradayService): ProviderRouteResult {
  const configured = new Set(service.config.config.models.providers.map((provider) => provider.id));
  const providers = FREE_PROVIDERS.map((entry) => ({
    ...entry,
    added: configured.has(entry.id),
    hasSecret: new SecretStore(service.dataDir).has(entry.id),
  }));
  return done(200, { providers });
}

function add(service: FaradayService, entry: FreeProvider, body: Json): ProviderRouteResult {
  if (body.model !== undefined && typeof body.model !== "string") return fail(400, "Model must be text.");
  if (body.accountId !== undefined && typeof body.accountId !== "string") return fail(400, "Account id must be text.");
  try {
    addProvider(service.config, entry, { model: body.model as string | undefined, accountId: body.accountId as string | undefined });
  } catch (error) {
    return fail(400, error instanceof Error ? error.message : "Could not add provider.");
  }
  service.audit("provider.add", `provider added: ${entry.id}`, {});
  return done(200, { added: true });
}

function saveKey(service: FaradayService, entry: FreeProvider, body: Json): ProviderRouteResult {
  if (entry.auth !== "key" && entry.auth !== "oauth-pkce") return fail(400, `${entry.label} does not take a pasted key.`);
  if (typeof body.value !== "string") return fail(400, "Key must be text.");
  try {
    saveProviderKey(service.dataDir, service.config, entry.id, body.value);
  } catch (error) {
    // Error text from the store names the rule, never the value.
    return fail(400, error instanceof Error ? error.message : "Could not save the key.");
  }
  service.audit("provider.secret.save", `secret saved for ${entry.id}`, {});
  return done(200, { hasSecret: true });
}

// One tiny request to the provider. A 401 marks it "needs sign-in" until a new key is saved.
async function testProvider(service: FaradayService, entry: FreeProvider): Promise<ProviderRouteResult> {
  const provider = service.config.config.models.providers.find((item) => item.id === entry.id);
  if (!provider) return done(200, { ok: false, status: "not added" });
  const key = service.gateway.deps.keyFor?.(provider.secretId, provider.apiKeyEnv) ?? "";
  if (!key) return done(200, { ok: false, status: "no key saved" });
  let status: string;
  let ok = false;
  try {
    const res = await fetch(`${provider.baseUrl.replace(/\/$/, "")}/chat/completions`, {
      method: "POST",
      headers: { authorization: `Bearer ${key}`, "content-type": "application/json" },
      body: JSON.stringify({ model: provider.model, max_tokens: 1, messages: [{ role: "user", content: "ping" }] }),
      signal: AbortSignal.timeout(TEST_TIMEOUT_MS),
    });
    await res.body?.cancel();
    if (res.status === 401) {
      markNeedsSignIn(entry.id);
      status = "needs sign-in";
    } else if (res.ok) {
      clearNeedsSignIn(entry.id);
      ok = true;
      status = "ok";
    } else {
      status = `rejected (HTTP ${res.status})`;
    }
  } catch (error) {
    status = `unreachable: ${scrubSecrets(error instanceof Error ? error.message : "error", [key])}`;
  }
  service.audit("provider.test", `provider test ${entry.id}: ${status}`, {});
  return done(200, { ok, status });
}

function done(status: number, body: Json): ProviderRouteResult {
  return { status, body: { ok: true, ...body } };
}

function fail(status: number, error: string): ProviderRouteResult {
  return { status, body: { ok: false, error } };
}

// Start: returns the OpenRouter authorization URL. The callback is built from the daemon's own address and must be local.
function openRouterStart(ctx: ProviderRouteContext | undefined): ProviderRouteResult {
  if (!ctx || !isLocalCallback(ctx.origin)) return fail(400, "Sign-in needs a local address (localhost or 127.0.0.1).");
  try {
    const started = startOpenRouterAuth(`${ctx.origin}/api/providers/openrouter/oauth/callback`, new Date().toISOString());
    return done(200, { url: started.url });
  } catch (error) {
    return fail(400, error instanceof Error ? error.message : "Could not start sign-in.");
  }
}

// Callback: the browser arrives here with code and state. Only a pending, unexpired state can save a key.
async function openRouterCallback(service: FaradayService, ctx: ProviderRouteContext | undefined): Promise<ProviderRouteResult> {
  if (!ctx || !isLocalCallback(ctx.origin)) return fail(400, "Sign-in needs a local address (localhost or 127.0.0.1).");
  const outcome = await finishOpenRouterAuth(
    { state: ctx.query.get("state") ?? "", code: ctx.query.get("code") ?? "" },
    {
      exchange: exchangeOpenRouterCode,
      save: (key) => saveProviderKey(service.dataDir, service.config, "openrouter", key),
      now: new Date().toISOString(),
    },
  );
  if (outcome !== "saved") {
    service.audit("provider.oauth.refused", "OpenRouter sign-in refused", {});
    return fail(400, "Sign-in was refused. Start again from the Providers page.");
  }
  service.audit("provider.oauth.save", "OpenRouter key saved from sign-in", {});
  return { status: 302, body: { ok: true, saved: true }, redirect: `${ctx.origin}/#providers` };
}
