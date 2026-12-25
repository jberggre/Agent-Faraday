import { useEffect, useRef, useState } from "react";
import type { SetupState } from "@faraday/protocol";
import { apiGet, apiPost } from "../api.ts";
import { BenchPanel, DiscoverPanel, MachineSummary, ModelList, Recommendations, ResultsTable, StarterPanel } from "../setup/SetupParts.tsx";
import { hasResults, useSetup } from "../setup/useSetup.ts";
import { ConnectToolsStep } from "../setup/ConnectToolsStep.tsx";
import { Button, Modal } from "../ui.tsx";

const STEPS = ["Your machine", "Models you have", "What to try", "Speed test and tools", "Results"];

/**
 * Five-step setup: what this computer can run, which models are installed,
 * optional new models, a short test, and the results. Skip, close and Done
 * remember the choice, so the wizard does not open again on its own.
 */
export function SetupWizard({ onClose }: { onClose: () => void }) {
  const { state, loadError, load } = useSetup();
  const [step, setStep] = useState(0);

  // When a test that ran while this window was open finishes, show what it found.
  const finishedAt = state?.job.finishedAt ?? 0;
  const seenFinish = useRef<number | null>(null);
  useEffect(() => {
    if (!state) return;
    if (seenFinish.current !== null && finishedAt > seenFinish.current && state.job.status === "done") {
      setStep((current) => (current === 3 ? 4 : current));
    }
    seenFinish.current = finishedAt;
  }, [state, finishedAt]);

  const finish = async () => {
    try {
      await apiPost<{ dismissed: true }>("/setup/dismiss");
    } catch {
      // Closing still works if the daemon did not answer; the wizard may open again next time.
    }
    onClose();
  };

  return (
    <Modal title="Set up Faraday" onClose={() => void finish()} wide>
      <nav className="fa-wizard-steps" aria-label="Setup steps">
        {STEPS.map((title, index) => (
          <span key={title} className={`fa-wizard-step ${index === step ? "is-current" : ""} ${index < step ? "is-done" : ""}`} aria-current={index === step ? "step" : undefined}>
            {index + 1}. {title}
          </span>
        ))}
      </nav>

      {!state ? (
        <div className="fa-wizard-body">
          {loadError ? (
            <>
              <p className="fa-form-error">Could not read this computer&apos;s setup: {loadError}</p>
              <div className="fa-form-actions">
                <Button variant="primary" size="sm" onClick={() => void load()}>
                  Try again
                </Button>
              </div>
            </>
          ) : (
            <p className="fa-muted">Checking this computer…</p>
          )}
        </div>
      ) : (
        <div className="fa-wizard-body">
          {step === 0 && <MachineStep state={state} />}
          {step === 1 && <ModelsStep state={state} load={load} />}
          {step === 2 && (
            <>
              <h3 className="fa-card-title">What to try</h3>
              <DiscoverPanel state={state} load={load} />
            </>
          )}
          {step === 3 && (
            <>
              <h3 className="fa-card-title">Benchmark</h3>
              <p className="fa-muted">Each model answers a few graded tasks: fixing bugs, writing code, using tools and following instructions. Results are checked by rules, not by another model.</p>
              <BenchPanel state={state} load={load} />
              <ConnectToolsStep />
            </>
          )}
          {step === 4 && (
            <>
              <h3 className="fa-card-title">Results</h3>
              {state.job.status === "running" && <p className="fa-muted">Still testing in the background. Results fill in as each model finishes.</p>}
              <ResultsTable results={state.results} models={state.models} />
              {hasResults(state) && (
                <>
                  <h4 className="fa-card-title">Use this for</h4>
                  <Recommendations results={state.results} />
                </>
              )}
              <MainModelLine state={state} />
              <YourFilesChoice />
              <p className="fa-muted">You can run this again any time from Settings, then Models.</p>
            </>
          )}
        </div>
      )}

      <div className="fa-wizard-nav">
        <div className="fa-form-actions">
          {step > 0 && (
            <Button size="sm" onClick={() => setStep((s) => s - 1)}>
              Back
            </Button>
          )}
          <Button variant="subtle" size="sm" onClick={() => void finish()}>
            Skip setup
          </Button>
        </div>
        {step < STEPS.length - 1 ? (
          <Button variant="primary" size="sm" disabled={!state} onClick={() => setStep((s) => s + 1)}>
            {step === 3 ? "Continue" : "Next"}
          </Button>
        ) : (
          <Button variant="primary" size="sm" onClick={() => void finish()}>
            Done
          </Button>
        )}
      </div>
    </Modal>
  );
}

function MachineStep({ state }: { state: SetupState }) {
  return (
    <>
      <h3 className="fa-card-title">Your machine</h3>
      <MachineSummary machine={state.machine} />
      {state.sandbox.fix && (
        <div className="fa-setup-notice fa-setup-notice-warn">
          <p>
            <strong>The sandbox is off.</strong> It keeps the commands Faraday runs inside your project. Without it, Faraday won&apos;t run commands on its own.
          </p>
          <p>{state.sandbox.fix}</p>
        </div>
      )}
      <p className="fa-muted">Faraday only checks this computer. Nothing is downloaded or searched until you press a button.</p>
    </>
  );
}

function ModelsStep({ state, load }: { state: SetupState; load: () => Promise<void> }) {
  return (
    <>
      <h3 className="fa-card-title">Models you have</h3>
      <ModelList models={state.models} ollamaError={state.ollamaError} onRetry={() => void load()} main={state.mainModel.name} />
      {!state.ollamaError && <StarterPanel state={state} load={load} />}
    </>
  );
}

function MainModelLine({ state }: { state: SetupState }) {
  if (state.mainModel.installed) return <p>Faraday answers with <strong>{state.mainModel.name}</strong>.</p>;
  return (
    <div className="fa-setup-notice fa-setup-notice-warn" role="alert">
      <p>
        <strong>No model is chosen yet, so Faraday can&apos;t answer you.</strong> Go back to &quot;Models you have&quot; and pick or download one. Or connect an online service under Connect.
      </p>
    </div>
  );
}

/** Reading the owner's documents starts off. This is where a new owner is asked. */
function YourFilesChoice() {
  const [on, setOn] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    apiGet<{ sources: Array<{ id: string; on: boolean }> }>("/suggestions")
      .then((data) => setOn(data.sources.find((s) => s.id === "documents")?.on ?? null))
      .catch(() => setOn(null));
  }, []);
  if (on === null) return null;
  const change = async (next: boolean) => {
    setError(null);
    try {
      await apiPost("/suggestions/sources", { id: "documents", on: next });
      setOn(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };
  return (
    <div className="fa-setup-notice">
      <label className="fa-setup-check">
        <input type="checkbox" checked={on} onChange={(e) => void change(e.target.checked)} />
        <span>
          <strong>Look through my documents for things I can help with</strong>
        </span>
      </label>
      <p className="fa-muted">Only a model on this computer reads them. Never photos, passwords, keys or browser logins. You can change this on the Today page, under &quot;What I look at&quot;.</p>
      {error && <p className="fa-form-error">{error}</p>}
    </div>
  );
}
