import { useState } from "react";
import type { SetupCandidate, SetupCategory, SetupDiscoverResponse, SetupJobState, SetupMachine, SetupModel, SetupPullState, SetupResults, SetupState } from "@faraday/protocol";
import { apiPost, apiPut } from "../api.ts";
import { Badge, Button, EmptyState } from "../ui.tsx";
import { graphicsLine } from "./graphics.ts";
import { CATEGORY_LABEL, CATEGORY_ORDER, FIT_LABEL, benchableModels, benchedByDefault, fmtMs, friendlyError, gb, secs } from "./useSetup.ts";

export function Stars({ value }: { value: number | null }) {
  if (value === null) return <span className="fa-muted">not tested</span>;
  return (
    <span className="fa-stars" aria-label={`${value} of 5 stars`}>
      {"★".repeat(value)}
      <span className="fa-stars-empty">{"★".repeat(5 - value)}</span>
    </span>
  );
}

export function FitBadge({ model }: { model: Pick<SetupModel, "fit" | "measured"> }) {
  const info = FIT_LABEL[model.fit];
  return (
    <Badge tone={info.tone} title={info.hint}>
      {info.label}
      {!model.measured && model.fit !== "no_tools" ? " (estimate)" : ""}
    </Badge>
  );
}

export function MachineSummary({ machine }: { machine: SetupMachine }) {
  return (
    <dl className="fa-setup-facts">
      <dt>Graphics card</dt>
      <dd>
        {graphicsLine(machine)}
      </dd>
      <dt>Memory</dt>
      <dd>{gb(machine.ramMb)} RAM</dd>
      <dt>Free disk space</dt>
      <dd>{gb(machine.freeDiskMb)} free where models are stored</dd>
    </dl>
  );
}

const OLLAMA_INSTALL = "curl -fsSL https://ollama.com/install.sh | sh";

/** Makes an installed model the one Faraday answers with. */
export async function useModel(name: string): Promise<void> {
  await apiPut("/models/local", { localModel: name });
}

const isMain = (name: string, main?: string): boolean => name === main || name === `${main}:latest`;

export function ModelList({ models, ollamaError, onRetry, main }: { models: SetupModel[]; ollamaError?: string; onRetry: () => void; main?: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const choose = async (name: string) => {
    setBusy(true);
    setError(null);
    try {
      await useModel(name);
      onRetry();
    } catch (err) {
      setError(friendlyError(err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };
  if (ollamaError) {
    return (
      <div className="fa-setup-notice fa-setup-notice-warn" role="alert">
        <p>
          <strong>Ollama is not running.</strong> Faraday runs chat models with Ollama, a free app that runs AI models on this computer. Start Ollama, then press Retry.
        </p>
        <p>
          Don&apos;t have it yet? Get it from{" "}
          <a href="https://ollama.com/download" target="_blank" rel="noreferrer">ollama.com/download</a>. On Linux, run this in a terminal:
        </p>
        <pre className="fa-preview">{OLLAMA_INSTALL}</pre>
        <p className="fa-muted fa-setup-raw">Technical detail: {ollamaError}</p>
        <div className="fa-form-actions">
          <Button variant="primary" size="sm" onClick={onRetry}>
            Retry
          </Button>
        </div>
      </div>
    );
  }
  if (models.length === 0) {
    return (
      <div className="fa-setup-notice">
        <EmptyState
          icon="cpu"
          title="No chat models installed yet"
          text="Faraday needs one to answer you. Download one below, or look for others in the next step."
          action={
            <Button size="sm" onClick={onRetry}>
              Retry
            </Button>
          }
        />
      </div>
    );
  }
  return (
    <ul className="fa-setup-list">
      {models.map((model) => (
        <li key={model.digest} className="fa-setup-row">
          <div className="fa-setup-row-main">
            <strong>{model.name}</strong>
            <span className="fa-muted">
              {[gb(model.sizeMb), model.parameterSize, model.quantization].filter(Boolean).join(" · ")}
            </span>
            <span className="fa-muted fa-setup-detail">{model.detail}</span>
          </div>
          <div className="fa-setup-row-side">
            <FitBadge model={model} />
            {isMain(model.name, main) ? (
              <Badge tone="ok" title="Faraday answers with this model.">In use</Badge>
            ) : (
              <Button size="sm" disabled={busy} onClick={() => void choose(model.name)}>
                Use this model
              </Button>
            )}
          </div>
        </li>
      ))}
      {error && <li className="fa-form-error">{error}</li>}
    </ul>
  );
}

/** Why a model has no scores: it was skipped, so say so instead of "not tested". */
const SKIPPED: Partial<Record<SetupModel["fit"], string>> = {
  no_tools: "Can't use Faraday's tools, so it was skipped. You can still chat with it.",
  wont_run: "Would not load on this computer, so it was skipped.",
};

export function ResultsTable({ results, models = [] }: { results: SetupResults; models?: SetupModel[] }) {
  if (results.models.length === 0) {
    return <p className="fa-muted">No models yet. Install one in Ollama, then run a test.</p>;
  }
  return (
    <div className="fa-table-wrap">
      <table className="fa-table fa-setup-table">
        <thead>
          <tr>
            <th>Model</th>
            {CATEGORY_ORDER.map((category) => (
              <th key={category}>{CATEGORY_LABEL[category]}</th>
            ))}
            <th>Speed</th>
          </tr>
        </thead>
        <tbody>
          {results.models.map((model) => {
            const fit = models.find((m) => m.digest === model.digest)?.fit;
            const skipped = model.mode === null && fit ? SKIPPED[fit] : undefined;
            return (
            <tr key={model.digest}>
              <td>
                <strong>{model.name}</strong>
                <div className="fa-muted">
                  {model.mode === "full" ? "Full test, 3 tries" : model.mode === "quick" ? "Quick test, 1 try" : skipped ? "Skipped" : "Not tested yet"}
                </div>
                {model.failures.length > 0 && (
                  <details className="fa-setup-fails">
                    <summary>Why {model.failures.length} failed</summary>
                    <ul className="fa-plain-list">
                      {model.failures.map((failure) => (
                        <li key={`${failure.title}-${failure.run}`}>
                          <strong>{failure.title}</strong>
                          {model.mode === "full" ? ` (try ${failure.run})` : ""}: {failure.detail || "The check did not pass."}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                {model.staleResults > 0 && (
                  <div className="fa-muted">Older results for a previous version are not counted.</div>
                )}
              </td>
              {skipped && (
                <td colSpan={CATEGORY_ORDER.length + 1}>{skipped}</td>
              )}
              {!skipped && CATEGORY_ORDER.map((category) => {
                const score = model.categories[category];
                return (
                  <td key={category}>
                    <Stars value={score.stars} />
                    {score.stars !== null && (
                      <div className="fa-setup-raw-count">
                        {score.passed}/{score.total}
                        {score.medianSeconds !== null ? ` · ${secs(score.medianSeconds)}` : ""}
                      </div>
                    )}
                    {score.notCounted > 0 && <div className="fa-muted">{score.notCounted} failed to run, not counted</div>}
                  </td>
                );
              })}
              {!skipped && <td>
                {model.medianSeconds !== null ? (
                  <>
                    {secs(model.medianSeconds)} median
                    {model.medianTokensPerSec !== null && <div className="fa-muted">{Math.round(model.medianTokensPerSec)} tokens/s</div>}
                  </>
                ) : (
                  <span className="fa-muted">—</span>
                )}
              </td>}
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Recommendations({ results }: { results: SetupResults }) {
  return (
    <ul className="fa-plain-list fa-setup-recs">
      {CATEGORY_ORDER.map((category: SetupCategory) => {
        const rec = results.recommendations[category];
        // Matches MIN_RECOMMENDATION_TASKS in packages/kernel/src/setup/score.ts.
        const someSmall = results.models.some((m) => m.categories[category].total > 0 && m.categories[category].total < 3);
        const empty = someSmall ? "not enough completed tasks yet. A recommendation needs at least 3 here, so run the full test." : "no model has passed a task here yet";
        return (
          <li key={category}>
            <strong>{CATEGORY_LABEL[category]}:</strong>{" "}
            {rec.model ? `${rec.model} (${rec.passed}/${rec.total} passed)` : empty}
          </li>
        );
      })}
    </ul>
  );
}

export function ProgressBar({ value, max, label }: { value: number; max: number; label: string }) {
  const pct = max > 0 ? Math.min(100, Math.round((value / max) * 100)) : 0;
  return (
    <div className="fa-setup-progress" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={value}>
      <span style={{ width: `${pct}%` }} />
    </div>
  );
}

/** Runs the graded tests for the chosen models. The job keeps running on the daemon if this page closes. */
export function BenchPanel({
  state,
  load,
  defaultMode = "quick",
}: {
  state: SetupState;
  load: () => Promise<void>;
  defaultMode?: "quick" | "full";
}) {
  const usable = benchableModels(state);
  const atFirst = benchedByDefault(state);
  const [picked, setPicked] = useState<string[] | null>(null);
  const [mode, setMode] = useState<"quick" | "full">(defaultMode);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selected = (picked ?? atFirst).filter((name) => usable.includes(name));
  const job: SetupJobState = state.job;
  const running = job.status === "running";

  const start = async (fresh: boolean) => {
    if (fresh) {
      const names = selected.join(", ");
      const ok = window.confirm(`Delete the saved results for ${names} and test ${selected.length === 1 ? "it" : "them"} again from the start? This cannot be undone.`);
      if (!ok) return;
    }
    setBusy(true);
    setError(null);
    try {
      await apiPost<SetupJobState>("/setup/bench", { models: selected, mode, fresh });
      await load();
    } catch (err) {
      setError(friendlyError(err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    setBusy(true);
    try {
      await apiPost<SetupJobState>("/setup/bench/cancel");
      await load();
    } catch (err) {
      setError(friendlyError(err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };

  const toggle = (name: string) => {
    setPicked((current) => {
      const base = current ?? atFirst;
      return base.includes(name) ? base.filter((n) => n !== name) : [...base, name];
    });
  };

  if (usable.length === 0 && !running) {
    return <p className="fa-muted">No installed model can be tested yet. Install one in Ollama, then press Retry.</p>;
  }

  return (
    <div className="fa-stack-sm">
      {!running && (
        <>
          <fieldset className="fa-setup-picker">
            <legend className="fa-muted">Models to test</legend>
            {usable.map((name) => (
              <label key={name} className="fa-setup-check">
                <input type="checkbox" checked={selected.includes(name)} onChange={() => toggle(name)} />
                <span>{name}</span>
              </label>
            ))}
          </fieldset>
          <div className="fa-seg" role="radiogroup" aria-label="Test length">
            <button type="button" role="radio" aria-checked={mode === "quick"} className={`fa-seg-btn ${mode === "quick" ? "is-active" : ""}`} onClick={() => setMode("quick")}>
              Quick: one try per task
            </button>
            <button type="button" role="radio" aria-checked={mode === "full"} className={`fa-seg-btn ${mode === "full" ? "is-active" : ""}`} onClick={() => setMode("full")}>
              Full: three tries, slower
            </button>
          </div>
          <div className="fa-form-actions">
            <Button variant="primary" size="sm" disabled={busy || selected.length === 0} onClick={() => void start(false)}>
              {mode === "full" ? "Run full test" : "Run quick test"}
            </Button>
            <Button variant="ghost" size="sm" disabled={busy || selected.length === 0} onClick={() => void start(true)}>
              Delete old results and start over
            </Button>
          </div>
        </>
      )}
      {running && (
        <div className="fa-setup-notice">
          <p>
            {job.current ? (
              <>
                <strong>Testing {job.current.model}</strong>: {job.current.title}
                {job.current.run ? ` (try ${job.current.run})` : ""}
              </>
            ) : (
              "Starting the test…"
            )}
          </p>
          <ProgressBar value={job.completed} max={job.total} label="Benchmark progress" />
          <p className="fa-muted">
            {job.completed} of {job.total} tasks done. You can close this page. The test keeps running. Chats wait until it finishes or is cancelled.
          </p>
          {job.message && <p className="fa-muted">{job.message}</p>}
          <div className="fa-form-actions">
            <Button variant="danger" size="sm" disabled={busy} onClick={() => void cancel()}>
              Cancel test
            </Button>
          </div>
        </div>
      )}
      {!running && job.status !== "idle" && job.message && (
        <p className="fa-muted">
          Last test ({fmtMs(job.finishedAt ?? job.startedAt)}): {job.message}
        </p>
      )}
      {error && <p className="fa-form-error">{error}</p>}
    </div>
  );
}

/** The running download, or how the last one ended. */
function PullProgress({ pull, load }: { pull: SetupPullState; load: () => Promise<void> }) {
  const [error, setError] = useState<string | null>(null);
  const cancel = async () => {
    try {
      await apiPost<SetupPullState>("/setup/pull/cancel");
      await load();
    } catch (err) {
      setError(friendlyError(err instanceof Error ? err.message : String(err)));
    }
  };
  if (pull.status !== "running") return pull.status !== "idle" && pull.message ? <p className="fa-muted" role="status">{pull.message}</p> : null;
  return (
    <div className="fa-setup-notice">
      <p>
        <strong>Downloading {pull.model ?? pull.repo}</strong>
      </p>
      <ProgressBar value={pull.completedMb ?? 0} max={pull.totalMb ?? 0} label="Download progress" />
      <p className="fa-muted">
        {gb(pull.completedMb ?? 0)} of {gb(pull.totalMb ?? 0)}
      </p>
      <div className="fa-form-actions">
        <Button variant="danger" size="sm" onClick={() => void cancel()}>
          Cancel download
        </Button>
      </div>
      {error && <p className="fa-form-error">{error}</p>}
    </div>
  );
}

/** Known models to begin with, each with its download size. Nothing downloads until the button is pressed. */
export function StarterPanel({ state, load }: { state: SetupState; load: () => Promise<void> }) {
  const [error, setError] = useState<string | null>(null);
  const pulling = state.pull.status === "running";
  const offered = state.starters.filter((starter) => !state.models.some((m) => m.name === starter.name));
  const download = async (name: string) => {
    setError(null);
    try {
      await apiPost<SetupPullState>("/setup/pull", { starter: name });
      await load();
    } catch (err) {
      setError(friendlyError(err instanceof Error ? err.message : String(err)));
    }
  };
  return (
    <div className="fa-stack-sm">
      {/* An old failure says nothing useful once a model is in use. */}
      {!(state.mainModel.installed && state.pull.status === "failed") && <PullProgress pull={state.pull} load={load} />}
      {!state.mainModel.installed && offered.length > 0 && (
        <>
          <h4 className="fa-card-title">Good models to begin with</h4>
          <ul className="fa-setup-list">
            {offered.map((starter) => (
              <li key={starter.name} className="fa-setup-row">
                <div className="fa-setup-row-main">
                  <strong>{starter.name}</strong>
                  <span className="fa-muted">About {gb(starter.sizeMb)} to download</span>
                  <span className="fa-muted fa-setup-detail">{starter.note}</span>
                </div>
                <div className="fa-setup-row-side">
                  {starter.fit === "wont_fit" ? <Badge tone="bad" title={starter.detail}>Probably too big</Badge> : starter.recommended ? <Badge tone="ok" title={starter.detail}>Best fit here</Badge> : starter.fit === "slow" && <Badge tone="warn" title={starter.detail}>Runs slowly</Badge>}
                  <Button variant={starter.recommended ? "primary" : "ghost"} size="sm" disabled={pulling || starter.fit === "wont_fit"} onClick={() => void download(starter.name)}>
                    Download and use
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
      {error && <p className="fa-form-error">{error}</p>}
    </div>
  );
}

/**
 * The built-in list, which needs no search, and below it a search of Hugging Face that only runs after a click.
 * Nothing downloads until Download is pressed.
 */
export function DiscoverPanel({ state, load }: { state: SetupState; load: () => Promise<void> }) {
  const [found, setFound] = useState<SetupDiscoverResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pull: SetupPullState = state.pull;
  const pulling = pull.status === "running";

  const find = async () => {
    setBusy(true);
    setError(null);
    try {
      setFound(await apiPost<SetupDiscoverResponse>("/setup/discover"));
    } catch (err) {
      setFound(null);
      setError(`${friendlyError(err instanceof Error ? err.message : String(err))} The list above still works.`);
    } finally {
      setBusy(false);
    }
  };

  const download = async (what: { starter: string } | { repo: string; quant: string }) => {
    setError(null);
    try {
      await apiPost<SetupPullState>("/setup/pull", what);
      await load();
    } catch (err) {
      setError(friendlyError(err instanceof Error ? err.message : String(err)));
    }
  };

  return (
    <div className="fa-stack-sm">
      <p className="fa-muted">
        Models from known makers, picked for this computer. Whether one fits is a guess from its file size; only a test shows how well it really works. Downloading one is optional.
      </p>
      <PullProgress pull={pull} load={load} />
      <ul className="fa-setup-list">
        {state.suggestions.map((model) => (
          <li key={model.name} className="fa-setup-row">
            <div className="fa-setup-row-main">
              <strong>{model.name}</strong>
              <span className="fa-muted">
                {model.publisher} · {model.license} license · {gb(model.sizeMb)} download
              </span>
              <span className="fa-muted fa-setup-detail">{model.note}</span>
              {model.fit !== "should_run" && <span className="fa-muted fa-setup-detail">{model.detail}</span>}
            </div>
            <div className="fa-setup-row-side">
              {model.recommended && <Badge tone="ok">Recommended</Badge>}
              {model.installed ? (
                <Badge tone="info">Installed</Badge>
              ) : (
                <>
                  {model.fit === "wont_fit" && <Badge tone="bad">Probably too big</Badge>}
                  {model.fit === "slow" && <Badge tone="warn">Too big for the card, slow</Badge>}
                  <Button variant={model.recommended ? "primary" : "ghost"} size="sm" disabled={pulling || model.fit === "wont_fit"} onClick={() => void download({ starter: model.name })}>
                    Download
                  </Button>
                </>
              )}
            </div>
          </li>
        ))}
      </ul>
      <div className="fa-form-actions">
        <Button variant="ghost" size="sm" disabled={busy || pulling} onClick={() => void find()}>
          {busy ? "Searching…" : "Search Hugging Face for more"}
        </Button>
      </div>
      {found && <FoundModels found={found} pulling={pulling} download={download} />}
      {error && <p className="fa-form-error">{error}</p>}
    </div>
  );
}

function FoundModels({ found, pulling, download }: { found: SetupDiscoverResponse; pulling: boolean; download: (what: { repo: string; quant: string }) => Promise<void> }) {
  const some: SetupCandidate[] = found.candidates;
  return (
    <>
      {found.partial && <p className="fa-muted">Part of Hugging Face did not answer, so this search may be short.</p>}
      {some.length === 0 ? (
        <p className="fa-muted">The search found nothing more that fits this computer. The list above still works.</p>
      ) : (
        <>
          <h4 className="fa-card-title">Also on Hugging Face</h4>
          <ul className="fa-setup-list">
            {some.map((candidate) => (
              <li key={`${candidate.repo}:${candidate.quant}`} className="fa-setup-row">
                <div className="fa-setup-row-main">
                  <strong>{candidate.repo.slice(candidate.repo.indexOf("/") + 1).replace(/[-_.]gguf$/i, "")}</strong>
                  <span className="fa-muted">
                    {candidate.publisher}
                    {candidate.packager ? `, converted by ${candidate.packager}` : ""}
                    {candidate.license ? ` · ${candidate.license} license` : " · license not stated"} · {gb(candidate.sizeMb)} download
                  </span>
                  <span className="fa-muted fa-setup-detail">{candidate.images ? "Chat, and can read images." : "Chat, text only."} Not tested with Faraday.</span>
                </div>
                <div className="fa-setup-row-side">
                  <Button size="sm" disabled={pulling} onClick={() => void download({ repo: candidate.repo, quant: candidate.quant })}>
                    Download
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
