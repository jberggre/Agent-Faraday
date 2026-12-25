import { isLocalModel } from "./reach.ts";
import { ollamaTurn, waitForGpuTurn } from "./gpuTurns.ts";
import { fastEngineFor, listFastModels, mergeFastEngine, withOllama } from "./fastEngine.ts";
import { nowUnix } from "@faraday/protocol";
import type { ConnectionCheckResult, ConnectionInstallPlan, ConnectionView, FarConfig, HelperInfo, LocalModelTestResult, OllamaModelInfo, PackRecord, Passport } from "@faraday/protocol";
import { probeSandbox } from "@faraday/sys";
import { ConfigStore } from "./config.ts";
import { SecretStore } from "./secrets/secretStore.ts";
import { fenceCanaryResults, policyOf } from "./fenceFloor.ts";
import { ModelGateway, OllamaAdapter, listOllamaModels, probeOllamaModel, providerNeedsSignIn } from "./models.ts";
import { thinkingFor } from "./thinking.ts";
import { PassportStore, detectHelpers, environmentLabel, evidenceHash } from "./passports.ts";
import { defaultPacks } from "./catalog.ts";
import { getHelperAdapter } from "./helperRegistry.ts";
import { proveHelper } from "./orchestrator.ts";
import { HelperLinker, type LinkCheck } from "./connect/link.ts";
import { computerLinkHost } from "./connect/linkHost.ts";
import { RequestError } from "./setup/controller.ts";
import { connectorCatalog, getConnector } from "./connect/catalog.ts";
import { checkRefusal, connectionsFor, planInstall, proofFromPassport, realDetectDeps, runConnectionCheck } from "./connect/view.ts";
import { readJson } from "./registry.ts";
import type { RegistryContext } from "./registry.ts";
import { bindCtx } from "./serviceTypes.ts";

export interface ConnectionsContext extends RegistryContext {
  readonly config: ConfigStore;
  readonly passports: PassportStore;
  readonly gateway: ModelGateway;
  readonly dataDir: string;
  /** Helper list cache, reassigned by proveHelperReview, so it is read and written through getter and setter. */
  helperCache: { at: number; helpers: HelperInfo[] } | null;
}

export async function refreshPassports(ctx: ConnectionsContext, fresh = false): Promise<Passport[]> {
  const now = nowUnix();
  const env = environmentLabel();
  const sandbox = await probeSandbox(fresh);
  ctx.passports.upsert({
    subjectType: "sandbox",
    subjectId: sandbox.backend,
    version: sandbox.version ?? "1",
    environment: env,
    proofCommand: "faraday control sandbox prove",
    evidenceHash: evidenceHash(JSON.stringify(sandbox)),
    provedAt: sandbox.proven ? now : undefined,
    status: sandbox.proven ? "proven" : "unavailable",
    reason: sandbox.detail,
  });
  ctx.passports.upsert({
    subjectType: "model",
    subjectId: "faraday-demo",
    version: "1",
    environment: env,
    proofCommand: "npm test -- tests/m1.test.ts",
    evidenceHash: evidenceHash("demo-provider-tool-loop-v1"),
    provedAt: now,
    status: "proven",
    reason: "Covered by the deterministic M1 fixture test.",
  });
  const fenceFindings = fenceCanaryResults(policyOf(ctx.config.config.privacy));
  const fenceOk = fenceFindings.every((result) => result.ok);
  ctx.passports.upsert({
    subjectType: "fence",
    subjectId: "cloud-fence",
    version: "1",
    environment: env,
    proofCommand: "faraday control fence prove",
    evidenceHash: evidenceHash(JSON.stringify(fenceFindings)),
    provedAt: fenceOk ? now : undefined,
    status: fenceOk ? "proven" : "unavailable",
    reason: fenceOk ? "All deterministic canaries were blocked or redacted." : "One or more canaries were not blocked or redacted.",
  });

  const localModel = ctx.config.config.models.localModel;
  const models = ctx.config.config.models;
  const ollama = new OllamaAdapter(models.ollamaUrl, localModel, {
    contextWindow: models.localContextWindow,
    timeoutMs: models.localTimeoutMs,
  });
  const localOk = await ollama.available();
  const existingLocal = ctx.passports.get("model", `ollama:${localModel}`);
  const preserved = existingLocal?.status === "proven" ? existingLocal : undefined;
  ctx.passports.upsert({
    subjectType: "model",
    subjectId: `ollama:${localModel}`,
    version: preserved?.version ?? "endpoint",
    environment: env,
    proofCommand: preserved?.proofCommand ?? "faraday fleet test-local",
    evidenceHash: preserved?.evidenceHash ?? evidenceHash(String(localOk)),
    provedAt: preserved?.provedAt,
    status: localOk ? (preserved ? "proven" : "experimental") : "unavailable",
    reason: !localOk
      ? "No Ollama endpoint answered, or the configured model is not installed."
      : preserved
        ? preserved.reason
        : "Ollama answered and the model is installed, but tool calling has not been proved for it yet. Run fleet test-local.",
  });

  const secretStore = new SecretStore(ctx.dataDir);
  for (const provider of ctx.config.config.models.providers) {
    // Only presence is read here; the key value is never copied into the passport.
    const saved = provider.secretId !== undefined && secretStore.has(provider.secretId);
    const hasKey = saved || Boolean(process.env[provider.apiKeyEnv]);
    // A 401 from the provider marks it "needs sign-in" until the owner saves a new key.
    const needsSignIn = providerNeedsSignIn(provider.id);
    ctx.passports.upsert({
      subjectType: "provider",
      subjectId: provider.id,
      version: provider.model,
      environment: env,
      proofCommand: "faraday fleet probe-hosted",
      status: hasKey && !needsSignIn ? "experimental" : "unavailable",
      reason: needsSignIn
        ? "Needs sign-in: the provider rejected the saved key. Save a new key to continue."
        : hasKey
        ? `${saved ? "A key is saved" : `${provider.apiKeyEnv} is set`}, but this provider has not been proved live here.`
        : `${provider.apiKeyEnv} is not set.`,
    });
  }

  const helpers = detectHelpers(ctx.passports, fresh);
  for (const helper of helpers) {
    ctx.passports.upsert(helper.reviewProof);
  }
  ctx.helperCache = { at: Date.now(), helpers };
  return ctx.passports.list();
}

export function listHelpers(ctx: ConnectionsContext): HelperInfo[] {
  if (ctx.helperCache && Date.now() - ctx.helperCache.at < 30_000) return ctx.helperCache.helpers;
  const helpers = detectHelpers(ctx.passports);
  for (const helper of helpers) ctx.passports.upsert(helper.reviewProof);
  ctx.helperCache = { at: Date.now(), helpers };
  return helpers;
}

/** Marketplace view: catalog + file scan + version-aware helper proof. Runs nothing. */
export function connections(ctx: ConnectionsContext): ConnectionView[] {
  const helpers = listHelpers(ctx);
  const checks = ctx.store.loadConnectionChecks();
  return connectionsFor(connectorCatalog(), realDetectDeps(), (id) =>
    proofFromPassport(helpers.find((h) => h.id === id)?.reviewProof),
  ).map((view) => (checks[view.id] ? { ...view, lastCheck: checks[view.id] } : view));
}

/** Runs the existing proof for one connection. User-operated entries are refused before any proof runs. */
export async function checkConnection(ctx: ConnectionsContext, id: string): Promise<ConnectionCheckResult> {
  const refusal = checkRefusal(getConnector(id));
  if (refusal) throw new RequestError(400, refusal);
  const result = await runConnectionCheck(getConnector(id), (helperId) => proveHelperReview(ctx, helperId));
  ctx.store.saveConnectionCheck(id, { ok: result.ok, at: nowUnix(), note: result.message });
  const connection = connections(ctx).find((c) => c.id === id);
  if (!connection) throw new RequestError(404, "Unknown connection.");
  return { ok: result.ok, message: result.message, connection };
}

/** The command to show the owner. Nothing is executed here. */
export function connectionInstallPlan(ctx: ConnectionsContext, id: string, platform: string): ConnectionInstallPlan {
  const result = planInstall(getConnector(id), platform);
  if (!result.ok) throw new RequestError(result.status, result.message);
  ctx.audit("connection.install", `Showed the install step for ${result.plan.id}; nothing was run`, { data: { id, platform } });
  return result.plan;
}

export async function listLocalModels(ctx: ConnectionsContext): Promise<{
  ollamaUrl: string;
  configured: string;
  options: { thinking: FarConfig["models"]["localThinking"]; contextWindow: number; timeoutMs: number };
  models: OllamaModelInfo[];
  /** The models the faster engine offers, or null when it does not answer. */
  fastModels: string[] | null;
  error?: string;
}> {
  const models = ctx.config.config.models;
  const options = { thinking: models.localThinking, contextWindow: models.localContextWindow, timeoutMs: models.localTimeoutMs };
  const fastModels = await listFastModels(models.fastEngine.url);
  try {
    const listed = await listOllamaModels(models.ollamaUrl);
    return { ollamaUrl: models.ollamaUrl, configured: models.localModel, options, models: listed, fastModels };
  } catch (error) {
    return {
      ollamaUrl: models.ollamaUrl,
      configured: models.localModel,
      options,
      models: [],
      fastModels,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}

export async function setLocalModel(ctx: ConnectionsContext, patch: {
  localModel?: string;
  ollamaUrl?: string;
  /** Merged model by model; an empty list turns thinking off for that model. */
  localThinking?: FarConfig["models"]["localThinking"];
  /** The faster engine. Fields that are left out stay as they are. */
  fastEngine?: Partial<FarConfig["models"]["fastEngine"]>;
  localContextWindow?: number;
  localTimeoutMs?: number;
}): Promise<FarConfig["models"]> {
  const fast = mergeFastEngine(ctx.config.config.models.fastEngine, patch.fastEngine);
  if (patch.fastEngine && fast.enabled) {
    if (!fast.model || !fast.replaces) throw new RequestError(400, "Choose the model's name in llama-swap and the Ollama model it stands in for.");
    if (!isLocalModel({ kind: "local", model: fast.model, baseUrl: fast.url })) throw new RequestError(400, "The faster engine must run on this computer, such as http://127.0.0.1:8080/v1.");
  }
  const next = ctx.config.updateModels({ ...patch, fastEngine: fast });
  ctx.gateway.invalidateLocalProbe();
  await refreshPassports(ctx);
  ctx.audit(
    "model.local.set",
    `Local model set to ${next.localModel} (thinks first for: ${thinkingFor(next, next.localModel).join(", ") || "nothing"}, context=${next.localContextWindow}, timeout=${next.localTimeoutMs} ms, faster engine: ${fastEngineFor(next, next.localModel)?.model ?? "off"})`,
    { data: { ollamaUrl: next.ollamaUrl, localModel: next.localModel } },
  );
  return next;
}

export async function testLocalModel(ctx: ConnectionsContext, model?: string): Promise<LocalModelTestResult> {
  const models = ctx.config.config.models;
  const target = model?.trim() || models.localModel;
  await waitForGpuTurn({ configDir: ctx.config.configDir, adapter: ollamaTurn(target, models.ollamaUrl) });
  const result = await withOllama(undefined, () => probeOllamaModel(models.ollamaUrl, target, {
    contextWindow: models.localContextWindow,
    timeoutMs: models.localTimeoutMs,
  }), target);
  if (result.ok) {
    ctx.passports.upsert({
      subjectType: "model",
      subjectId: `ollama:${target}`,
      version: "tool-call-proof",
      environment: environmentLabel(),
      proofCommand: `faraday fleet test-local ${target}`,
      evidenceHash: evidenceHash(JSON.stringify(result.toolCall ?? result.detail)),
      provedAt: nowUnix(),
      status: "proven",
      reason: result.detail,
    });
  }
  ctx.audit(
    "model.local.test",
    `Local model test ${result.ok ? "passed" : "failed"} for ${target}: ${result.detail}`,
    { data: { model: target, ok: result.ok, latencyMs: result.latencyMs } },
  );
  return result;
}

export async function proveHelperReview(ctx: ConnectionsContext, helperId: string, signal?: AbortSignal): Promise<{ ok: boolean; message: string; passport: Passport | undefined; problem?: LinkCheck["problem"] }> {
  const helpers = detectHelpers(ctx.passports, true);
  const helper = helpers.find((h) => h.id === helperId);
  if (!helper) return { ok: false, message: "Unknown helper.", passport: undefined };
  const adapter = getHelperAdapter(helperId);
  if (!adapter) return { ok: false, message: "Unknown helper adapter.", passport: helper.reviewProof };
  if (!helper.installed) {
    ctx.audit("helper.prove", `Review proof unavailable for ${helper.name}: not installed`, { data: { helperId } });
    return { ok: false, message: `${helper.name} is not installed, so it cannot be proved.`, passport: helper.reviewProof };
  }
  if (adapter.blockedReason) {
    const passport: Passport = {
      subjectType: "helper",
      subjectId: helper.id,
      version: helper.version ?? "not-installed",
      environment: environmentLabel(),
      proofCommand: `faraday fleet prove ${helper.id}`,
      status: "unavailable",
      reason: adapter.blockedReason,
    };
    ctx.passports.upsert(passport);
    ctx.helperCache = null;
    ctx.audit("helper.prove", `Review proof refused for ${helper.name}: ${adapter.blockedReason}`, { data: { helperId, blocked: true } });
    return { ok: false, message: adapter.blockedReason, passport };
  }
  const proof = await proveHelper(adapter, { sentinelRoot: ctx.dataDir, dataDir: ctx.dataDir, signal });
  if (proof.problem === "cancelled") return { ok: false, message: proof.detail, passport: helper.reviewProof, problem: proof.problem };
  const now = nowUnix();
  const passport: Passport = {
    subjectType: "helper",
    subjectId: helper.id,
    version: helper.version ?? "not-installed",
    environment: environmentLabel(),
    proofCommand: proof.proofCommand,
    evidenceHash: evidenceHash(proof.evidence),
    provedAt: proof.ok ? now : undefined,
    status: proof.ok ? "proven" : "experimental",
    reason: proof.detail,
  };
  // Waiting for a sign-in looks again every few seconds. The same answer is logged once.
  const again = proof.problem === "needs_sign_in" && ctx.passports.get("helper", helper.id)?.reason === passport.reason;
  ctx.passports.upsert(passport);
  ctx.helperCache = null;
  if (!again) ctx.audit(
    "helper.prove",
    proof.ok ? `Review-state proof passed for ${helper.name}` : `Review-state proof failed for ${helper.name}: ${proof.detail}`,
    { data: { helperId, ok: proof.ok } },
  );
  return { ok: proof.ok, message: proof.detail, passport, problem: proof.problem };
}

function createLinker(ctx: ConnectionsContext): HelperLinker {
  return new HelperLinker(computerLinkHost({
    dataDir: ctx.dataDir,
    proven: (id) => listHelpers(ctx).find((h) => h.id === id)?.canDelegate === true,
    lastNote: (id) => {
      const last = ctx.store.loadConnectionChecks()[id];
      return last && !last.ok ? last.note : undefined;
    },
    check: async (id, signal) => {
      const result = await proveHelperReview(ctx, id, signal);
      if (!signal.aborted) ctx.store.saveConnectionCheck(id, { ok: result.ok, at: nowUnix(), note: result.message });
      return { ok: result.ok, detail: result.message, problem: result.problem };
    },
  }));
}

export function listPacks(ctx: ConnectionsContext): PackRecord[] {
  const toggles = readJson<Record<string, boolean>>(ctx, "pack_toggles", {});
  const proven = new Map(
    ctx.passports
      .list()
      .filter((p) => p.subjectType === "pack")
      .map((p) => [p.subjectId, p.status]),
  );
  return defaultPacks().map((pack) => {
    const proof = proven.get(pack.id);
    const status = proof === "proven" ? "proven" : proof === "unavailable" ? "unavailable" : pack.status;
    return { ...pack, status, enabled: toggles[pack.id] ?? pack.enabled };
  });
}

export function togglePack(ctx: ConnectionsContext, id: string, enabled: boolean): PackRecord[] {
  const packs = listPacks(ctx);
  const pack = packs.find((p) => p.id === id);
  if (!pack) throw new Error("Unknown pack.");
  if (enabled && pack.status === "unavailable") {
    throw new Error(`${pack.name} is not available in this version, so it cannot be switched on.`);
  }
  const toggles = readJson<Record<string, boolean>>(ctx, "pack_toggles", {});
  toggles[id] = enabled;
  ctx.store.setMeta("pack_toggles", JSON.stringify(toggles));
  ctx.audit("pack.toggle", `${enabled ? "Enabled" : "Disabled"} pack ${id}`, {});
  return listPacks(ctx);
}

/** The service.connections namespace: bound to the service context, so callers pass no ctx. */
export function createConnectionsApi(ctx: ConnectionsContext) {
  return {
    linker: createLinker(ctx),
    refreshPassports: bindCtx(ctx, refreshPassports),
    listHelpers: bindCtx(ctx, listHelpers),
    connections: bindCtx(ctx, connections),
    checkConnection: bindCtx(ctx, checkConnection),
    connectionInstallPlan: bindCtx(ctx, connectionInstallPlan),
    listLocalModels: bindCtx(ctx, listLocalModels),
    setLocalModel: bindCtx(ctx, setLocalModel),
    testLocalModel: bindCtx(ctx, testLocalModel),
    proveHelperReview: bindCtx(ctx, proveHelperReview),
    listPacks: bindCtx(ctx, listPacks),
    togglePack: bindCtx(ctx, togglePack),
  };
}
