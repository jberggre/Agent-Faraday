// Steps 2 and 3 of the add-provider wizard. Thin: the rules live in addProviderModel.ts.
import { useState } from "react";
import type { NotifyFn } from "./types.ts";
import { Button } from "./ui.tsx";
import { WrappedWindowPanel } from "./WrappedWindow.tsx";
import {
  OPENROUTER_OAUTH_ROUTE_EXISTS,
  canAddProvider,
  endsAfterIdentity,
  identityKind,
  identityStatus,
  needsAccountId,
  oauthSignInState,
  testOutcome,
  validateAccountId,
  validateKey,
  validateModel,
  type TestOutcome,
} from "./addProviderModel.ts";
import { addProvider, saveProviderKey, startOpenRouterSignIn, testProvider, type ProviderEntry } from "./providerApi.ts";

/** Step 2. The key field is write-only: it clears after a save and the page only says "Key saved". */
export function IdentityStep({
  entry,
  keySaved,
  onKeySaved,
  onBack,
  onNext,
  onDone,
  notify,
}: {
  entry: ProviderEntry;
  keySaved: boolean;
  onKeySaved: () => void;
  onBack: () => void;
  onNext: () => void;
  onDone?: () => void;
  notify: NotifyFn;
}) {
  const kind = identityKind(entry);
  const endsHere = endsAfterIdentity(entry);
  const oauth = oauthSignInState(OPENROUTER_OAUTH_ROUTE_EXISTS);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [windowOpen, setWindowOpen] = useState(false);
  const saved = keySaved || entry.hasSecret;

  const saveKey = async () => {
    const problem = validateKey(draft);
    if (problem) {
      setError(problem);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await saveProviderKey(entry.id, draft.trim());
      setDraft("");
      onKeySaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the key.");
    } finally {
      setBusy(false);
    }
  };

  const startSignIn = async () => {
    try {
      const res = await startOpenRouterSignIn();
      if (res.url) window.open(res.url, "_blank", "noopener,noreferrer");
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  };

  return (
    <div className="fa-stack-sm">
      <h3 className="fa-card-title">Identity for {entry.label}</h3>

      {kind === "cli" && (
        <>
          <p className="fa-small-note">Sign in inside the window that opens, then come back here and continue.</p>
          <div className="fa-form-actions">
            <Button variant="primary" size="sm" onClick={() => setWindowOpen(true)}>
              Open sign-in window
            </Button>
          </div>
          {windowOpen && <WrappedWindowPanel connectorId={entry.id} name={entry.label} onClose={() => setWindowOpen(false)} notify={notify} />}
        </>
      )}

      {(kind === "key" || kind === "oauth") && (
        <>
          <p className="fa-small-note">{entry.keyHelp}</p>
          {kind === "oauth" && (
            <div className="fa-stack-sm">
              <div className="fa-form-actions">
                <Button size="sm" disabled={!oauth.enabled} onClick={() => void startSignIn()}>
                  Sign in with OpenRouter
                </Button>
              </div>
              <p className="fa-small-note">{oauth.note}</p>
            </div>
          )}
          <form
            className="fa-stack-sm"
            onSubmit={(event) => {
              event.preventDefault();
              void saveKey();
            }}
          >
            <label className="fa-field">
              <span>API key</span>
              <input
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                aria-invalid={error ? true : undefined}
              />
            </label>
            <div className="fa-form-actions">
              <Button type="submit" variant="primary" size="sm" disabled={busy}>
                {busy ? "Saving..." : "Save key"}
              </Button>
            </div>
          </form>
          <p className="fa-small-note" role="status">
            {identityStatus({ hasSecret: entry.hasSecret, keySaved })}
          </p>
          {error && <p className="fa-form-error" role="alert">{error}</p>}
        </>
      )}

      <div className="fa-form-actions">
        <Button size="sm" onClick={onBack}>
          Back
        </Button>
        {endsHere ? (
          <Button variant="primary" size="sm" onClick={onDone ?? onNext}>
            Done
          </Button>
        ) : (
          <Button variant="primary" size="sm" disabled={kind === "key" || kind === "oauth" ? !saved : false} onClick={onNext}>
            Continue
          </Button>
        )}
      </div>
    </div>
  );
}

/** Step 3. Add first, then Test: the daemon's test route only works for a provider already added. */
export function ConfigStep({
  entry,
  keySaved,
  added,
  onAdded,
  onBack,
  onDone,
}: {
  entry: ProviderEntry;
  keySaved: boolean;
  added: boolean;
  onAdded: () => void;
  onBack: () => void;
  onDone: () => void;
}) {
  const [model, setModel] = useState(entry.defaultModel);
  const [accountId, setAccountId] = useState("");
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<TestOutcome | null>(null);
  const isAdded = added || entry.added;
  const requiresAccountId = needsAccountId(entry);
  const allowed = canAddProvider(entry, keySaved || entry.hasSecret);

  const addNow = async () => {
    const modelProblem = validateModel(model);
    if (modelProblem) {
      setError(modelProblem);
      return;
    }
    const accountProblem = validateAccountId(entry, accountId);
    if (accountProblem) {
      setError(accountProblem);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await addProvider(entry.id, model.trim(), requiresAccountId ? accountId.trim() : undefined);
      onAdded();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add the provider.");
    } finally {
      setBusy(false);
    }
  };

  const runTest = async () => {
    setTesting(true);
    setResult(null);
    try {
      setResult(testOutcome(await testProvider(entry.id)));
    } catch {
      setResult({ tone: "bad", message: "Could not run the test. Try again." });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="fa-stack-sm">
      <h3 className="fa-card-title">Choose a model for {entry.label}</h3>
      <label className="fa-field">
        <span>Model</span>
        <input
          type="text"
          autoComplete="off"
          spellCheck={false}
          value={model}
          onChange={(event) => setModel(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby="model-help"
        />
      </label>
      <p className="fa-small-note" id="model-help">
        {entry.defaultModel ? "Faraday filled in a suggested model. Change it if you want another." : "Type the model name from the provider's page."}
      </p>
      {requiresAccountId && (
        <>
          <label className="fa-field">
            <span>Account ID</span>
            <input
              type="text"
              autoComplete="off"
              spellCheck={false}
              value={accountId}
              onChange={(event) => setAccountId(event.target.value)}
              aria-invalid={error ? true : undefined}
              aria-describedby="account-id-help"
            />
          </label>
          <p className="fa-small-note" id="account-id-help">
            Enter your account ID from the provider's dashboard.
          </p>
        </>
      )}
      {error && <p className="fa-form-error" role="alert">{error}</p>}

      <div className="fa-form-actions">
        <Button variant="primary" size="sm" disabled={busy || isAdded || !allowed} onClick={() => void addNow()}>
          {isAdded ? "Added" : busy ? "Adding..." : "Add provider"}
        </Button>
        <Button size="sm" disabled={!isAdded || testing} onClick={() => void runTest()}>
          {testing ? "Testing..." : "Test"}
        </Button>
      </div>
      {result && (
        <p className={result.tone === "ok" ? "fa-small-note" : "fa-form-error"} role="status">
          {result.message}
        </p>
      )}

      <div className="fa-form-actions">
        <Button size="sm" onClick={onBack}>
          Back
        </Button>
        <Button size="sm" onClick={onDone}>
          Done
        </Button>
      </div>
    </div>
  );
}
