import { Button, Card } from "../ui.tsx";
import { BenchPanel, MachineSummary, ModelList, Recommendations, ResultsTable, StarterPanel } from "./SetupParts.tsx";
import { hasResults, useSetup } from "./useSetup.ts";

/** Settings, Models: what this computer runs, installed models, saved results, and a re-runnable test. */
export function ModelsTab({ onOpenWizard }: { onOpenWizard: () => void }) {
  const { state, loadError, load } = useSetup();

  if (!state) {
    return (
      <Card title="Models" subtitle="Chat models on this computer, and how well each one did.">
        {loadError ? (
          <div className="fa-stack-sm">
            <p className="fa-form-error">Could not read model status: {loadError}</p>
            <div className="fa-form-actions">
              <Button size="sm" onClick={() => void load()}>
                Try again
              </Button>
            </div>
          </div>
        ) : (
          <p className="fa-muted">Checking this computer…</p>
        )}
      </Card>
    );
  }

  return (
    <div className="fa-stack">
      <Card
        title="This computer"
        subtitle="What Faraday can use to run local models."
        actions={
          <Button size="sm" onClick={onOpenWizard}>
            Open setup wizard
          </Button>
        }
      >
        <MachineSummary machine={state.machine} />
      </Card>

      <Card title="Installed models" subtitle="Estimates are marked as estimates. Measured results come from a real load or test.">
        <ModelList models={state.models} ollamaError={state.ollamaError} onRetry={() => void load()} main={state.mainModel.name} />
        {!state.ollamaError && <StarterPanel state={state} load={load} />}
      </Card>

      <Card title="Test results" subtitle="Stars show how well each model did. 5/6 · 34s means it passed 5 of 6 tasks, with a median time of 34 seconds.">
        <ResultsTable results={state.results} models={state.models} />
        {hasResults(state) && (
          <>
            <h4 className="fa-card-title">Use this for</h4>
            <Recommendations results={state.results} />
          </>
        )}
      </Card>

      <Card title="Run a test" subtitle="Quick tries each task once. Full tries three times and takes longer. It runs in the background, so you can leave this page.">
        <BenchPanel state={state} load={load} />
      </Card>
    </div>
  );
}
