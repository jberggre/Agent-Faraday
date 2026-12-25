import { useState } from "react";
import type { ConnectionInstallPlan, ConnectionView } from "@faraday/protocol";
import { checkConnection, installPlan, CONNECTION_STATE_LABEL } from "../connections.ts";
import { WrappedWindowPanel } from "../WrappedWindow.tsx";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, EmptyState, Modal, fmtDateTime } from "../ui.tsx";

function stateTone(state: ConnectionView["state"]): "ok" | "warn" | "neutral" {
  if (state === "connected") return "ok";
  if (state === "needs_login") return "warn";
  return "neutral";
}

/** Result of the last check, shown under the card. */
type CheckNote = { ok: boolean; message: string };

export function ConnectionCard({
  view,
  onChanged,
  notify,
}: {
  view: ConnectionView;
  onChanged: () => Promise<void>;
  notify: NotifyFn;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<CheckNote | null>(null);
  const [plan, setPlan] = useState<ConnectionInstallPlan | null>(null);
  const [copied, setCopied] = useState(false);
  const [windowOpen, setWindowOpen] = useState(false);

  const runCheck = async () => {
    setBusy(true);
    try {
      const result = await checkConnection(view.id);
      setNote({ ok: result.ok, message: result.message });
      await onChanged();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(false);
    }
  };

  const openInstall = async () => {
    setBusy(true);
    try {
      setPlan(await installPlan(view.id));
      setCopied(false);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(false);
    }
  };

  const copyCommand = async () => {
    if (!plan?.command) return;
    try {
      await navigator.clipboard.writeText(plan.command);
      setCopied(true);
    } catch {
      notify("Copy did not work here. Select the command and copy it by hand.", "error");
    }
  };

  const isWindow = view.kind === "wrapped-window";
  const showInstall = view.state === "not_installed" && view.canInstall;
  const showSteps = !showInstall && view.state !== "connected" && view.loginSteps.length > 0;
  const showCheck = view.canCheck;

  return (
    <article className="fa-market-card">
      <header className="fa-market-card-head">
        <div className="fa-row-main">
          <strong>{view.name}</strong>
          <span className="fa-muted fa-small">{view.summary}</span>
        </div>
        {view.route === "best-results" && <Badge tone="gold">Best results</Badge>}
      </header>

      <div className="fa-chip-row">
        <Badge tone={stateTone(view.state)}>{CONNECTION_STATE_LABEL[view.state]}</Badge>
        {view.provedAt && view.state === "connected" && <span className="fa-small-note">Checked {fmtDateTime(view.provedAt)}</span>}
      </div>

      <p className="fa-small-note">{view.nextStep}</p>
      {view.blockedReason && <p className="fa-small-note">{view.blockedReason}</p>}

      {view.userOperatedOnly && !isWindow && <p className="fa-small-note">You run this one by hand in a terminal. Faraday does not install or check it.</p>}

      {showSteps && (
        <ol className="fa-market-steps">
          {view.loginSteps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      )}

      <div className="fa-form-actions">
        {isWindow && (
          <Button variant="primary" size="sm" onClick={() => setWindowOpen(true)}>
            Open window
          </Button>
        )}
        {showInstall && (
          <Button variant="primary" size="sm" onClick={() => void openInstall()} disabled={busy}>
            Install
          </Button>
        )}
        {!showInstall && showCheck && (
          <Button variant={view.state === "connected" ? "ghost" : "primary"} size="sm" onClick={() => void runCheck()} disabled={busy}>
            {busy ? "Checking..." : "Test again"}
          </Button>
        )}
      </div>

      {note && <p className="fa-small-note">{note.ok ? "Check passed." : note.message}</p>}

      {windowOpen && <WrappedWindowPanel connectorId={view.id} name={view.name} onClose={() => setWindowOpen(false)} notify={notify} />}

      {plan && (
        <Modal title={`Install ${view.name}`} onClose={() => setPlan(null)}>
          <p>Faraday shows this command and does not run it. Copy it and run it in your own terminal, then come back and check.</p>
          {plan.command ? (
            <pre className="fa-command-box"><code>{plan.command}</code></pre>
          ) : (
            <p className="fa-small-note">There is no verified install command for this tool. Install it from its own page.</p>
          )}
          {plan.note && <p className="fa-small-note">{plan.note}</p>}
          {plan.loginSteps.length > 0 && (
            <>
              <p className="fa-small-note">Then sign in:</p>
              <ol className="fa-market-steps">
                {plan.loginSteps.map((step) => (
                  <li key={step}>{step}</li>
                ))}
              </ol>
            </>
          )}
          <div className="fa-form-actions">
            {plan.command && (
              <Button variant="primary" size="sm" onClick={() => void copyCommand()}>
                {copied ? "Copied" : "Copy command"}
              </Button>
            )}
            <Button variant="ghost" size="sm" onClick={() => setPlan(null)}>
              Close
            </Button>
          </div>
        </Modal>
      )}
    </article>
  );
}

export function ConnectedList({
  items,
  onChanged,
  onAddMore,
  notify,
}: {
  items: ConnectionView[];
  onChanged: () => Promise<void>;
  onAddMore: () => void;
  notify: NotifyFn;
}) {
  if (items.length === 0) {
    return (
      <EmptyState
        icon="connect"
        title="Nothing is connected yet"
        text="A tool counts as connected once it is installed, signed in, and its check passes. Open the Marketplace to add one."
        action={<Button variant="primary" size="sm" onClick={onAddMore}>Open Marketplace</Button>}
      />
    );
  }
  return (
    <div className="fa-market-grid">
      {items.map((view) => (
        <ConnectionCard key={view.id} view={view} onChanged={onChanged} notify={notify} />
      ))}
    </div>
  );
}

export function MarketplaceGrid({
  items,
  onChanged,
  notify,
}: {
  items: ConnectionView[];
  onChanged: () => Promise<void>;
  notify: NotifyFn;
}) {
  if (items.length === 0) {
    return <EmptyState icon="spark" title="Nothing else to add" text="Claude Code and Antigravity are set up above. Other tools show here once they are installed." />;
  }
  return (
    <div className="fa-market-grid">
      {items.map((view) => (
        <ConnectionCard key={view.id} view={view} onChanged={onChanged} notify={notify} />
      ))}
    </div>
  );
}
