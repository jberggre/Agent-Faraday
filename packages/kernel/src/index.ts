export { FaradayService, parseSchedule } from "./service.ts";
export { runBenchmarkSuite, formatBenchmark, MONITOR_PROMPT } from "./benchmark.ts";
export type { BenchmarkOptions } from "./benchmark.ts";
export { defaultDataDir } from "./paths.ts";
export type { ServiceOptions, TurnHandle, TurnResult } from "./service.ts";
export { ConfigStore, defaultConfig, defaultHarness, defaultAgents, defaultPreferences, agentsForJob, routesList } from "./config.ts";
export { Store } from "./store.ts";
export { searchSessions } from "./sessionSearch.ts";
export type { SessionSearchHit, SessionSearchOptions } from "./sessionSearch.ts";
export { MemoryService } from "./memory.ts";
export type { LearningProposal } from "./memory.ts";
export { evaluateAction, isProtectedRead, isProtectedWrite, isReadOnlyMode, approvalExpiry } from "./policy.ts";
export type { PolicyContext } from "./policy.ts";
export { PERSONAL_MARK, assertMaySend, hiddenInside, hideSecrets, isLocalModel, readVerdict } from "./reach.ts";
export type { ReadRules, ReadVerdict } from "./reach.ts";
export { classifyForLeaving, fenceResult, isFencePrivatePath, FENCE_CANARIES } from "./fence.ts";
export { checkOutbound, fenceCanaryResults, isFloorSecretName, policyOf, redactSecretValues } from "./fenceFloor.ts";
export type { FencePolicy, OutboundCheck, CanaryResult } from "./fenceFloor.ts";
export { compileContext, estimateTokens, historyFromEvents, modelWindowFor } from "./context.ts";
export { createTools, safeResolve, defaultCheckCommand, describeToolsForModel, parseFetchUrl } from "./tools.ts";
export type { ToolContext, ToolDefinition, ToolResult, ToolCheckpoint } from "./tools.ts";
export {
  DemoAdapter,
  ModelGateway,
  ModelUnavailableError,
  NO_MODEL_MESSAGE,
  OllamaAdapter,
  mainLocalAdapter,
  OpenAiCompatibleAdapter,
  AnthropicAdapter,
  listOllamaModels,
  probeOllamaModel,
  clearNeedsSignIn,
  markNeedsSignIn,
} from "./models.ts";
export { FREE_PROVIDERS, addProvider } from "./secrets/providerCatalog.ts";
export { scrubSecrets, registerSecrets } from "./secretScrub.ts";
export { SecretStore } from "./secrets/secretStore.ts";
export { providerNeedsSignIn } from "./models.ts";
export { exchangeOpenRouterCode, finishOpenRouterAuth, isLocalCallback, startOpenRouterAuth } from "./secrets/openrouterOauth.ts";
export { openSecretKeys, saveProviderKey } from "./secrets/secretWiring.ts";
export type { FreeProvider } from "./secrets/providerCatalog.ts";
export type { ModelAdapter, ModelMessage, ModelRequest, ModelResponse, ModelToolCall, ModelToolSpec, OllamaAdapterOptions, ProviderCallInfo } from "./models.ts";
export {
  PassportStore,
  HELPER_CANDIDATES,
  detectHelpers,
  environmentLabel,
  evidenceHash,
  countPathHelpers,
} from "./passports.ts";
export { defaultPacks, defaultConnectors, defaultDevices } from "./catalog.ts";
export {
  HELPER_ADAPTERS,
  getHelperAdapter,
  wrapHelperPrompt,
  isHelperTaskMode,
  normalizeHelperTaskMode,
} from "./helperRegistry.ts";
export type { HelperAdapter, HelperTaskMode } from "./helperRegistry.ts";
export { runHelperTask, proveHelper } from "./orchestrator.ts";
export { includeVendorFolder } from "./connect/linkHost.ts";
export type { HelperRunResult, HelperProofResult, HelperChange } from "./orchestrator.ts";
export { RunnerManager } from "./runners.ts";
export { SetupController, RequestError } from "./setup/controller.ts";
export { sweepBenchTempDirs } from "./setup/runner.ts";
export type { RunnerCreateInput, RunnerDeps } from "./runners.ts";
export { LaneManager } from "./lanes.ts";
export { handoffOffer, startHandoff } from "./handoff.ts";
export type { HandoffHelper, HandoffOffer } from "./handoff.ts";
export type { LaneStartInput, LaneDeps } from "./lanes.ts";
export { WrappedAppManager, defaultWrappedApps } from "./wrappedApps.ts";
export { defaultWorkDir, prepareWorkFolder } from "./firstDay.ts";
export type { HandoffInput, HandoffProof, WrappedAppDeps } from "./wrappedApps.ts";
export type { McpManager, McpServerStatus, McpSpawn, McpSpawnRequest, McpToolEntry } from "./mcpManager.ts";
export { createMcpManager, commandLine, approvalText } from "./mcpManager.ts";
export { approvalFacts } from "./mcpPolicy.ts";
export { MAX_MCP_SERVERS } from "./mcpPolicy.ts";
export type { McpServerRecord, McpServerInput } from "./mcpStore.ts";
export { DesktopControl } from "./desktop/desktopControl.ts";
export type { DesktopState, WatchdogLauncher, WatchdogOptions } from "./desktop/desktopControl.ts";
export { EXPERIMENTAL_WARNING, readDesktopSettings, writeDesktopSettings } from "./desktop/desktopSettings.ts";
export type { SpawnedProcess, Spawner } from "./desktop/session.ts";
export type { WindowInfo } from "./desktop/blockCheck.ts";
export { alive, groupAlive } from "./desktop/watchdog.ts";
export { canonicalIso, readPool } from "./ledger/ledgerWindows.ts";
export { openLedger } from "./ledger/openLedger.ts";
export { closeShadowLedger } from "./ledger/shadow.ts";
export { remainingFraction, nextReset } from "./ledger/windowMath.ts";
export type { PoolKind } from "./ledger/routingConfigTypes.ts";
export { LedgerStore } from "./ledger/ledgerStore.ts";
export { handleProviderCall } from "./ledger/usageLearning.ts";
export { probeOpenRouterKey } from "./ledger/usageProbes.ts";
export { LOCAL_BACKEND_PRESETS, findLocalPreset } from "./localPresets.ts";
export type { LocalBackendPreset, LocalBackendPresetId } from "./localPresets.ts";
export { createMcpServer, MCP_TOOL_SPECS } from "./mcpServe.ts";
export type { McpServeHandlers, McpServeOptions, McpServer, McpToolSpec } from "./mcpServe.ts";
export { DEFAULT_THERMAL_THRESHOLDS, INITIAL_THERMAL_STATE, createThermalGuard, evaluateThermal } from "./thermalGuard.ts";
export type { ThermalGuard, ThermalReader, ThermalReading, ThermalState, ThermalThresholds } from "./thermalGuard.ts";
