import type { SessionDetail } from "../types.ts";
import type { Artifact, BootstrapState } from "@faraday/protocol";
import { Badge, EmptyState, fmtTime, statusLabel, statusTone } from "../ui.tsx";

// Per-session views shared by the session Inspector (WorkPage) and the right utility panel.
// The panel shows them when the Inspector column is hidden, so they stay reachable at every width.

function str(data: Record<string, unknown>, key: string): string {
  return typeof data[key] === "string" ? String(data[key]) : "";
}

export function ArtifactBody({ artifact }: { artifact: Artifact }) {
  return (
    <details className="fa-artifact-card">
      <summary>
        <Badge tone="neutral">{artifact.kind}</Badge>
        <strong>{artifact.title}</strong>
        <span className="fa-muted fa-small">{fmtTime(artifact.createdAt)}</span>
      </summary>
      <pre className="fa-preview">{artifact.body}</pre>
    </details>
  );
}

export function ChecksView({ detail }: { detail: SessionDetail }) {
  if (detail.checks.length === 0) return <EmptyState icon="check" title="No checks yet" text="Commands and tests run by the agent show their real output here." />;
  return (
    <>
      {detail.checks.map((check) => (
        <div className={`fa-check-card ${check.passed ? "is-ok" : "is-bad"}`} key={check.id}>
          <div className="fa-check-head">
            <Badge tone={check.passed ? "ok" : "bad"}>{check.passed ? "passed" : "failed"}</Badge>
            <strong>{check.name}</strong>
            <span className="fa-muted">{check.durationMs} ms</span>
          </div>
          <code className="fa-inline-code">{check.command}</code>
          {check.output && <pre className="fa-preview">{check.output}</pre>}
        </div>
      ))}
    </>
  );
}

export function PlanView({ detail }: { detail: SessionDetail }) {
  const plans = detail.artifacts.filter((a) => a.kind === "plan");
  const latestPlan = [...detail.events].reverse().find((e) => e.type === "plan.updated");
  const planItems = Array.isArray(latestPlan?.data.items) ? (latestPlan?.data.items as string[]) : [];
  if (planItems.length === 0 && plans.length === 0) return <EmptyState icon="work" title="No plan yet" text="Plan mode writes a plan without editing files." />;
  return (
    <>
      {planItems.length > 0 && (
        <div className="fa-plan-artifact">
          <span className="fa-eyebrow">Live checklist</span>
          {planItems.map((item, i) => (
            <div className="fa-plan-line" key={i}>
              <span className="fa-plan-dot" /> {item}
            </div>
          ))}
        </div>
      )}
      {plans.map((p) => (
        <ArtifactBody key={p.id} artifact={p} />
      ))}
    </>
  );
}

export function ArtifactsView({ detail }: { detail: SessionDetail }) {
  if (detail.artifacts.length === 0) return <EmptyState icon="library" title="No artifacts yet" text="Reports, plans, diffs and documents created in this session are collected here." />;
  return (
    <>
      {detail.artifacts.map((a) => (
        <ArtifactBody key={a.id} artifact={a} />
      ))}
    </>
  );
}

export function ApprovalHistory({ detail, state }: { detail: SessionDetail; state: BootstrapState }) {
  const latestApprovals = state.approvals.filter((a) => a.sessionId === detail.session.id).slice(0, 3);
  if (latestApprovals.length === 0) return null;
  return (
    <div className="fa-inspector-sub">
      <span className="fa-eyebrow">Approval history</span>
      {latestApprovals.map((a) => (
        <div key={a.id} className="fa-mini-row">
          <span>{a.action.summary}</span>
          <Badge tone={statusTone(a.status)}>{statusLabel(a.status)}</Badge>
        </div>
      ))}
    </div>
  );
}

export function RouteBlock({ detail }: { detail: SessionDetail }) {
  const routeNote = [...detail.events].reverse().find((e) => e.type === "note" && e.data.kind === "route");
  return (
    <div className="fa-context-block">
      <span className="fa-eyebrow">Route</span>
      {routeNote ? (
        <div className="fa-kv-list">
          <div><span className="fa-kv-label">Chosen</span><span>{str(routeNote.data, "model")}</span></div>
          <div><span className="fa-kv-label">Kind</span><Badge tone={routeNote.data.private ? "info" : "neutral"}>{str(routeNote.data, "modelKind")}</Badge></div>
          <div><span className="fa-kv-label">Route</span><span>{str(routeNote.data, "route")}</span></div>
          <div><span className="fa-kv-label">Why</span><span>{str(routeNote.data, "reason")}</span></div>
        </div>
      ) : (
        <p className="fa-muted">No run yet.</p>
      )}
    </div>
  );
}
