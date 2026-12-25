import assert from "node:assert/strict";
import { describe, it, afterEach } from "node:test";
import type { RoutedPlan, RoutedStep, Workspace } from "@faraday/protocol";
import { makeRunStep, type StepRunners } from "../packages/kernel/src/planner/planRunStep.ts";
import { realReadyProviders, realRunners } from "../apps/daemon/src/planWiring.ts";

const origFetch = globalThis.fetch;

function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return {
    id: "ws-1",
    name: "Test",
    path: "/tmp/test-ws",
    private: false,
    isGit: false,
    createdAt: 0,
    ...overrides,
  };
}

function makeStep(overrides: Partial<RoutedStep> = {}): RoutedStep {
  return {
    id: "s1",
    title: "Summarize notes",
    kind: "research",
    provider: "openrouter",
    model: "meta-llama/llama-3.3-70b-instruct",
    reason: "configured hosted provider",
    estimate: "1 req",
    reservedUnits: { requests: 1, tokensIn: 100, tokensOut: 100, usd: 0.001 },
    dependsOn: [],
    ...overrides,
  };
}

function makePlan(steps: RoutedStep[], overrides: Partial<RoutedPlan> = {}): RoutedPlan {
  return {
    id: "plan-1",
    task: "Summarize project status",
    private: false,
    origin: "owner",
    state: "approved",
    steps,
    ...overrides,
  };
}

function makeMockService(options: {
  privateWorkspace?: boolean;
  apiKey?: string;
} = {}) {
  const workspace = makeWorkspace({ private: options.privateWorkspace ?? false });
  const provider = {
    id: "openrouter",
    kind: "openai-compatible" as const,
    baseUrl: "https://openrouter.ai/api/v1",
    model: "meta-llama/llama-3.3-70b-instruct",
    apiKeyEnv: "OPENROUTER_API_KEY",
  };
  return {
    config: {
      config: {
        models: { providers: [provider] },
        privacy: {
          checks: true,
          keywords: ["CONFIDENTIAL"],
        },
      },
    },
    connections: { listHelpers: () => [] },
    gateway: {
      deps: {
        keyFor: (_secretId: string | undefined, envName: string) =>
          envName === "OPENROUTER_API_KEY" ? (options.apiKey ?? "sk-test-key") : "",
      },
    },
    store: {
      listEvents: () => [],
      listSessionRuns: () => [],
      getSession: () => ({ id: "sess-1", workspaceId: workspace.id }),
      getWorkspace: () => workspace,
      createRun: () => undefined,
      updateRun: () => undefined,
    },
    subagents: {
      delegateToHelper: async () => "helper-out",
      runSubagent: async () => "local-out",
    },
    audit: () => undefined,
    autonomyState: () => ({ stopped: false }),
    dataDir: "/tmp/faraday-data",
  } as unknown as Parameters<typeof realRunners>[0];
}

afterEach(() => {
  globalThis.fetch = origFetch;
});

describe("hosted-plan-runner", () => {
  it("realReadyProviders includes configured hosted providers with a key", () => {
    const withKey = makeMockService({ apiKey: "sk-live" });
    assert.equal(realReadyProviders(withKey).has("openrouter"), true);

    const withoutKey = makeMockService({ apiKey: "" });
    assert.equal(realReadyProviders(withoutKey).has("openrouter"), false);
  });

  it("executes chat and research steps on a hosted provider", async () => {
    let calls = 0;
    globalThis.fetch = async () => {
      calls += 1;
      return new Response(
        JSON.stringify({
          choices: [{ message: { content: "Hosted research result" } }],
          usage: { prompt_tokens: 12, completion_tokens: 8 },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    };
    const service = makeMockService();
    const runners = realRunners(service);
    const chatStep = makeStep({ id: "s1", kind: "chat", title: "Draft intro" });
    const researchStep = makeStep({ id: "s2", kind: "research", title: "Verify facts", dependsOn: ["s1"] });
    const plan = makePlan([chatStep, researchStep]);

    const runStep = makeRunStep({
      plan,
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });

    const out1 = await runStep(chatStep);
    assert.equal(out1.ok, true);
    assert.equal(out1.kind, "done");
    assert.equal(out1.artifact, "Hosted research result");

    const out2 = await runStep(researchStep);
    assert.equal(out2.ok, true);
    assert.equal(out2.kind, "done");
    assert.equal(calls, 2);
  });

  it("refuses private plans and private workspaces", async () => {
    const service = makeMockService({ privateWorkspace: true });
    const runners = realRunners(service);
    const step = makeStep({ kind: "research" });

    const runPrivatePlan = makeRunStep({
      plan: makePlan([step], { private: true }),
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });
    const res1 = await runPrivatePlan(step);
    assert.equal(res1.ok, false);
    assert.match(res1.detail ?? "", /private/i);

    const runPrivateWs = makeRunStep({
      plan: makePlan([step], { private: false }),
      sessionId: "sess-1",
      runId: "run-2",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });
    const res2 = await runPrivateWs(step);
    assert.equal(res2.ok, false);
    assert.match(res2.detail ?? "", /private/i);
  });

  it("refuses build steps on hosted providers", async () => {
    let calls = 0;
    globalThis.fetch = async () => {
      calls += 1;
      throw new Error("should not call fetch");
    };
    const service = makeMockService();
    const runners = realRunners(service);
    const step = makeStep({ kind: "build", title: "Edit files" });

    const runStep = makeRunStep({
      plan: makePlan([step]),
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });
    const res = await runStep(step);
    assert.equal(res.ok, false);
    assert.match(res.detail ?? "", /cannot run build/i);
    assert.equal(calls, 0);
  });

  it("blocks Cloud Fence-flagged prompts before calling provider", async () => {
    let calls = 0;
    globalThis.fetch = async () => {
      calls += 1;
      throw new Error("should not call fetch");
    };
    const service = makeMockService();
    const runners = realRunners(service);
    const step = makeStep({ kind: "research", title: "Analyze leaked token" });
    const plan = makePlan([step], { task: "Use key sk-proj-1234567890abcdefghijklmnopqrstuvwxyz1234 to query" });

    const runStep = makeRunStep({
      plan,
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });
    const res = await runStep(step);
    assert.equal(res.ok, false);
    assert.match(res.detail ?? "", /Cloud Fence/i);
    assert.equal(calls, 0);
  });

  it("falls through to helper runner when hosted returns null", async () => {
    let helperCalls = 0;
    const runners: StepRunners = {
      helper: async () => {
        helperCalls += 1;
        return "helper-result";
      },
      hosted: async () => null,
      local: async () => "local-result",
      beginRun: () => "run-1",
      endRun: () => undefined,
      autonomyStopped: () => false,
    };
    const step = makeStep({ provider: "claude", kind: "review" });
    const runStep = makeRunStep({
      plan: makePlan([step]),
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: new Set(["claude"]),
      now: "2026-12-21T00:00:00.000Z",
    });
    const res = await runStep(step);
    assert.equal(res.ok, true);
    assert.equal(res.artifact, "helper-result");
    assert.equal(helperCalls, 1);
  });

  it("does not pass onProviderCall so hosted steps are not double-counted", async () => {
    let observerCalls = 0;
    globalThis.fetch = async () =>
      new Response(
        JSON.stringify({
          choices: [{ message: { content: "ok" } }],
          usage: { prompt_tokens: 5, completion_tokens: 5 },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    const service = makeMockService();
    (service.gateway.deps as { onProviderCall?: () => void }).onProviderCall = () => {
      observerCalls += 1;
    };
    const runners = realRunners(service);
    const step = makeStep({ id: "s1", kind: "research" });
    const runStep = makeRunStep({
      plan: makePlan([step]),
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });
    const out = await runStep(step);
    assert.equal(out.ok, true);
    assert.equal(observerCalls, 0);
  });

  it("honors ctx.step.model when set and not wildcard, falling back to provider.model", async () => {
    const requestedModels: string[] = [];
    globalThis.fetch = async (_url, init) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as { model?: string };
      requestedModels.push(body.model ?? "");
      return new Response(
        JSON.stringify({
          choices: [{ message: { content: "ok" } }],
          usage: { prompt_tokens: 5, completion_tokens: 5 },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    };
    const service = makeMockService();
    const runners = realRunners(service);
    const customStep = makeStep({ id: "s1", kind: "research", model: "openai/gpt-4o-mini" });
    const wildcardStep = makeStep({ id: "s2", kind: "research", model: "*" });
    const runStep = makeRunStep({
      plan: makePlan([customStep, wildcardStep]),
      sessionId: "sess-1",
      runId: "run-1",
      runners,
      ready: realReadyProviders(service),
      now: "2026-12-21T00:00:00.000Z",
    });

    assert.equal((await runStep(customStep)).ok, true);
    assert.equal((await runStep(wildcardStep)).ok, true);
    assert.deepEqual(requestedModels, ["openai/gpt-4o-mini", "meta-llama/llama-3.3-70b-instruct"]);
  });
});
