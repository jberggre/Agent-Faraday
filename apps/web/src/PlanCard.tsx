// The plan card: the steps of a plan, with approve, change, remove and cancel while it waits for approval.
// All words come from planCardModel.ts. SessionPlanCard is the only mount; it shows nothing unless a plan exists for the session.
import { useEffect, useState } from "react";
import type { RoutedPlan } from "@faraday/protocol";
import { approvePlan, editPlanStep, forgetPlanForSession, loadPlan, planIdForSession, recoverPlanIdForSession, rejectPlan, removePlanStep, type PlanView } from "./planApi.ts";
import { planCardView, plansOffNote, providerOptions, shouldPollPlan, type LastRunShape, type PlanStepLine } from "./planCardModel.ts";
import type { NotifyFn } from "./types.ts";
import { Badge, Button, statusTone } from "./ui.tsx";

export interface PlanCardProps {
  plan: RoutedPlan;
  lastRun?: LastRunShape;
  busy?: boolean;
  onApprove: () => void;
  onReject: () => void;
  onRemove: (stepId: string) => void;
  onEdit: (stepId: string, change: { provider: string; model: string }) => void;
}

function StepEditor({
  line,
  current,
  onSave,
  onCancel,
}: {
  line: PlanStepLine;
  current: { provider: string; model: string };
  onSave: (change: { provider: string; model: string }) => void;
  onCancel: () => void;
}) {
  const [provider, setProvider] = useState(current.provider);
  const [model, setModel] = useState(current.model);
  const label = `Step ${line.number}`;
  return (
    <form
      className="fa-plan-editor"
      onSubmit={(event) => {
        event.preventDefault();
        if (provider.trim() && model.trim()) onSave({ provider: provider.trim(), model: model.trim() });
      }}
    >
      <label>
        Provider for {label}
        <select value={provider} onChange={(event) => setProvider(event.target.value)} aria-label={`Provider for ${label}`}>
          {providerOptions(current.provider).map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Model for {label}
        <input value={model} onChange={(event) => setModel(event.target.value)} />
      </label>
      <div className="fa-plan-actions">
        <Button type="submit" variant="primary" size="sm" disabled={!provider.trim() || !model.trim()}>
          Save change
        </Button>
        <Button variant="ghost" size="sm" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export function PlanCard({ plan, lastRun, busy = false, onApprove, onReject, onRemove, onEdit }: PlanCardProps) {
  const view = planCardView(plan, lastRun);
  const [editing, setEditing] = useState<string | null>(null);
  const [dismissedOfferFor, setDismissedOfferFor] = useState<string | null>(null);
  const { buttons } = view;
  return (
    <section className="fa-plan" aria-label="Plan for this task">
      <div className="fa-plan-head">
        <strong>{view.task}</strong>
        <Badge tone={statusTone(plan.state)}>{view.stateLabel}</Badge>
      </div>
      {view.banner && (
        <p className="fa-plan-banner" role="note">
          {view.banner}
        </p>
      )}
      {view.droppedVerify && <p className="fa-plan-note">{view.droppedVerify}</p>}
      <ol className="fa-plan-steps">
        {view.lines.map((line) => (
          <li key={line.id} className="fa-plan-step">
            <div className="fa-plan-step-title">
              <span>
                {line.number}. {line.title}
              </span>
              <Badge tone="neutral">{line.kindLabel}</Badge>
            </div>
            <p className="fa-small-note">Model: {line.providerModel}</p>
            <p className="fa-small-note">{line.reason}</p>
            <p className="fa-small-note">Time: {line.estimate}</p>
            {line.gui && (
              <ul className="fa-plan-gui">
                {line.gui.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            )}
            {(buttons.edit || buttons.remove) && (
              <div className="fa-plan-actions">
                {buttons.edit && (
                  <button
                    type="button"
                    className="fa-button fa-button-subtle fa-button-sm"
                    aria-label={`Change the model for step ${line.number}: ${line.title}`}
                    disabled={busy}
                    onClick={() => setEditing(line.id)}
                  >
                    Change model
                  </button>
                )}
                {buttons.remove && plan.steps.length > 1 && (
                  <button
                    type="button"
                    className="fa-button fa-button-ghost fa-button-sm"
                    aria-label={`Remove step ${line.number}: ${line.title}`}
                    disabled={busy}
                    onClick={() => onRemove(line.id)}
                  >
                    Remove step
                  </button>
                )}
              </div>
            )}
            {editing === line.id && (
              <StepEditor
                line={line}
                current={{
                  provider: plan.steps.find((s) => s.id === line.id)?.provider ?? "",
                  model: plan.steps.find((s) => s.id === line.id)?.model ?? "",
                }}
                onCancel={() => setEditing(null)}
                onSave={(change) => {
                  setEditing(null);
                  onEdit(line.id, change);
                }}
              />
            )}
          </li>
        ))}
      </ol>
      {(buttons.approve || buttons.reject) && (
        <div className="fa-plan-actions">
          {buttons.approve && (
            <Button variant="primary" size="sm" disabled={busy} onClick={onApprove}>
              Approve and run
            </Button>
          )}
          {buttons.reject && (
            <Button variant="ghost" size="sm" disabled={busy} onClick={onReject}>
              Cancel plan
            </Button>
          )}
        </div>
      )}
      {view.lastRun && <p className="fa-small-note">{view.lastRun}</p>}
      {view.offer && dismissedOfferFor !== plan.id && (
        <div className="fa-plan-banner" role="note" aria-label={view.offer.title}>
          <strong>{view.offer.title}</strong>
          <p className="fa-small-note">{view.offer.body}</p>
          {view.offer.actions.length > 0 && (
            <p className="fa-small-note">Options: {view.offer.actions.join(" · ")}</p>
          )}
          <p className="fa-small-note">
            {plan.state === "failed"
              ? "Create a new plan set to This computer only, or wait for reset."
              : "Edit a step to switch to This computer (local) or wait for reset."}
          </p>
          <div className="fa-plan-actions">
            <Button variant="ghost" size="sm" onClick={() => setDismissedOfferFor(plan.id)}>
              Dismiss
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

/** Shows the plan made for this session, if there is one. Otherwise renders nothing. */
export function SessionPlanCard({
  sessionId,
  notify,
  planId: planIdProp,
}: {
  sessionId: string;
  notify: NotifyFn;
  planId?: string | null;
}) {
  const [recoveredPlanId, setRecoveredPlanId] = useState<string | null>(() => planIdProp ?? planIdForSession(sessionId) ?? null);
  const planId = planIdProp ?? recoveredPlanId;
  const [view, setView] = useState<PlanView | null>(null);
  const [plansOff, setPlansOff] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (planIdProp !== undefined && planIdProp !== null) {
      setRecoveredPlanId(planIdProp);
      return;
    }
    setRecoveredPlanId(planIdForSession(sessionId) ?? null);
    let alive = true;
    void recoverPlanIdForSession(sessionId).then((id) => {
      if (alive && id) setRecoveredPlanId(id);
    });
    return () => {
      alive = false;
    };
  }, [sessionId, planIdProp]);

  useEffect(() => {
    setView(null);
    setPlansOff(null);
    if (!planId) return;
    let alive = true;
    loadPlan(planId)
      .then((next) => alive && setView(next))
      .catch((error: unknown) => {
        const message = error instanceof Error ? error.message : String(error);
        if (/404|not found|no plan/i.test(message)) {
          forgetPlanForSession(sessionId);
          if (alive) setRecoveredPlanId(null);
          return;
        }
        const off = plansOffNote(message);
        if (alive && off) setPlansOff(off);
        else if (alive) notify(message, "error");
      });
    return () => {
      alive = false;
    };
  }, [planId]);

  const planState = view?.plan.state;

  useEffect(() => {
    if (!planId || !planState || !shouldPollPlan(planState)) return;
    let alive = true;
    const timer = setInterval(() => {
      loadPlan(planId)
        .then((next) => alive && setView(next))
        .catch(() => {
          // Keep current view on transient poll error; next tick retries.
        });
    }, 2000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [planId, planState]);

  if (!planId) return null;
  if (plansOff) return <p className="fa-small-note">{plansOff}</p>;
  if (!view) return null;

  const run = async (action: () => Promise<RoutedPlan>) => {
    setBusy(true);
    try {
      const plan = await action();
      setView({ plan });
      const fresh = await loadPlan(plan.id);
      setView(fresh);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <PlanCard
      plan={view.plan}
      lastRun={view.lastRun}
      busy={busy}
      onApprove={() => void run(() => approvePlan(view.plan.id))}
      onReject={() => void run(() => rejectPlan(view.plan.id))}
      onRemove={(stepId) => void run(() => removePlanStep(view.plan.id, stepId))}
      onEdit={(stepId, change) => void run(() => editPlanStep(view.plan.id, stepId, change))}
    />
  );
}
