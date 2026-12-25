// Add-provider catalog: free tiers the owner can connect in Faraday.
// Base URLs and model ids come from official pages, cited in each comment.
// Entries that could not be confirmed are left out or have an empty baseUrl.
// Facts for card and limit notes come from the providers' own pages and are not re-verified.

import type { ConfigStore } from "../config.ts";

export interface FreeProvider {
  id: string;
  label: string;
  /** Empty when the provider has no confirmed OpenAI-compatible endpoint. */
  baseUrl: string;
  /** Set when the base URL needs an account id, e.g. Cloudflare. */
  baseUrlTemplate?: string;
  /** Empty when no model id is confirmed; the owner must then choose one. */
  defaultModel: string;
  kind: "openai";
  apiKeyEnv: string;
  signup: string;
  keyHelp: string;
  auth: "key" | "oauth-pkce" | "cli-login";
  usage?: "openrouter-key" | "headers" | "none";
  cardNote: string;
  handUseOnly?: boolean;
}

export const FREE_PROVIDERS: FreeProvider[] = [
  {
    // baseUrl: https://openrouter.ai/docs/quickstart (OpenAI SDK example).
    // signup points at the quickstart page; no sign-in page URL was confirmed.
    // No free model id was confirmed on that page, so defaultModel is empty.
    id: "openrouter",
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "OPENROUTER_API_KEY",
    signup: "https://openrouter.ai/docs/quickstart",
    keyHelp: "Sign in with OpenRouter, or paste a key from the OpenRouter keys page.",
    auth: "oauth-pkce",
    usage: "openrouter-key",
    cardNote: "Free models: 20 requests/min and 50/day. 1,000/day only after buying credits. Prompts may be used for training (unknown). Keep private chats local.",
  },
  {
    // baseUrl: https://console.groq.com/docs/openai (OpenAI SDK example).
    // defaultModel: llama-3.3-70b-versatile, from https://console.groq.com/docs/models.
    // signup points at the compatibility docs page; no sign-up URL was confirmed.
    id: "groq",
    label: "Groq",
    baseUrl: "https://api.groq.com/openai/v1",
    defaultModel: "llama-3.3-70b-versatile",
    kind: "openai",
    apiKeyEnv: "GROQ_API_KEY",
    signup: "https://console.groq.com/docs/openai",
    keyHelp: "Create a key in the Groq console and paste it here.",
    auth: "key",
    usage: "headers",
    cardNote: "Free plan limits and card requirement are not confirmed on an official page. Third-party figures conflict.",
  },
  {
    // baseUrl: https://docs.cohere.com/docs/compatibility-api (OpenAI SDK example).
    // defaultModel: command-a-plus-05-2026, from the same page's examples.
    id: "cohere",
    label: "Cohere (trial)",
    baseUrl: "https://api.cohere.ai/compatibility/v1",
    defaultModel: "command-a-plus-05-2026",
    kind: "openai",
    apiKeyEnv: "COHERE_API_KEY",
    signup: "https://docs.cohere.com/docs/compatibility-api",
    keyHelp: "Paste a trial key from the Cohere dashboard.",
    auth: "key",
    usage: "none",
    cardNote: "Trial key only: 1,000 calls/month and 20 chat calls/min. No production use.",
  },
  {
    // baseUrlTemplate: https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/
    // defaultModel: @cf/meta/llama-3.1-8b-instruct, from the same page.
    id: "cloudflare",
    label: "Cloudflare Workers AI",
    baseUrl: "",
    baseUrlTemplate: "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
    defaultModel: "@cf/meta/llama-3.1-8b-instruct",
    kind: "openai",
    apiKeyEnv: "CLOUDFLARE_API_TOKEN",
    signup: "https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/",
    keyHelp: "Needs your account id and an API token with Workers AI access.",
    auth: "key",
    usage: "none",
    cardNote: "Card requirement unknown. 10,000 Neurons/day shared across models.",
  },
  {
    id: "gemini",
    label: "Gemini CLI (Google sign-in)",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Uses the Connect window to sign in with Google.",
    auth: "cli-login",
    cardNote: "About 1,000 requests/day on the Google sign-in. Installed on this machine.",
  },
  {
    id: "agy",
    label: "Antigravity",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Uses the Connect window. Check usage on its Settings page.",
    auth: "cli-login",
    cardNote: "Free quota refreshed weekly, no number published. Installed on this machine.",
  },
  {
    id: "opencode",
    label: "OpenCode Zen",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Uses the Connect window.",
    auth: "cli-login",
    cardNote: "Free models for a limited time; caps unknown and models change. Installed on this machine.",
  },
  {
    id: "hermes",
    label: "Hermes (Nous Portal)",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Uses the Connect window.",
    auth: "cli-login",
    cardNote: "Card status conflicts between sources. Installed on this machine.",
  },
  {
    id: "qwen",
    label: "Qwen Code",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Uses the Connect window.",
    auth: "cli-login",
    cardNote: "Free tier reportedly ended in 2026-04 (third-party report only). Installed CLI needs a subscription or API key.",
  },
  {
    id: "freebuff",
    label: "Freebuff",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Hand use only. Faraday shows a reset reminder instead of connecting it.",
    auth: "cli-login",
    cardNote: "Ad-funded, no card. Registry blocks automation; account-strike risk.",
    handUseOnly: true,
  },
  {
    id: "deepai-code",
    label: "DeepAI Code",
    baseUrl: "",
    defaultModel: "",
    kind: "openai",
    apiKeyEnv: "",
    signup: "",
    keyHelp: "Hand use only until an automation mode is confirmed.",
    auth: "cli-login",
    cardNote: "250 Theos/day, no card. Automation policy unknown.",
    handUseOnly: true,
  },
];

export interface AddProviderOptions {
  model?: string;
  accountId?: string;
}

// Writes the provider into models.providers with its secret id and no key.
// Replaces any provider with the same id. Hand-use-only and CLI entries are refused.
export function addProvider(config: ConfigStore, entry: FreeProvider, opts: AddProviderOptions = {}): void {
  if (entry.handUseOnly) throw new Error(`${entry.label} is hand use only and cannot be added here.`);
  if (entry.auth === "cli-login") throw new Error(`${entry.label} connects through its own sign-in window.`);
  let baseUrl = entry.baseUrl;
  if (entry.baseUrlTemplate) {
    const accountId = opts.accountId?.trim() ?? "";
    if (!accountId) throw new Error(`${entry.label} needs an account id.`);
    baseUrl = entry.baseUrlTemplate.replace("{account_id}", encodeURIComponent(accountId));
  }
  const model = (opts.model ?? entry.defaultModel).trim();
  if (!model) throw new Error(`${entry.label} needs a model name.`);
  const record = {
    id: entry.id,
    label: entry.label,
    kind: entry.kind,
    baseUrl,
    model,
    apiKeyEnv: entry.apiKeyEnv,
    secretId: entry.id,
    private: false,
  };
  const current = config.config.models.providers;
  config.updateModels({ providers: [...current.filter((p) => p.id !== entry.id), record] });
}
