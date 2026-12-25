import { useEffect, useState } from "react";
import type { BenchmarkReport, BootstrapState, LocalModelTestResult, OllamaModelInfo, RunMode } from "@faraday/protocol";
import { RUN_MODES } from "@faraday/protocol";
import { apiGet, apiPost, apiPut } from "../api.ts";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, Card, EmptyState, Icon, fmtDateTime, statusLabel, statusTone } from "../ui.tsx";
import { AccordionList, AccordionRow } from "../Accordion.tsx";
import { LanesPanel } from "../HarnessPanels.tsx";
import { isConnectedHelper, helperDisplayState } from "../helperState.ts";

const THINKING_LABELS: Record<RunMode, string> = {
  build: "Building",
  plan: "Plans",
  review: "Reviews",
  ask: "Quick answers",
  research: "Research",
};

export function ConnectToolsPanel({
  state,
  refresh,
  notify,
  onAddMore,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  onAddMore?: () => void;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [delegateHelperId, setDelegateHelperId] = useState("");
  const [delegateWorkspaceId, setDelegateWorkspaceId] = useState(state.workspaces[0]?.id ?? "");
  const [delegateMode, setDelegateMode] = useState<"review" | "build" | "plan" | "research">("review");
  const [delegatePrompt, setDelegatePrompt] = useState("");
  const [delegateBusy, setDelegateBusy] = useState(false);
  const [delegateResult, setDelegateResult] = useState("");
  const usableHelpers = state.helpers.filter(isConnectedHelper);
  const installedHelpers = state.helpers.filter((helper) => helperDisplayState(helper) !== "hidden");
  const chosenHelperId = delegateHelperId || usableHelpers[0]?.id || "";
  const chosenWorkspaceId = delegateWorkspaceId || state.workspaces[0]?.id || "";
  const todayStart = Math.floor(new Date(new Date().getFullYear(), new Date().getMonth(), new Date().getDate()).getTime() / 1000);
  const todayMetrics = state.metrics.filter((m) => m.at >= todayStart);
  const monthMetrics = state.metrics.filter((m) => {
    const now = new Date();
    return m.at >= Math.floor(new Date(now.getFullYear(), now.getMonth(), 1).getTime() / 1000);
  });
  const todaySpend = todayMetrics.filter((m) => m.kind === "model_call").reduce((s, m) => s + m.costUsd, 0);
  const monthSpend = monthMetrics.filter((m) => m.kind === "model_call").reduce((s, m) => s + m.costUsd, 0);
  const tokensIn = monthMetrics.reduce((s, m) => s + m.tokensIn, 0);
  const tokensOut = monthMetrics.reduce((s, m) => s + m.tokensOut, 0);
  const sandboxProven = state.server.sandbox.proven;
  const [localModels, setLocalModels] = useState<{ ollamaUrl: string; configured: string; options: { thinking: Record<string, RunMode[]>; contextWindow: number; timeoutMs: number }; models: OllamaModelInfo[]; fastModels: string[] | null; error?: string } | null>(null);
  const [modelChoice, setModelChoice] = useState(state.config.models.localModel);
  const [thinking, setThinking] = useState(state.config.models.localThinking);
  const [fastEngine, setFastEngine] = useState(state.config.models.fastEngine);
  const [contextWindow, setContextWindow] = useState(String(state.config.models.localContextWindow));
  const [localTimeout, setLocalTimeout] = useState(String(state.config.models.localTimeoutMs));
  const [ollamaUrl, setOllamaUrl] = useState(state.config.models.ollamaUrl);
  const [modelBusy, setModelBusy] = useState(false);
  const [testResult, setTestResult] = useState<LocalModelTestResult | null>(null);
  const [benchBusy, setBenchBusy] = useState(false);
  const [benchUi, setBenchUi] = useState(false);
  const [benchAnalyze, setBenchAnalyze] = useState(false);
  const [benchReport, setBenchReport] = useState<BenchmarkReport | null>(null);
  const [searchProvider, setSearchProvider] = useState(state.config.search.provider);
  const [searchEndpoint, setSearchEndpoint] = useState(state.config.search.endpoint);

  const thinkingModel = modelChoice.replace(/:latest$/, "");
  const thinksFor = thinking[thinkingModel] ?? [];
  const fastOn = fastEngine.enabled && fastEngine.replaces === thinkingModel;
  const fastNames = localModels?.fastModels ?? [];
  const chosenModel = localModels?.models.find((model) => model.name.replace(/:latest$/, "") === thinkingModel);
  // Ollama lists what a model can do. Say so when thinking is not among it.
  const cannotThink = chosenModel !== undefined && chosenModel.capabilities.length > 0 && !chosenModel.capabilities.includes("thinking");
  const toggleThinking = (kind: RunMode) =>
    setThinking((now) => ({ ...now, [thinkingModel]: thinksFor.includes(kind) ? thinksFor.filter((one) => one !== kind) : [...thinksFor, kind] }));

  const loadLocalModels = async () => {
    try {
      setLocalModels(await apiGet("/models/local"));
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  useEffect(() => {
    void loadLocalModels();
    // Load the installed model list once when Fleet opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    setModelChoice(state.config.models.localModel);
    setThinking(state.config.models.localThinking);
    setFastEngine(state.config.models.fastEngine);
    setContextWindow(String(state.config.models.localContextWindow));
    setLocalTimeout(String(state.config.models.localTimeoutMs));
    setOllamaUrl(state.config.models.ollamaUrl);
    setSearchProvider(state.config.search.provider);
    setSearchEndpoint(state.config.search.endpoint);
  }, [state.config.models, state.config.search]);

  const saveLocalModel = async () => {
    setModelBusy(true);
    try {
      await apiPut("/models/local", {
        localModel: modelChoice,
        localThinking: { [thinkingModel]: thinksFor },
        // Only sent for the model it is about, so saving another model leaves it alone.
        ...(fastOn || fastEngine.replaces === thinkingModel ? { fastEngine: { ...fastEngine, enabled: fastOn } } : {}),
        localContextWindow: Number(contextWindow),
        localTimeoutMs: Number(localTimeout),
        ollamaUrl,
      });
      notify(`Local model set to ${modelChoice}.`, "ok");
      await refresh();
      await loadLocalModels();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setModelBusy(false);
    }
  };

  const testLocalModel = async () => {
    setModelBusy(true);
    setTestResult(null);
    try {
      const result = await apiPost<LocalModelTestResult>("/models/test-local", { model: modelChoice });
      setTestResult(result);
      notify(`${result.model}: ${result.ok ? "tool call passed" : "tool call failed"} (${result.latencyMs} ms)`, result.ok ? "ok" : "error");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setModelBusy(false);
    }
  };

  const runBenchmark = async () => {
    setBenchBusy(true);
    try {
      const report = await apiPost<BenchmarkReport>("/benchmarks/run", { model: modelChoice, includeUi: benchUi, analyze: benchAnalyze });
      setBenchReport(report);
      notify(`Benchmark: ${report.passed}/${report.total} scenarios passed with ${report.model}.`, report.passed === report.total ? "ok" : "info");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBenchBusy(false);
    }
  };

  const runMonitorNow = async () => {
    setBenchBusy(true);
    try {
      const result = await apiPost<{ summary: string; benchmark: BenchmarkReport }>("/monitor/run", { includeUi: benchUi, analyze: benchAnalyze });
      setBenchReport(result.benchmark);
      notify(result.summary, result.benchmark.passed === result.benchmark.total ? "ok" : "info");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBenchBusy(false);
    }
  };

  const installMonitor = async () => {
    try {
      const job = await apiPost<{ id: string; nextRunAt?: number }>("/monitor/install", { schedule: { kind: "every", minutes: 240 } });
      notify(`Monitor job ${job.id} installed (every 240 min).`, "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const saveSearch = async () => {
    try {
      await apiPut("/search", { provider: searchProvider, endpoint: searchEndpoint });
      notify(`Web search provider set to ${searchProvider}.`, "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const proveHelper = async (id: string, name: string) => {
    setBusyId(id);
    try {
      const result = await apiPost<{ ok: boolean; message: string }>(`/helpers/${id}/prove`);
      notify(`${name}: ${result.ok ? "check passed" : "check did not pass"} — ${result.message}`, result.ok ? "ok" : "info");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusyId(null);
    }
  };

  const refreshPassports = async () => {
    try {
      await apiPost("/passports/refresh");
      notify("Helper checks refreshed from this machine.", "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const delegate = async () => {
    if (!chosenHelperId || !chosenWorkspaceId || !delegatePrompt.trim()) {
      notify("Choose a helper that passed its check, a workspace and a task.", "info");
      return;
    }
    setDelegateBusy(true);
    setDelegateResult("");
    try {
      const result = await apiPost<{ result: string; runId: string }>(`/helpers/${chosenHelperId}/delegate`, {
        workspaceId: chosenWorkspaceId,
        prompt: delegatePrompt.trim(),
        mode: delegateMode,
      });
      setDelegateResult(result.result);
      notify(`${chosenHelperId} ${delegateMode} finished. Its output is untrusted; check it.`, "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setDelegateBusy(false);
    }
  };

  const benchReportShown = benchReport ?? state.benchmarks[0];
  const benchStatus: { label: string; tone: "ok" | "warn" | "neutral" } = !benchReportShown
    ? { label: "not run", tone: "neutral" }
    : { label: `${benchReportShown.passed}/${benchReportShown.total} passed`, tone: benchReportShown.passed === benchReportShown.total ? "ok" : "warn" };

  return (
    <AccordionList label="Tools and bindings">
      <AccordionRow
        title="Parallel helper runs"
        icon={<Icon name="work" size={15} />}
        subtitle="Run one task across helpers and keep the changes you pick."
        status={{ label: `${state.lanes.length} run${state.lanes.length === 1 ? "" : "s"}`, tone: "neutral" }}
      >
        <LanesPanel state={state} refresh={refresh} notify={notify} />
      </AccordionRow>

      <AccordionRow
        title="Local model connection"
        icon={<Icon name="cpu" size={15} />}
        subtitle="Ollama model, thinking, context window and timeout."
        status={
          localModels === null
            ? { label: "checking", tone: "neutral" }
            : localModels.error
              ? { label: "endpoint error", tone: "bad" }
              : { label: `${localModels.models.length} installed`, tone: "ok" }
        }
      >
      <Card
        title="Local model"
        subtitle="Pick an installed Ollama model for the Auto, Fast, Private and hosted-free routes. No models.json editing needed."
      >
        {localModels?.error && <div className="fa-error-card"><Icon name="alert" size={16} /><div><strong>Ollama endpoint error</strong><p>{localModels.error}</p></div></div>}
        <div className="fa-add-form">
          <div className="fa-add-form-inline">
            <label className="fa-select-wrap">
              <span className="fa-select-label">Installed model</span>
              <select
                value={modelChoice}
                onChange={(e) => setModelChoice(e.target.value)}
                aria-label="Local model"
              >
                {!localModels?.models.some((model) => model.name === modelChoice) && <option value={modelChoice}>{modelChoice} (configured)</option>}
                {(localModels?.models ?? []).map((model) => (
                  <option key={model.name} value={model.name}>
                    {model.name} · {model.tools ? "tools" : "no tools"}{model.size > 0 ? ` · ${(model.size / 1024 ** 3).toFixed(1)} GB` : ""}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span className="fa-select-label">Context window</span>
              <input type="number" min={2048} step={1024} value={contextWindow} onChange={(e) => setContextWindow(e.target.value)} aria-label="Context window" />
            </label>
            <label>
              <span className="fa-select-label">Timeout (ms)</span>
              <input type="number" min={5000} step={1000} value={localTimeout} onChange={(e) => setLocalTimeout(e.target.value)} aria-label="Local model timeout" />
            </label>
          </div>
          <div role="group" aria-label={`Think first with ${modelChoice}`}>
            <span className="fa-select-label">Think first with {modelChoice}, for</span>
            <div className="fa-chip-row">
              {RUN_MODES.map((kind) => (
                <label key={kind} className="fa-check">
                  <input type="checkbox" checked={thinksFor.includes(kind)} disabled={cannotThink && !thinksFor.includes(kind)} onChange={() => toggleThinking(kind)} /> {THINKING_LABELS[kind]}
                </label>
              ))}
            </div>
            <span className="fa-muted fa-small">{cannotThink ? "This model can't think first." : "Off unless you pick it. Thinking takes several times longer, and only some models get better from it. Each model keeps its own choice."}</span>
          </div>
          <div role="group" aria-label={`Faster engine for ${modelChoice}`}>
            <span className="fa-select-label">Faster engine for {modelChoice}</span>
            <div className="fa-chip-row">
              <label className="fa-check">
                <input
                  type="checkbox"
                  checked={fastOn}
                  disabled={!fastOn && fastNames.length === 0}
                  onChange={(e) => setFastEngine((now) => ({ ...now, enabled: e.target.checked, replaces: thinkingModel, model: fastNames.includes(now.model) || !fastNames[0] ? now.model : fastNames[0] }))}
                />{" "}
                Use llama-swap when it is free
              </label>
              {fastOn && (
                <select value={fastEngine.model} onChange={(e) => setFastEngine((now) => ({ ...now, model: e.target.value }))} aria-label="Model in llama-swap">
                  {!fastNames.includes(fastEngine.model) && <option value={fastEngine.model}>{fastEngine.model} (not found)</option>}
                  {fastNames.map((name) => <option key={name} value={name}>{name}</option>)}
                </select>
              )}
            </div>
            <span className="fa-muted fa-small">
              {localModels && localModels.fastModels === null ? `llama-swap does not answer at ${fastEngine.url}.` : "Pick the same model there. Ollama takes over when llama-swap can't load it, and only one of the two uses the graphics card at a time."}
            </span>
          </div>
          <label>
            <span className="fa-select-label">Ollama URL</span>
            <input value={ollamaUrl} onChange={(e) => setOllamaUrl(e.target.value)} aria-label="Ollama URL" />
          </label>
          <div className="fa-form-actions">
            <Button variant="primary" size="sm" disabled={modelBusy || !modelChoice.trim()} onClick={() => void saveLocalModel()}>
              {modelBusy ? "Saving…" : "Save local model"}
            </Button>
            <Button variant="subtle" size="sm" disabled={modelBusy || !modelChoice.trim()} onClick={() => void testLocalModel()}>
              {modelBusy ? "Testing…" : "Test real tool call"}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => void loadLocalModels()}>
              Refresh installed list
            </Button>
            <span className="fa-muted fa-small">Configured: {state.config.models.localModel}. Auto/Fast/Private use this local model when Ollama answers.</span>
          </div>
        </div>
        {testResult && (
          <div className={`fa-note ${testResult.ok ? "fa-note-quiet" : "fa-note-warn"}`}>
            <Icon name={testResult.ok ? "check" : "alert"} size={14} />
            <span>
              <strong>{testResult.ok ? "Tool call passed" : "Tool call failed"}</strong> · {testResult.model} · {testResult.latencyMs} ms · {testResult.detail}
            </span>
          </div>
        )}
        {localModels && localModels.models.length > 0 && (
          <div className="fa-chip-row">
            {localModels.models.map((model) => (
              <button
                type="button"
                key={model.name}
                className={`fa-ws-chip ${model.name === modelChoice ? "is-active" : ""}`}
                onClick={() => setModelChoice(model.name)}
                title={model.capabilities.join(", ")}
              >
                {model.name}
                {model.tools ? <Badge tone="ok">tools</Badge> : <Badge tone="warn">no tools</Badge>}
              </button>
            ))}
          </div>
        )}
      </Card>
      </AccordionRow>

      <AccordionRow
        title="Built-in self-test"
        icon={<Icon name="spark" size={15} />}
        subtitle="A fixed set of test tasks, run in throwaway copies."
        status={benchStatus}
      >
      <Card
        title="Built-in self-test"
        subtitle="A fixed set of test tasks run in throwaway copies: explain, fix and check, plan, review, approve and refuse prompts, helper check, and optionally the browser test."
      >
        <div className="fa-form-actions">
          <Button variant="primary" size="sm" disabled={benchBusy} onClick={() => void runBenchmark()}>
            {benchBusy ? "Running benchmark…" : "Run benchmark"}
          </Button>
          <Button variant="subtle" size="sm" disabled={benchBusy} onClick={() => void runMonitorNow()}>
            Run monitor now
          </Button>
          <Button variant="ghost" size="sm" disabled={benchBusy} onClick={() => void installMonitor()}>
            Install schedule (every 240 min)
          </Button>
          <label className="fa-check-line">
            <input type="checkbox" checked={benchUi} onChange={(e) => setBenchUi(e.target.checked)} /> Include UI smoke test
          </label>
          <label className="fa-check-line">
            <input type="checkbox" checked={benchAnalyze} onChange={(e) => setBenchAnalyze(e.target.checked)} /> Ask the local model to analyze failures
          </label>
        </div>
        {(() => {
          const report = benchReport ?? state.benchmarks[0];
          if (!report) return <p className="fa-muted fa-small">No benchmark has run yet. Run one to record pass rate, latency, TTFT, tool pass rate, tokens and cost.</p>;
          return (
            <div className="fa-stack-sm">
              <div className="fa-chip-row">
                <Badge tone={report.passed === report.total && !report.aborted ? "ok" : "warn"}>{report.passed}/{report.total} passed</Badge>
                {report.aborted && <Badge tone="bad">aborted after timeout</Badge>}
                <Badge tone="neutral">{report.model}</Badge>
                <Badge tone="neutral">{report.modelKind}</Badge>
                <Badge tone="neutral">avg {report.avgLatencyMs} ms</Badge>
                {report.avgTtftMs !== undefined && <Badge tone="info">TTFT {report.avgTtftMs} ms</Badge>}
                <Badge tone="neutral">tool pass {Math.round(report.toolPassRate * 100)}%</Badge>
                <Badge tone={(report.fallbackCount ?? 0) > 0 ? "bad" : "neutral"}>fallbacks {report.fallbackCount ?? 0}</Badge>
                <Badge tone="neutral">tokens {report.tokensIn}/{report.tokensOut}</Badge>
                <Badge tone="neutral">${report.costUsd.toFixed(4)}</Badge>
              </div>
              <div className="fa-table-wrap">
                <table className="fa-table">
                  <thead>
                    <tr><th>Scenario</th><th>Status</th><th>Steps</th><th>Tools</th><th>Tokens</th><th>Time</th><th>Detail</th></tr>
                  </thead>
                  <tbody>
                    {report.scenarios.map((scenario) => (
                      <tr key={scenario.id}>
                        <td><strong>{scenario.id}</strong><span className="fa-muted fa-small"> · {scenario.title}</span></td>
                        <td><Badge tone={scenario.passed ? "ok" : "bad"}>{scenario.passed ? "pass" : "fail"}</Badge></td>
                        <td>{scenario.steps}</td>
                        <td>{scenario.toolCalls} ({Math.round(scenario.toolPassRate * 100)}%)</td>
                        <td>{scenario.tokensIn}/{scenario.tokensOut}</td>
                        <td>{scenario.durationMs} ms</td>
                        <td className="fa-small">{scenario.error ?? scenario.detail ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {report.analysis && <pre className="fa-preview">{report.analysis}</pre>}
              <span className="fa-muted fa-small">Recorded {new Date(report.at * 1000).toLocaleString()} · id {report.id}</span>
            </div>
          );
        })()}
      </Card>
      </AccordionRow>

      <AccordionRow
        title="External coding agents"
        icon={<Icon name="fleet" size={15} />}
        subtitle="Give one small, limited task to a helper that passed its check."
        status={usableHelpers.length > 0 ? { label: `${usableHelpers.length} checked`, tone: "ok" } : { label: "no helper checked yet", tone: "warn" }}
      >
      <div className="fa-guardrail-strip">
        <div className={`fa-guardrail ${sandboxProven ? "is-ok" : "is-warn"}`}>
          <Icon name="shield" size={16} />
          <div>
            <strong>Sandbox {sandboxProven ? "verified" : "not verified"}</strong>
            <span>{state.server.sandbox.backend} · {state.server.sandbox.detail}</span>
          </div>
        </div>
        <div className="fa-guardrail">
          <Icon name="cpu" size={16} />
          <div>
            <strong>Spend caps</strong>
            <span>Monthly cap ${state.config.spend.monthlyCapUsd.toFixed(2)} · per-run cap ${state.config.spend.perRunCapUsd.toFixed(2)}</span>
          </div>
        </div>
        <div className="fa-guardrail">
          <Icon name="clock" size={16} />
          <div>
            <strong>Job policy</strong>
            <span>No owner acts. Unattended runs never send mail, spend money or delete.</span>
          </div>
        </div>
      </div>

      <Card
        title="Orchestrate external coding agents"
        subtitle="Give one small task to a checked helper. Review and plan run in a throwaway copy. Build also runs in a copy and applies only text changes, with checkpoints you can go back to."
      >
        {usableHelpers.length === 0 ? (
          <EmptyState
            icon="plug"
            title="No connected helper yet"
            text="A helper appears here once it is installed, signed in and its check has passed. Add one from the Marketplace."
            action={onAddMore && <Button variant="primary" size="sm" onClick={onAddMore}>Add more</Button>}
          />
        ) : (
          <>
            <div className="fa-add-form">
              <div className="fa-add-form-inline">
                <label className="fa-select-wrap">
                  <span className="fa-select-label">Helper</span>
                  <select value={chosenHelperId} onChange={(e) => setDelegateHelperId(e.target.value)} aria-label="Helper">
                    {usableHelpers.map((helper) => (
                      <option key={helper.id} value={helper.id}>
                        {helper.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="fa-select-wrap">
                  <span className="fa-select-label">Workspace</span>
                  <select value={chosenWorkspaceId} onChange={(e) => setDelegateWorkspaceId(e.target.value)} aria-label="Workspace">
                    {state.workspaces.map((ws) => (
                      <option key={ws.id} value={ws.id}>
                        {ws.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="fa-select-wrap">
                  <span className="fa-select-label">Mode</span>
                  <select value={delegateMode} onChange={(e) => setDelegateMode(e.target.value as typeof delegateMode)} aria-label="Task mode">
                    <option value="review">Review (read-only)</option>
                    <option value="plan">Plan (read-only)</option>
                    <option value="research">Research (read-only)</option>
                    <option value="build">Build (apply text changes with checkpoints)</option>
                  </select>
                </label>
              </div>
              <textarea
                placeholder="What should the helper do? Example: Review src/calc.mjs for concrete risks."
                value={delegatePrompt}
                onChange={(e) => setDelegatePrompt(e.target.value)}
                rows={3}
                aria-label="Helper task prompt"
              />
              <div className="fa-form-actions">
                <Button variant="primary" size="sm" onClick={() => void delegate()} disabled={delegateBusy || !delegatePrompt.trim() || !chosenWorkspaceId}>
                  {delegateBusy ? "Delegating…" : `Delegate to ${usableHelpers.find((h) => h.id === chosenHelperId)?.name ?? "helper"}`}
                </Button>
                <span className="fa-muted fa-small">Privacy checks look at the prompt first. Every build change has a checkpoint you can revert.</span>
              </div>
            </div>
            {delegateResult && (
              <div className="fa-tool-section">
                <span className="fa-eyebrow">Helper report (untrusted)</span>
                <pre className="fa-preview">{delegateResult}</pre>
              </div>
            )}
          </>
        )}
      </Card>
      </AccordionRow>

      <AccordionRow
        title="Routes"
        icon={<Icon name="arrow" size={15} />}
        subtitle="Which model route work uses by default."
        status={{ label: `default ${state.preferences.route}`, tone: "neutral" }}
      >
          <Card title="Routes" subtitle="Auto picks a route from your rules. Private never leaves this machine.">
            <div className="fa-stack-sm">
              {state.routes.map((route) => (
                <div className="fa-route-row" key={route.route}>
                  <div className="fa-route-head">
                    <Badge tone={route.private ? "info" : route.kind === "hosted" ? "warn" : route.kind === "demo" ? "gold" : "ok"}>{route.route}</Badge>
                    <strong>{route.chosen}</strong>
                    <span className="fa-muted fa-small">{route.kind}</span>
                  </div>
                  <p className="fa-muted fa-small">{route.reason}</p>
                </div>
              ))}
            </div>
            <p className="fa-small-note">Set FARADAY_FORCE_DEMO=1 to force the offline Demo model. Without keys or a local model, Faraday picks Demo before a run and labels it; a run never switches to Demo silently.</p>
          </Card>

      </AccordionRow>

      <AccordionRow
        title="Web search"
        icon={<Icon name="search" size={15} />}
        subtitle="Used by the web_search tool only."
        status={state.config.search.provider === "none" ? { label: "off", tone: "neutral" } : { label: state.config.search.provider, tone: "ok" }}
      >
          <Card title="Web search" subtitle="Used by the web_search tool. web_fetch stays available for a known URL.">
            <div className="fa-add-form">
              <label className="fa-select-wrap">
                <span className="fa-select-label">Provider</span>
                <select value={searchProvider} onChange={(e) => setSearchProvider(e.target.value as typeof searchProvider)} aria-label="Search provider">
                  <option value="duckduckgo">DuckDuckGo HTML</option>
                  <option value="searxng">SearXNG (JSON API)</option>
                  <option value="none">Off</option>
                </select>
              </label>
              <label>
                <span className="fa-select-label">Endpoint</span>
                <input value={searchEndpoint} onChange={(e) => setSearchEndpoint(e.target.value)} aria-label="Search endpoint" />
              </label>
              <div className="fa-form-actions">
                <Button variant="primary" size="sm" onClick={() => void saveSearch()}>
                  Save search settings
                </Button>
              </div>
            </div>
          </Card>
      </AccordionRow>

      <AccordionRow
        title="Usage and cost"
        icon={<Icon name="clock" size={15} />}
        subtitle="Measured from this daemon's metrics."
        status={{ label: `$${monthSpend.toFixed(2)} this month`, tone: "neutral" }}
      >
          <Card title="Usage and cost" subtitle="Measured from this daemon's SQLite metrics.">
            <div className="fa-stat-grid">
              <div className="fa-stat">
                <span className="fa-stat-label">Today</span>
                <strong>${todaySpend.toFixed(2)}</strong>
                <span className="fa-muted fa-small">{todayMetrics.filter((m) => m.kind === "model_call").length} model call(s)</span>
              </div>
              <div className="fa-stat">
                <span className="fa-stat-label">This month</span>
                <strong>${monthSpend.toFixed(2)}</strong>
                <span className="fa-muted fa-small">of ${state.config.spend.monthlyCapUsd.toFixed(2)} cap</span>
              </div>
              <div className="fa-stat">
                <span className="fa-stat-label">Tokens in</span>
                <strong>{tokensIn.toLocaleString()}</strong>
                <span className="fa-muted fa-small">this month</span>
              </div>
              <div className="fa-stat">
                <span className="fa-stat-label">Tokens out</span>
                <strong>{tokensOut.toLocaleString()}</strong>
                <span className="fa-muted fa-small">this month</span>
              </div>
            </div>
            <p className="fa-small-note">Local GPU minutes are not measured. Helper quota windows are not connected in this version.</p>
          </Card>

      </AccordionRow>

      <AccordionRow
        title="Helpers"
        icon={<Icon name="plug" size={15} />}
        subtitle="External tools found on PATH."
        status={{ label: `${usableHelpers.length} connected, ${installedHelpers.length - usableHelpers.length} need a check`, tone: usableHelpers.length > 0 ? "ok" : "warn" }}
      >
      <Card title="Helpers" subtitle="Installed helpers. A helper that is blocked or whose check lapsed shows as Needs check; only tools that were never found are left out.">
        {installedHelpers.length === 0 ? (
          <EmptyState icon="plug" title="No helpers installed yet" text="Install a tool, sign in once, then check it in the Marketplace." action={onAddMore && <Button variant="primary" size="sm" onClick={onAddMore}>Add more</Button>} />
        ) : (
          <div className="fa-helper-grid">
            {installedHelpers.map((helper) => (
              <article className={`fa-helper-card ${helper.installed ? "" : "is-missing"} ${helper.blockedReason ? "is-blocked" : ""}`} key={helper.id}>
                <div className="fa-helper-head">
                  <div>
                    <strong>{helper.name}</strong>
                    <span className="fa-muted fa-small"> <code className="fa-inline-code">{helper.command}</code> · {helper.version ?? "not found"}</span>
                  </div>
                  <Badge tone={isConnectedHelper(helper) ? statusTone(helper.status) : "warn"}>{isConnectedHelper(helper) ? statusLabel(helper.status) : "Needs check"}</Badge>
                </div>
                <div className="fa-chip-row">
                  {helper.jobFit.map((fit) => (
                    <Badge key={fit} tone="neutral">{fit}</Badge>
                  ))}
                  {helper.strengths?.slice(0, 3).map((fit) => (
                    <Badge key={`strength-${fit}`} tone="accent">{fit}</Badge>
                  ))}
                  {helper.canDelegate && <Badge tone="ok">delegate ready</Badge>}
                </div>
                <p className="fa-small-note">{helper.note}</p>
                {helper.blockedReason && (
                  <div className="fa-proof-box">
                    <span className="fa-kv-label">Blocked</span>
                    <p className="fa-small-note">{helper.blockedReason}</p>
                  </div>
                )}
                <div className="fa-proof-box">
                  <div className="fa-proof-line">
                    <span className="fa-kv-label">Review check</span>
                    <Badge tone={statusTone(helper.reviewProof.status)}>{helper.reviewProof.status}</Badge>
                  </div>
                  {helper.reviewProof.reason && <p className="fa-small-note">{helper.reviewProof.reason}</p>}
                  <div className="fa-proof-line">
                    <span className="fa-kv-label">Checked</span>
                    <span className="fa-muted fa-small">{helper.reviewProof.provedAt ? fmtDateTime(helper.reviewProof.provedAt) : "never"}</span>
                  </div>
                  <Button
                    variant="subtle"
                    size="sm"
                    disabled={!helper.installed || Boolean(helper.blockedReason) || busyId === helper.id}
                    title="Runs the helper once in a temporary workspace and checks that it answers without changing files."
                    onClick={() => void proveHelper(helper.id, helper.name)}
                  >
                    {busyId === helper.id ? "Checking…" : helper.reviewProof.status === "proven" ? "Run check again" : "Run check"}
                  </Button>
                </div>
              </article>
            ))}
          </div>
        )}
        <p className="fa-small-note">
          A helper without a passed review check stays experimental. The check runs the helper once in a temporary folder and confirms it answers and changes no files. Privacy checks look at every delegation prompt first. Build tasks run in a disposable copy and only text changes are applied, with checkpoints. Blocked helpers are never launched.
        </p>
      </Card>
      </AccordionRow>

      <AccordionRow
        title="Helper checks"
        icon={<Icon name="shield" size={15} />}
        subtitle="Which helpers passed a check on this computer."
        status={{ label: `${state.passports.length} recorded`, tone: state.passports.length > 0 ? "ok" : "neutral" }}
      >
        <div className="fa-form-actions">
          <Button variant="subtle" size="sm" onClick={() => void refreshPassports()}>
            <Icon name="refresh" size={15} /> Refresh checks
          </Button>
        </div>
      <Card title="Helper checks" subtitle="Helpers that passed a check on this computer, with evidence fingerprints (hashes) and environment labels.">
        <div className="fa-table-wrap">
          <table className="fa-table">
            <thead>
              <tr>
                <th>Subject</th>
                <th>Status</th>
                <th>Version</th>
                <th>Environment</th>
                <th>Checked</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {state.passports.map((p) => (
                <tr key={`${p.subjectType}:${p.subjectId}`}>
                  <td>
                    <strong>{p.subjectId}</strong>
                    <span className="fa-muted fa-small"> · {p.subjectType}</span>
                  </td>
                  <td><Badge tone={statusTone(p.status)}>{p.status}</Badge></td>
                  <td><code className="fa-inline-code">{p.version}</code></td>
                  <td className="fa-small">{p.environment}</td>
                  <td className="fa-small">{p.provedAt ? fmtDateTime(p.provedAt) : "—"}</td>
                  <td className="fa-small">{p.reason ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      </AccordionRow>
    </AccordionList>
  );
}
