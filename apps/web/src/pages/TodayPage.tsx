import type { BootstrapState } from "@faraday/protocol";
import { answeringWith } from "../helperState.ts";
import type { NotifyFn, Page } from "../types.ts";
import { ApprovalCard } from "../ApprovalCard.tsx";
import { Badge, Button, Card, EmptyState, Icon, SectionHeader, fmtDateTime, timeAgo } from "../ui.tsx";
import { apiPost, apiPut } from "../api.ts";
import { NebulaMark } from "../NebulaMark.tsx";
import { hasResults, useSetup } from "../setup/useSetup.ts";
import { isConnectedHelper } from "../connections.ts";
import { SuggestionsCard } from "../SuggestionsCard.tsx";

export function TodayPage({
  state,
  refresh,
  notify,
  openSession,
  navigate,
  openLive,
  openWizard,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  openSession: (id: string) => void;
  navigate: (page: Page) => void;
  openLive: () => void;
  openWizard?: () => void;
}) {
  const pending = state.approvals.filter((a) => a.status === "pending");
  const activeRuns = state.runs.filter((r) => !["done", "failed", "cancelled"].includes(r.status));
  const drafts = state.outbox.filter((d) => d.status === "draft");
  const todayStart = Math.floor(new Date(new Date().getFullYear(), new Date().getMonth(), new Date().getDate()).getTime() / 1000);
  const todayMetrics = state.metrics.filter((m) => m.at >= todayStart);
  const todaySpend = todayMetrics.reduce((sum, m) => sum + m.costUsd, 0);
  const modelCalls = todayMetrics.filter((m) => m.kind === "model_call").length;
  const recentSessions = state.sessions.slice(0, 6);
  const setup = useSetup();
  // Existing users who never tested their models get a card here. It goes away when dismissed.
  const showModelsCard = setup.state !== null && !setup.state.firstRun && !setup.state.dismissed && !hasResults(setup.state);

  const dismissModelsCard = async () => {
    try {
      await apiPost("/setup/dismiss");
      await setup.load();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const answerPrivacyNotice = async () => {
    try {
      await apiPut("/privacy", { checks: true });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  return (
    <div className="fa-page">
      <SectionHeader
        eyebrow="Command center"
        title="Today"
        text="What needs you, what is running, and what this machine can do right now."
        actions={
          <>
            <Button variant="subtle" size="sm" onClick={() => void refresh()}>
              <Icon name="refresh" size={15} /> Refresh
            </Button>
            <Button variant="primary" size="sm" onClick={() => navigate("work")}>
              Open Work <Icon name="arrow" size={15} />
            </Button>
          </>
        }
      />

      {state.config.privacy.notice && (
        <Card title={state.config.privacy.damaged ? "Settings file damaged" : "Privacy checks"} subtitle={state.config.privacy.notice}>
          <div className="fa-setup-today-actions">
            <Button variant="primary" size="sm" onClick={() => void answerPrivacyNotice()}>
              {state.config.privacy.damaged ? "Carry on with these settings" : "OK, keep them on"}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => navigate("control")}>
              Open Settings
            </Button>
          </div>
        </Card>
      )}

      {showModelsCard && (
        <Card title="Test your models" subtitle="Find out which local models work well on this computer and what each one is good for. It takes a few minutes.">
          <div className="fa-setup-today-actions">
            <Button variant="primary" size="sm" onClick={() => openWizard?.()}>
              Start setup
            </Button>
            <Button variant="ghost" size="sm" onClick={() => void dismissModelsCard()}>
              Not now
            </Button>
          </div>
        </Card>
      )}

      <div className="fa-today-grid">
        <div className="fa-today-main">
          <SuggestionsCard notify={notify} />
          <Card
            title={
              <span className="fa-title-with-count">
                Waiting for you {pending.length > 0 && <span className="fa-count">{pending.length}</span>}
              </span>
            }
            subtitle="Approvals wait for your decision. Nothing moves without you."
          >
            {pending.length === 0 ? (
              <EmptyState icon="check" title="Nothing is waiting" text="No approvals are pending. Drafts in the outbox still need you before they can be sent." />
            ) : (
              <div className="fa-stack">
                {pending.slice(0, 4).map((approval) => (
                  <ApprovalCard key={approval.id} approvalId={approval.id} state={state} refresh={refresh} notify={notify} />
                ))}
              </div>
            )}
            {pending.length === 0 && drafts.length > 0 && (
              <div className="fa-inline-note">
                <Icon name="mail" size={16} /> {drafts.length} mail draft(s) are waiting in Automate. Only you can press Send.
                <Button variant="subtle" size="sm" onClick={() => navigate("automate")}>
                  Open Automate
                </Button>
              </div>
            )}
          </Card>

          <Card
            title="Live now"
            subtitle="Agents working on this machine or waiting for your answer."
            actions={
              <Badge tone={activeRuns.length > 0 ? "warn" : "neutral"}>
                {activeRuns.length > 0 ? `${activeRuns.length} active` : "idle"}
              </Badge>
            }
          >
            {activeRuns.length === 0 ? (
              <EmptyState
                icon="work"
                title="No agent is running"
                text="Start a turn in Work. The built-in Demo model can fix the sample test project with no key or network."
                action={
                  <Button variant="primary" size="sm" onClick={() => navigate("work")}>
                    Start in Work
                  </Button>
                }
              />
            ) : (
              <div className="fa-list">
                {activeRuns.slice(0, 5).map((run) => {
                  const session = state.sessions.find((s) => s.id === run.sessionId);
                  const workspace = state.workspaces.find((w) => w.id === run.workspaceId);
                  return (
                    <button type="button" key={run.id} className="fa-row-button" onClick={() => openSession(run.sessionId)}>
                      <span className="fa-live-dot" />
                      <span className="fa-row-main">
                        <strong>{session?.title ?? run.prompt.slice(0, 60)}</strong>
                        <span className="fa-muted">
                          {workspace?.name ?? "Workspace"} · {run.mode} · {run.model} · started {timeAgo(run.startedAt)}
                        </span>
                      </span>
                      <Badge tone="warn">{run.status.replace("_", " ")}</Badge>
                    </button>
                  );
                })}
              </div>
            )}
          </Card>

          <Card title="Continue" subtitle="Pick up a recent session.">
            {recentSessions.length === 0 ? (
              <EmptyState icon="work" title="No sessions yet" text="Your conversations, runs, approvals and records will appear here." />
            ) : (
              <div className="fa-list">
                {recentSessions.map((session) => {
                  const workspace = state.workspaces.find((w) => w.id === session.workspaceId);
                  const isActive = activeRuns.some((r) => r.sessionId === session.id);
                  return (
                    <button type="button" key={session.id} className="fa-row-button" onClick={() => openSession(session.id)}>
                      {isActive && <span className="fa-live-dot" />}
                      <span className="fa-row-main">
                        <strong>{session.title}</strong>
                        <span className="fa-muted">
                          {workspace?.name ?? "Workspace"} · {session.lastMessage ?? "No messages yet"}
                        </span>
                      </span>
                      <span className="fa-muted fa-nowrap">{timeAgo(session.updatedAt)}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </Card>
        </div>

        <div className="fa-today-side">
          <Card title="Brief" subtitle={`Generated ${fmtDateTime(state.brief.generatedAt)} from real local state.`}>
            <div className="fa-stack-sm">
              {state.brief.lines.map((line) => (
                <div key={line.label} className="fa-brief-line">
                  <span className="fa-brief-label">{line.label}</span>
                  <p>{line.text}</p>
                </div>
              ))}
            </div>
          </Card>

          <Card title="This machine" subtitle="Honest status from the live checks.">
            <div className="fa-kv-list">
              <div>
                <span className="fa-kv-label">Sandbox</span>
                <Badge tone={state.server.sandbox.proven ? "ok" : "warn"}>{state.server.sandbox.backend}</Badge>
              </div>
              <div>
                <span className="fa-kv-label">Sandbox check</span>
                <span>{state.server.sandbox.proven ? "Verified here" : "Not verified"}</span>
              </div>
              <div>
                <span className="fa-kv-label">Today</span>
                <span>
                  {modelCalls} model call(s) · ${todaySpend.toFixed(2)}
                </span>
              </div>
              <div>
                <span className="fa-kv-label">Answers with</span>
                <span>{answeringWith(state.routes)}</span>
              </div>
              <div>
                <span className="fa-kv-label">Connected helpers</span>
                <span>{state.helpers.filter(isConnectedHelper).length} connected</span>
              </div>
              <div>
                <span className="fa-kv-label">Data folder</span>
                <code className="fa-inline-code">{state.server.dataDir}</code>
              </div>
            </div>
            <p className="fa-small-note">{state.server.sandbox.detail}</p>
          </Card>

          <Card title="Presence" subtitle="Nebula follows real run events.">
            <div className="fa-presence-promo">
              <NebulaMark
                width={56}
                height={19}
                fontPx={5.5}
                mood={state.live.status}
                persona={state.preferences.companion}
                reducedMotion={state.preferences.reducedMotion}
                label={`Presence: ${state.live.status}`}
                className="fa-presence-nebula"
              />
              <div>
                <strong>{state.preferences.companion === "sparky" ? "Sparky" : state.preferences.companion === "vesper" ? "Vesper" : "Nebula"} is {state.live.status}</strong>
                <p className="fa-muted">{state.live.activeRuns} active run(s). Voice add-ons are not installed; captions are ready.</p>
              </div>
            </div>
            <Button variant="subtle" size="sm" onClick={openLive}>
              <Icon name="live" size={15} /> Open Live view
            </Button>
          </Card>
        </div>
      </div>
    </div>
  );
}
