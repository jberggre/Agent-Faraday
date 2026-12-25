// Requests for the add-provider wizard. Built on the shared api helper.
// The key is only ever sent (PUT .../secret); the daemon never returns it, so the page never holds it after saving.
import { apiGet, apiPost, apiPut } from "./api.ts";

export type ProviderAuth = "key" | "oauth-pkce" | "cli-login";

/** One catalog entry as served by GET /api/providers/catalog. */
export interface ProviderEntry {
  id: string;
  label: string;
  baseUrlTemplate?: string;
  defaultModel: string;
  signup: string;
  keyHelp: string;
  auth: ProviderAuth;
  cardNote: string;
  handUseOnly?: boolean;
  added: boolean;
  hasSecret: boolean;
}

export interface ProviderTestResult {
  ok: boolean;
  status: string;
}

export async function loadProviderCatalog(): Promise<ProviderEntry[]> {
  const res = await apiGet<{ providers: ProviderEntry[] }>("/providers/catalog");
  return res.providers;
}

/** Sends the key once. The caller clears its field on success and never keeps the value. */
export async function saveProviderKey(id: string, value: string): Promise<void> {
  await apiPut<{ hasSecret: boolean }>(`/providers/${id}/secret`, { value });
}

export async function addProvider(id: string, model: string, accountId?: string): Promise<void> {
  const payload: { model: string; accountId?: string } = { model };
  if (accountId && accountId.trim().length > 0) payload.accountId = accountId.trim();
  await apiPost<{ added: boolean }>(`/providers/${id}/add`, payload);
}

/** Only called once OPENROUTER_OAUTH_ROUTE_EXISTS is true; until then the button stays disabled. */
export async function startOpenRouterSignIn(): Promise<{ url?: string }> {
  return apiPost<{ url?: string }>("/providers/openrouter/oauth/start");
}

export async function testProvider(id: string): Promise<ProviderTestResult> {
  return apiPost<ProviderTestResult>(`/providers/${id}/test`);
}
