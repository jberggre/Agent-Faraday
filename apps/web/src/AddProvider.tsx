// Add provider wizard: Provider -> Identity -> Config. Opens as a dialog from the Connect page.
import { useEffect, useState } from "react";
import type { NotifyFn } from "./types.ts";
import { Badge, Button, Modal } from "./ui.tsx";
import { EMPTY_WIZARD, HAND_ONLY_NOTE, WIZARD_STEPS, chooseProvider, goToStep, nextStep, prevStep, providerTileView, type WizardState } from "./addProviderModel.ts";
import { loadProviderCatalog, type ProviderEntry } from "./providerApi.ts";
import { ConfigStep, IdentityStep } from "./AddProviderSteps.tsx";

export function AddProvider({
  onClose,
  onChanged,
  notify,
}: {
  onClose: () => void;
  onChanged: () => Promise<void>;
  notify: NotifyFn;
}) {
  const [entries, setEntries] = useState<ProviderEntry[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [wizard, setWizard] = useState<WizardState>(EMPTY_WIZARD);

  const load = async () => {
    setLoadError(null);
    try {
      setEntries(await loadProviderCatalog());
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  };

  useEffect(() => {
    void load();
  }, []);

  useEffect(() => {
    const onFocus = () => {
      void load();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const entry = entries?.find((item) => item.id === wizard.providerId) ?? null;

  const onAdded = async () => {
    setWizard((current) => ({ ...current, added: true }));
    notify("Provider added.", "ok");
    await onChanged();
  };

  return (
    <Modal title="Add provider" onClose={onClose} wide>
      <div className="fa-connect-tabs" aria-label="Wizard steps">
        {WIZARD_STEPS.map((item, index) => (
          <span key={item.id} className={`fa-connect-tab ${item.id === wizard.step ? "is-active" : ""}`} aria-current={item.id === wizard.step ? "step" : undefined}>
            {index + 1}. {item.label}
          </span>
        ))}
      </div>

      {loadError && (
        <div className="fa-stack-sm">
          <p className="fa-form-error" role="alert">Could not load providers: {loadError}</p>
          <div className="fa-form-actions">
            <Button size="sm" onClick={() => void load()}>
              Try again
            </Button>
          </div>
        </div>
      )}
      {!entries && !loadError && <p className="fa-muted fa-small">Loading providers...</p>}

      {entries && wizard.step === "provider" && (
        <div className="fa-market-grid">
          {entries.map((item) => (
            <ProviderTile key={item.id} entry={item} onAdd={() => setWizard((current) => chooseProvider(current, item.id))} />
          ))}
        </div>
      )}

      {entries && entry && wizard.step === "identity" && (
        <IdentityStep
          entry={entry}
          keySaved={wizard.keySaved}
          onKeySaved={() => setWizard((current) => ({ ...current, keySaved: true }))}
          onBack={() => setWizard((current) => goToStep(current, prevStep("identity")))}
          onNext={() => setWizard((current) => goToStep(current, nextStep("identity")))}
          onDone={onClose}
          notify={notify}
        />
      )}

      {entries && entry && wizard.step === "config" && (
        <ConfigStep
          entry={entry}
          keySaved={wizard.keySaved}
          added={wizard.added}
          onAdded={() => void onAdded()}
          onBack={() => setWizard((current) => goToStep(current, prevStep("config")))}
          onDone={onClose}
        />
      )}
    </Modal>
  );
}

function ProviderTile({ entry, onAdd }: { entry: ProviderEntry; onAdd: () => void }) {
  const view = providerTileView(entry);
  return (
    <article className="fa-market-card">
      <div className="fa-market-card-head">
        <h3 className="fa-card-title">{view.label}</h3>
        {entry.added && <Badge tone="ok">Added</Badge>}
      </div>
      <p className="fa-small-note">{view.note}</p>
      {view.signupUrl && (
        <p className="fa-small-note">
          <a href={view.signupUrl} target="_blank" rel="noopener noreferrer">
            Sign-up page for {view.label} (opens in a new tab)
          </a>
        </p>
      )}
      {view.action === "hand-only" ? (
        <p className="fa-small-note">{HAND_ONLY_NOTE}</p>
      ) : (
        <div className="fa-form-actions">
          <button type="button" className="fa-button fa-button-primary fa-button-sm" aria-label={`Add ${view.label}`} onClick={onAdd}>
            Add
          </button>
        </div>
      )}
    </article>
  );
}
