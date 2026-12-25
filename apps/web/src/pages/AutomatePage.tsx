import { useEffect, useState } from "react";
import type { AccessMode, BootstrapState, JobSchedule, RunMode } from "@faraday/protocol";
import { RUN_MODES } from "@faraday/protocol";
import { apiDelete, apiGet, apiPatch, apiPost } from "../api.ts";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, Card, EmptyState, Icon, SectionHeader, Toggle, fmtDateTime, fmtSchedule, statusLabel, timeAgo } from "../ui.tsx";
import { RunnersPanel } from "../HarnessPanels.tsx";

type ScheduleKind = "every" | "hourly" | "daily";

export function AutomatePage({
  state,
  refresh,
  notify,
  openSession,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  openSession: (id: string) => void;
}) {
  const [goals, setGoals] = useState<{ path: string; exists: boolean; text: string } | null>(null);
  const [showJobForm, setShowJobForm] = useState(false);
  const [jobTitle, setJobTitle] = useState("");
  const [jobPrompt, setJobPrompt] = useState("");
  const [jobWorkspace, setJobWorkspace] = useState(state.workspaces[0]?.id ?? "");
  const [jobKind, setJobKind] = useState<ScheduleKind>("every");
  const [jobMinutes, setJobMinutes] = useState("60");
  const [jobTime, setJobTime] = useState("09:00");
  const [jobMode, setJobMode] = useState<RunMode>("plan");
  const [jobAccess, setJobAccess] = useState<AccessMode>("ask");
  const [draftTo, setDraftTo] = useState("");
  const [draftSubject, setDraftSubject] = useState("");
  const [draftBody, setDraftBody] = useState("");
  const [showDraftForm, setShowDraftForm] = useState(false);
  const [runningJob, setRunningJob] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);

  const loadGoals = () => {
    apiGet<{ path: string; exists: boolean; text: string }>("/goals")
      .then(setGoals)
      .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"));
  };
  useEffect(loadGoals, [notify]);

  const createJob = async () => {
    if (!jobTitle.trim() || !jobPrompt.trim()) return;
    let schedule: JobSchedule;
    if (jobKind === "hourly") schedule = { kind: "hourly" };
    else if (jobKind === "daily") schedule = { kind: "daily", time: jobTime };
    else schedule = { kind: "every", minutes: Math.max(1, Number(jobMinutes) || 60) };
    try {
      await apiPost("/jobs", {
        title: jobTitle.trim(),
        prompt: jobPrompt.trim(),
        workspaceId: jobWorkspace || undefined,
        schedule,
        access: jobAccess,
        route: "auto",
        mode: jobMode,
      });
      setJobTitle("");
      setJobPrompt("");
      setShowJobForm(false);
      await refresh();
      notify("Job created.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const jobAction = async (id: string, action: "toggle" | "run" | "delete", enabled?: boolean) => {
    try {
      if (action === "toggle") {
        await apiPatch(`/jobs/${id}`, { enabled });
        await refresh();
      } else if (action === "run") {
        setRunningJob(id);
        const handle = await apiPost<{ runId: string; sessionId: string }>(`/jobs/${id}/run`);
        notify("Job started. Opening the session.", "ok");
        openSession(handle.sessionId);
        await refresh();
      } else {
        await apiDelete(`/jobs/${id}`);
        await refresh();
        notify("Job deleted.", "ok");
      }
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setRunningJob(null);
    }
  };

  const toggleStop = async () => {
    setStopping(true);
    try {
      const result = await apiPost<{ stopped: boolean }>("/autonomy/stop", { stopped: !state.autonomy.stopped });
      await refresh();
      notify(result.stopped ? "STOP is on. Autonomous job starts are paused." : "STOP is off. Autonomous jobs can start again.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setStopping(false);
    }
  };

  const createDraft = async () => {
    if (!draftTo.trim()) return;
    try {
      await apiPost("/outbox", { to: draftTo.trim(), subject: draftSubject.trim(), body: draftBody.trim() });
      setDraftTo("");
      setDraftSubject("");
      setDraftBody("");
      setShowDraftForm(false);
      await refresh();
      notify("Draft saved. Faraday will never send it for you.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  return (
    <div className="fa-page">
      <SectionHeader
        eyebrow="Scheduled work and sends you approve"
        title="Automate"
        text="Jobs run while you are away and never approve sensitive actions on their own. Mail drafts stay on this computer; sending email is not available yet."
        actions={
          <Button variant="primary" size="sm" onClick={() => setShowJobForm((s) => !s)}>
            <Icon name="plus" size={14} /> New job
          </Button>
        }
      />

      <div className="fa-guardrail-strip">
        <div className={`fa-guardrail ${state.server.sandbox.proven ? "is-ok" : "is-warn"}`}>
          <Icon name="shield" size={16} />
          <div>
            <strong>Rules for jobs that run alone</strong>
            <span>Jobs that run alone use the safe sandbox, cannot approve sensitive actions, and stop at the spending limit.</span>
          </div>
        </div>
        <div className={`fa-guardrail ${state.autonomy.stopped ? "is-warn" : "is-ok"}`}>
          <Icon name={state.autonomy.stopped ? "alert" : "shield"} size={16} />
          <div>
            <strong>STOP switch {state.autonomy.stopped ? "on — autonomous jobs paused" : "off — autonomous jobs allowed"}</strong>
            <span>
              File: <code className="fa-inline-code">{state.autonomy.stopFile}</code>. Manual "Run now" still works; scheduled starts wait.
            </span>
            <div style={{ marginTop: 8 }}>
              <Button variant={state.autonomy.stopped ? "primary" : "subtle"} size="sm" onClick={() => void toggleStop()} disabled={stopping}>
                {stopping ? "Saving…" : state.autonomy.stopped ? "Resume autonomous jobs" : "Stop all jobs"}
              </Button>
            </div>
          </div>
        </div>
        <div className="fa-guardrail">
          <Icon name="mail" size={16} />
          <div>
            <strong>Outbox</strong>
            <span>{state.outbox.filter((d) => d.status === "draft").length} draft(s) waiting. Sending is not available yet: email sending is not set up.</span>
          </div>
        </div>
      </div>

      <RunnersPanel state={state} refresh={refresh} notify={notify} openSession={openSession} />

      {showJobForm && (
        <Card title="New job" subtitle="A job starts a fresh session in a workspace. Full access is never allowed for jobs.">
          <div className="fa-form-grid">
            <label className="fa-field">
              <span>Title</span>
              <input value={jobTitle} onChange={(e) => setJobTitle(e.target.value)} placeholder="Nightly review" />
            </label>
            <label className="fa-field">
              <span>Workspace</span>
              <select value={jobWorkspace} onChange={(e) => setJobWorkspace(e.target.value)}>
                <option value="">Any / none</option>
                {state.workspaces.map((ws) => (
                  <option key={ws.id} value={ws.id}>{ws.name}</option>
                ))}
              </select>
            </label>
            <label className="fa-field fa-field-wide">
              <span>Prompt</span>
              <textarea rows={3} value={jobPrompt} onChange={(e) => setJobPrompt(e.target.value)} placeholder="Review the repo for risks and write a short report. Do not edit files." />
            </label>
            <label className="fa-field">
              <span>Schedule</span>
              <select value={jobKind} onChange={(e) => setJobKind(e.target.value as ScheduleKind)}>
                <option value="every">Every N minutes</option>
                <option value="hourly">Every hour</option>
                <option value="daily">Daily at</option>
              </select>
            </label>
            {jobKind === "every" && (
              <label className="fa-field">
                <span>Minutes</span>
                <input type="number" min={1} value={jobMinutes} onChange={(e) => setJobMinutes(e.target.value)} />
              </label>
            )}
            {jobKind === "daily" && (
              <label className="fa-field">
                <span>Time (24h)</span>
                <input type="time" value={jobTime} onChange={(e) => setJobTime(e.target.value)} />
              </label>
            )}
            <label className="fa-field">
              <span>Mode</span>
              <select value={jobMode} onChange={(e) => setJobMode(e.target.value as RunMode)}>
                {RUN_MODES.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </label>
            <label className="fa-field">
              <span>Access</span>
              <select value={jobAccess} onChange={(e) => setJobAccess(e.target.value as AccessMode)}>
                <option value="ask">Ask — anything needing approval is refused</option>
                <option value="auto">Auto — routine steps inside the safe sandbox only</option>
              </select>
            </label>
          </div>
          <div className="fa-form-actions">
            <Button variant="primary" size="sm" onClick={() => void createJob()} disabled={!jobTitle.trim() || !jobPrompt.trim()}>
              Create job
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setShowJobForm(false)}>
              Cancel
            </Button>
          </div>
        </Card>
      )}

      <Card title="Jobs" subtitle="Enable, run now, or delete. Each run leaves a session and a record of what it did.">
        {state.jobs.length === 0 ? (
          <EmptyState
            icon="automate"
            title="No jobs yet"
            text="Create a job for recurring reviews, briefs or reports. Jobs can read and write inside the sandbox but cannot send, spend or delete."
            action={<Button variant="primary" size="sm" onClick={() => setShowJobForm(true)}>New job</Button>}
          />
        ) : (
          <div className="fa-stack-sm">
            {state.jobs.map((job) => {
              const workspace = state.workspaces.find((w) => w.id === job.workspaceId);
              const isRunning = runningJob === job.id;
              return (
                <article className={`fa-job-card ${job.enabled ? "" : "is-paused"}`} key={job.id}>
                  <div className="fa-job-head">
                    <div>
                      <strong>{job.title}</strong>
                      <span className="fa-muted fa-small"> · {job.kind === "reminder" ? "reminder" : workspace?.name ?? "no workspace"} · {fmtSchedule(job.schedule)}</span>
                    </div>
                    <Toggle checked={job.enabled} label={`Enable ${job.title}`} onChange={(next) => void jobAction(job.id, "toggle", next)} />
                  </div>
                  <p className="fa-job-prompt">{job.prompt}</p>
                  <div className="fa-chip-row">
                    {job.kind !== "reminder" && (
                      <>
                        <Badge tone="neutral">{job.mode}</Badge>
                        <Badge tone={job.access === "auto" ? "warn" : "neutral"}>{job.access}</Badge>
                        <Badge tone="info">route {job.route}</Badge>
                      </>
                    )}
                    {job.lastStatus && <Badge tone={job.lastStatus === "done" ? "ok" : job.lastStatus === "failed" ? "bad" : "warn"}>last: {statusLabel(job.lastStatus)}</Badge>}
                    <span className="fa-muted fa-small">
                      {job.nextRunAt ? `next ${fmtDateTime(job.nextRunAt)}` : "not scheduled"}
                      {job.lastRunAt ? ` · last ${timeAgo(job.lastRunAt)}` : ""}
                    </span>
                  </div>
                  <div className="fa-chip-row">
                    {job.kind !== "reminder" && (
                      <Button variant="subtle" size="sm" onClick={() => void jobAction(job.id, "run")} disabled={isRunning}>
                        <Icon name="play" size={14} /> {isRunning ? "Starting…" : "Run now"}
                      </Button>
                    )}
                    {job.lastSessionId && (
                      <Button variant="ghost" size="sm" onClick={() => openSession(job.lastSessionId as string)}>
                        Open last session
                      </Button>
                    )}
                    <Button variant="ghost" size="sm" onClick={() => void jobAction(job.id, "delete")}>
                      <Icon name="trash" size={14} /> Delete
                    </Button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </Card>

      <div className="fa-two-col">
        <Card
          title="Goals"
          subtitle="Your file. Faraday reads it and never writes it."
          actions={
            <Button variant="ghost" size="sm" onClick={loadGoals}>
              <Icon name="refresh" size={14} /> Reload
            </Button>
          }
        >
          {!goals ? (
            <p className="fa-muted">Loading goals…</p>
          ) : goals.exists ? (
            <>
              <code className="fa-inline-code">{goals.path}</code>
              <pre className="fa-preview fa-goals-text">{goals.text}</pre>
            </>
          ) : (
            <EmptyState
              icon="book"
              title="No goals file yet"
              text={`Create ${goals.path} yourself. One goal per line helps the brief stay grounded in what you actually want.`}
            />
          )}
        </Card>

        <Card
          title="Outbox"
          subtitle="Mail drafts written by Faraday and kept on this computer. Sending email is not available yet in this version."
          actions={
            <Button variant="subtle" size="sm" onClick={() => setShowDraftForm((s) => !s)}>
              <Icon name="plus" size={14} /> New draft
            </Button>
          }
        >
          {showDraftForm && (
            <div className="fa-add-form">
              <input placeholder="To (name@example.com)" value={draftTo} onChange={(e) => setDraftTo(e.target.value)} aria-label="Draft recipient" />
              <input placeholder="Subject" value={draftSubject} onChange={(e) => setDraftSubject(e.target.value)} aria-label="Draft subject" />
              <textarea rows={4} placeholder="Body" value={draftBody} onChange={(e) => setDraftBody(e.target.value)} aria-label="Draft body" />
              <div className="fa-form-actions">
                <Button variant="primary" size="sm" onClick={() => void createDraft()} disabled={!draftTo.trim()}>
                  Save draft
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setShowDraftForm(false)}>
                  Cancel
                </Button>
              </div>
            </div>
          )}
          {state.outbox.length === 0 ? (
            <EmptyState icon="mail" title="Outbox is empty" text="Draft a message by hand or ask Faraday to prepare one. Drafts never send themselves." />
          ) : (
            <div className="fa-stack-sm">
              {state.outbox.map((draft) => (
                <article className={`fa-draft-card ${draft.status === "sent" ? "is-sent" : ""}`} key={draft.id}>
                  <div className="fa-draft-head">
                    <div>
                      <strong>{draft.subject || "(no subject)"}</strong>
                      <span className="fa-muted fa-small"> · to {draft.to}</span>
                    </div>
                    <Badge tone={draft.status === "sent" ? "ok" : "gold"}>{draft.status}</Badge>
                  </div>
                  <pre className="fa-preview">{draft.body}</pre>
                  <div className="fa-chip-row">
                    <span className="fa-muted fa-small">{fmtDateTime(draft.createdAt)}{draft.sentAt ? ` · sent ${fmtDateTime(draft.sentAt)}` : ""}</span>
                    {draft.status === "draft" ? (
                      <>
                        <Button variant="subtle" size="sm" disabled title="Sending email is not available: email sending is not set up yet.">
                          Sending unavailable — email not set up
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() =>
                            void apiDelete(`/outbox/${draft.id}`)
                              .then(() => refresh())
                              .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"))
                          }
                        >
                          Delete draft
                        </Button>
                      </>
                    ) : null}
                  </div>
                </article>
              ))}
            </div>
          )}
        </Card>
      </div>

    </div>
  );
}
