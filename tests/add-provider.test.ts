// Add-provider wizard: view models, step state, validation and plain-word results. Pure, no React.

import test from "node:test";
import assert from "node:assert/strict";
import { FREE_PROVIDERS } from "../packages/kernel/src/secrets/providerCatalog.ts";
import {
  EMPTY_WIZARD,
  OPENROUTER_OAUTH_ROUTE_EXISTS,
  buildAddProviderPayload,
  canAddProvider,
  canOpenStep,
  chooseProvider,
  endsAfterIdentity,
  identityKind,
  identityStatus,
  needsAccountId,
  nextStep,
  oauthSignInState,
  prevStep,
  providerTileView,
  testOutcome,
  validateAccountId,
  validateKey,
  validateModel,
} from "../apps/web/src/addProviderModel.ts";
import { formatHttpOrigin } from "../apps/daemon/src/server.ts";
import type { ProviderEntry } from "../apps/web/src/providerApi.ts";

function entry(id: string): ProviderEntry {
  const found = FREE_PROVIDERS.find((item) => item.id === id);
  if (!found) throw new Error(`fixture missing: ${id}`);
  return { ...found, added: false, hasSecret: false };
}

test("a key provider tile shows its card note and signup link as plain text", () => {
  const groq = entry("groq");
  const view = providerTileView(groq);
  assert.equal(view.note, groq.cardNote);
  assert.equal(view.signupUrl, groq.signup);
  assert.equal(view.action, "add");
  assert.ok(view.text.includes(groq.cardNote));
  assert.ok(view.text.includes(groq.signup));
});

test("a hand-use-only provider shows a note instead of Add", () => {
  const view = providerTileView(entry("freebuff"));
  assert.equal(view.action, "hand-only");
  assert.ok(view.text.includes("by hand"));
  assert.ok(!view.text.includes("Add"));
});

test("identity kind follows the provider's sign-in type", () => {
  assert.equal(identityKind(entry("openrouter")), "oauth");
  assert.equal(identityKind(entry("gemini")), "cli");
  assert.equal(identityKind(entry("groq")), "key");
  assert.equal(identityKind(entry("freebuff")), "hand-only");
});

test("an empty or blank key is refused with a plain message", () => {
  assert.equal(validateKey(""), "Paste your key first.");
  assert.equal(validateKey("   "), "Paste your key first.");
  assert.equal(validateKey("example-key-value"), null);
});

test("a key that was saved reads Key saved and never shows the value", () => {
  const value = "example-key-value";
  const status = identityStatus({ hasSecret: false, keySaved: true });
  assert.equal(status, "Key saved");
  assert.ok(!status.includes(value));
  assert.equal(identityStatus({ hasSecret: true, keySaved: false }), "Key saved");
  assert.equal(identityStatus({ hasSecret: false, keySaved: false }), "No key saved yet");
});

test("the wizard moves forward and back in order, and blocks steps with no provider", () => {
  assert.equal(canOpenStep(EMPTY_WIZARD, "identity"), false);
  assert.equal(canOpenStep(EMPTY_WIZARD, "config"), false);
  assert.equal(canOpenStep(EMPTY_WIZARD, "provider"), true);
  const chosen = chooseProvider(EMPTY_WIZARD, "groq");
  assert.equal(chosen.step, "identity");
  assert.equal(chosen.providerId, "groq");
  assert.equal(nextStep("identity"), "config");
  assert.equal(nextStep("config"), "config");
  assert.equal(prevStep("config"), "identity");
  assert.equal(prevStep("provider"), "provider");
});

test("choosing a different provider clears the saved and added flags", () => {
  const working = { ...chooseProvider(EMPTY_WIZARD, "groq"), keySaved: true, added: true };
  const switched = chooseProvider(working, "cohere");
  assert.equal(switched.keySaved, false);
  assert.equal(switched.added, false);
});

test("a key provider can be added only once its key is saved", () => {
  const groq = entry("groq");
  assert.equal(canAddProvider(groq, false), false);
  assert.equal(canAddProvider(groq, true), true);
  assert.equal(canAddProvider(entry("gemini"), false), true);
});

test("the model is required", () => {
  assert.equal(validateModel("  "), "Choose or type a model name.");
  assert.equal(validateModel(" llama-3.3-70b-versatile "), null);
});

test("test results are told in plain words", () => {
  assert.deepEqual(testOutcome({ ok: true, status: "ok" }), { tone: "ok", message: "Connected. The model answered." });
  assert.match(testOutcome({ ok: false, status: "needs sign-in" }).message, /refused/);
  assert.match(testOutcome({ ok: false, status: "rejected (HTTP 429)" }).message, /429/);
  assert.match(testOutcome({ ok: false, status: "not added" }).message, /Add this provider first/);
  assert.match(testOutcome({ ok: false, status: "no key saved" }).message, /No key is saved/);
  const unreachable = testOutcome({ ok: false, status: "unreachable: socket hang up" });
  assert.equal(unreachable.tone, "bad");
  assert.match(unreachable.message, /Could not reach/);
  assert.ok(!unreachable.message.includes("socket hang up"));
});

test("Sign in with OpenRouter is on now that the route exists, and shows a coming soon note if it is ever off", () => {
  assert.equal(OPENROUTER_OAUTH_ROUTE_EXISTS, true);
  const off = oauthSignInState(false);
  assert.equal(off.enabled, false);
  assert.match(off.note, /coming soon/);
  assert.equal(oauthSignInState(true).enabled, true);
});

test("accountId is required only for providers with a baseUrlTemplate and included in payload when provided", () => {
  const cloudflare = entry("cloudflare");
  const groq = entry("groq");
  assert.equal(needsAccountId(cloudflare), true);
  assert.equal(needsAccountId(groq), false);
  assert.equal(validateAccountId(cloudflare, "   "), "Enter your account ID first.");
  assert.equal(validateAccountId(cloudflare, "acct-123"), null);
  assert.equal(validateAccountId(groq, ""), null);
  assert.deepEqual(buildAddProviderPayload(" @cf/meta/llama-3.1-8b-instruct ", " acct-123 "), {
    model: "@cf/meta/llama-3.1-8b-instruct",
    accountId: "acct-123",
  });
  assert.deepEqual(buildAddProviderPayload(" llama-3.3-70b-versatile "), {
    model: "llama-3.3-70b-versatile",
  });
});

test("CLI-login providers end cleanly after Step 2 instead of advancing to Step 3", () => {
  for (const id of ["agy", "opencode", "hermes", "qwen", "gemini"]) {
    const found = FREE_PROVIDERS.find((item) => item.id === id);
    if (found) assert.equal(endsAfterIdentity({ ...found, added: false, hasSecret: false }), true);
  }
  assert.equal(endsAfterIdentity(entry("groq")), false);
  assert.equal(endsAfterIdentity(entry("openrouter")), false);
});

test("formatHttpOrigin brackets bare IPv6 hosts and leaves IPv4, hostnames, and bracketed IPv6 unchanged", () => {
  assert.equal(formatHttpOrigin("127.0.0.1", 4317), "http://127.0.0.1:4317");
  assert.equal(formatHttpOrigin("localhost", 4317), "http://localhost:4317");
  assert.equal(formatHttpOrigin("::1", 4317), "http://[::1]:4317");
  assert.equal(formatHttpOrigin("[::1]", 4317), "http://[::1]:4317");
});
