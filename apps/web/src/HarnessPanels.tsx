import { useEffect, useState } from "react";
import { useConnections } from "./connections.ts";
import { isAppOnThisComputer } from "./offered.ts";
import type {
  AccessMode,
  BootstrapState,
  HarnessSettings,
  RouteName,
  RunMode,
  RunnerRecord,
  SkillRecord,
} from "@faraday/protocol";
import { ACCESS_MODES, ROUTES, RUN_MODES } from "@faraday/protocol";
import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from "./api.ts";
import type { NotifyFn } from "./types.ts";
import { Badge, Button, Card, EmptyState, Icon, fmtDateTime, statusLabel, statusTone } from "./ui.tsx";
import { AccordionRow } from "./Accordion.tsx";

function errText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

// Plain-words labels for the internal tier and status codes shown on outside-app cards.
const TIER_LABEL: Record<string, string> = {
  "user-handoff": "you operate it by hand",
  "pty-handoff": "terminal you type in",
  "browser-cdp": "browser remote control (off)",
  "headless-cli": "command-line helper",
};

const STATUS_LABEL: Record<string, string> = {
  "needs-grant": "needs permission",
  "user-only": "you only",
};

export function RunnersPanel({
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
  const [kind, setKind] = useState<"mission" | "loop">("mission");
  const [title, setTitle] = useState("");
  const [objective, setObjective] = useState("");
  const [workspaceId, setWorkspaceId] = useState(state.workspaces[0]?.id ?? "");
  const [mode, setMode] = useState<RunMode>(state.config.harness.defaultMode);
  const [access, setAccess] = useState<AccessMode>(state.config.harness.defaultAccess);
  const [confirmFull, setConfirmFull] = useState("");
  const [maxTurns, setMaxTurns] = useState(String(state.config.harness.missionMaxTurns));
  const [maxIterations, setMaxIterations] = useState(String(state.config.harness.loopMaxIterations));
  const [maxMinutes, setMaxMinutes] = useState(String(state.config.harness.missionMaxMinutes));
  const [checkinSeconds, setCheckinSeconds] = useState(String(state.config.harness.checkinSeconds));
  const [budgetTokens, setBudgetTokens] = useState("");
  const [budgetUsd, setBudgetUsd] = useState("");
  const [exitCondition, setExitCondition] = useState("");
  const [scheduleKind, setScheduleKind] = useState<"none" | "every" | "hourly" | "daily">("none");
  const [scheduleMinutes, setScheduleMinutes] = useState("60");
  const [scheduleTime, setScheduleTime] = useState("09:00");
  const [steer, setSteer] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    if (!workspaceId && state.workspaces[0]) setWorkspaceId(state.workspaces[0].id);
  }, [workspaceId, state.workspaces]);

  const createRunner = async () => {
    if (!objective.trim()) return;
    setBusy("create");
    try {
      const schedule =
        scheduleKind === "every"
          ? { kind: "every", minutes: Math.max(1, Number(scheduleMinutes) || 60) }
          : scheduleKind === "hourly"
            ? { kind: "hourly" }
            : scheduleKind === "daily"
              ? { kind: "daily", time: scheduleTime }
              : undefined;
      await apiPost("/runners", {
        kind,
        title: title.trim() || undefined,
        objective: objective.trim(),
        workspaceId: workspaceId || undefined,
        mode,
        access,
        confirmFull: access === "full" ? confirmFull : undefined,
        route: state.config.harness.defaultRoute,
        maxTurns: Number(maxTurns) || undefined,
        maxIterations: Number(maxIterations) || undefined,
        maxMinutes: Number(maxMinutes) || undefined,
        checkinSeconds: Number(checkinSeconds) || undefined,
        budgetTokens: budgetTokens ? Number(budgetTokens) : undefined,
        budgetUsd: budgetUsd ? Number(budgetUsd) : undefined,
        exitCondition: exitCondition.trim() || undefined,
        schedule,
      });
      setTitle("");
      setObjective("");
      setExitCondition("");
      setBudgetTokens("");
      setBudgetUsd("");
      setConfirmFull("");
      await refresh();
      notify(`${kind === "loop" ? "Loop" : "Mission"} created.`, "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const action = async (runner: RunnerRecord, verb: "start" | "pause" | "resume" | "stop" | "delete" | "steer") => {
    setBusy(`${runner.id}:${verb}`);
    try {
      if (verb === "delete") await apiDelete(`/runners/${runner.id}`);
      else if (verb === "steer") await apiPost(`/runners/${runner.id}/steer`, { note: steer[runner.id] ?? "" });
      else await apiPost(`/runners/${runner.id}/${verb}`);
      if (verb === "steer") setSteer((prev) => ({ ...prev, [runner.id]: "" }));
      await refresh();
      notify(`${runner.kind === "loop" ? "Loop" : "Mission"} ${verb === "delete" ? "deleted" : verb + " requested"}.`, "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="Missions and loops"
      subtitle="Missions and loops that run on their own within set limits. Each turn uses the normal approvals, checkpoints and records. The STOP button and the privacy checks still apply."
    >
      <div className="fa-form-grid">
        <label className="fa-field">
          <span>Kind</span>
          <select value={kind} onChange={(e) => setKind(e.target.value as "mission" | "loop")}>
            <option value="mission">Mission — one objective, several turns</option>
            <option value="loop">Loop — repeatable cycles with an exit condition</option>
          </select>
        </label>
        <label className="fa-field">
          <span>Title (optional)</span>
          <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Fix the failing tests" />
        </label>
        <label className="fa-field">
          <span>Workspace</span>
          <select value={workspaceId} onChange={(e) => setWorkspaceId(e.target.value)}>
            {state.workspaces.map((ws) => (
              <option key={ws.id} value={ws.id}>{ws.name}</option>
            ))}
          </select>
        </label>
        <label className="fa-field">
          <span>Mode</span>
          <select value={mode} onChange={(e) => setMode(e.target.value as RunMode)}>
            {RUN_MODES.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        <label className="fa-field">
          <span>Access</span>
          <select value={access} onChange={(e) => setAccess(e.target.value as AccessMode)}>
            <option value="ask">Ask</option>
            <option value="auto">Auto</option>
            <option value="full">Full (needs phrase)</option>
          </select>
        </label>
        {access === "full" && (
          <label className="fa-field fa-field-wide">
            <span>Full access phrase</span>
            <input value={confirmFull} onChange={(e) => setConfirmFull(e.target.value)} placeholder="Type the exact confirmation phrase" />
          </label>
        )}
        <label className="fa-field fa-field-wide">
          <span>Objective</span>
          <textarea rows={2} value={objective} onChange={(e) => setObjective(e.target.value)} placeholder="Make the smallest useful change, run checks, and report what is next." />
        </label>
        {kind === "mission" ? (
          <label className="fa-field">
            <span>Max turns</span>
            <input type="number" min={1} max={100} value={maxTurns} onChange={(e) => setMaxTurns(e.target.value)} />
          </label>
        ) : (
          <label className="fa-field">
            <span>Max iterations</span>
            <input type="number" min={1} max={100} value={maxIterations} onChange={(e) => setMaxIterations(e.target.value)} />
          </label>
        )}
        <label className="fa-field">
          <span>Max minutes</span>
          <input type="number" min={1} max={1440} value={maxMinutes} onChange={(e) => setMaxMinutes(e.target.value)} />
        </label>
        <label className="fa-field">
          <span>Check-in seconds</span>
          <input type="number" min={10} value={checkinSeconds} onChange={(e) => setCheckinSeconds(e.target.value)} />
        </label>
        <label className="fa-field">
          <span>Token budget (optional)</span>
          <input type="number" min={1} value={budgetTokens} onChange={(e) => setBudgetTokens(e.target.value)} />
        </label>
        <label className="fa-field">
          <span>Cost budget USD (optional)</span>
          <input type="number" min={0.01} step={0.01} value={budgetUsd} onChange={(e) => setBudgetUsd(e.target.value)} />
        </label>
        {kind === "loop" && (
          <label className="fa-field fa-field-wide">
            <span>Exit condition</span>
            <input value={exitCondition} onChange={(e) => setExitCondition(e.target.value)} placeholder="All checks pass, or no further safe step is useful." />
          </label>
        )}
        <label className="fa-field">
          <span>Schedule</span>
          <select value={scheduleKind} onChange={(e) => setScheduleKind(e.target.value as typeof scheduleKind)}>
            <option value="none">Manual only</option>
            <option value="every">Every N minutes</option>
            <option value="hourly">Hourly</option>
            <option value="daily">Daily at</option>
          </select>
        </label>
        {scheduleKind === "every" && (
          <label className="fa-field">
            <span>Minutes</span>
            <input type="number" min={1} value={scheduleMinutes} onChange={(e) => setScheduleMinutes(e.target.value)} />
          </label>
        )}
        {scheduleKind === "daily" && (
          <label className="fa-field">
            <span>Time (24h)</span>
            <input type="time" value={scheduleTime} onChange={(e) => setScheduleTime(e.target.value)} />
          </label>
        )}
      </div>
      <div className="fa-form-actions">
        <Button variant="primary" size="sm" onClick={() => void createRunner()} disabled={busy !== null || !objective.trim() || (access === "full" && !confirmFull.trim())}>
          {busy === "create" ? "Creating…" : `Create ${kind}`}
        </Button>
      </div>

      <div className="fa-stack-sm" style={{ marginTop: 14 }}>
        {state.runners.length === 0 && <EmptyState icon="automate" title="No missions or loops yet" text="Create a bounded mission or a repeatable loop. You can pause, resume, steer or stop it at any time." />}
        {state.runners.map((runner) => (
          <article className="fa-runner-card" key={runner.id}>
            <div className="fa-runner-head">
              <Badge tone={runner.kind === "loop" ? "info" : "gold"}>{runner.kind}</Badge>
              <strong>{runner.title}</strong>
              <Badge tone={statusTone(runner.status)}>{statusLabel(runner.status)}</Badge>
            </div>
            <p className="fa-muted">{runner.objective}</p>
            <div className="fa-chip-row">
              <Badge tone="neutral">turns {runner.turns}/{runner.maxTurns}</Badge>
              <Badge tone="neutral">iterations {runner.iterations}/{runner.maxIterations}</Badge>
              <Badge tone="neutral">{runner.mode} · {runner.access}</Badge>
              {runner.schedule && <Badge tone="info">schedule {runner.schedule.kind}</Badge>}
              {runner.budgetTokens && <Badge tone="neutral">≤ {runner.budgetTokens} tokens</Badge>}
              {runner.budgetUsd && <Badge tone="neutral">≤ ${runner.budgetUsd}</Badge>}
              {runner.stopReason && <Badge tone="neutral">{runner.stopReason}</Badge>}
            </div>
            {runner.progress.length > 0 && (
              <p className="fa-small-note">Last progress: {runner.progress[runner.progress.length - 1].split("\n")[0].slice(0, 220)}</p>
            )}
            <div className="fa-chip-row">
              {runner.status !== "running" && runner.status !== "done" && runner.status !== "failed" && runner.status !== "stopped" && (
                <Button variant="primary" size="sm" disabled={busy !== null} onClick={() => void action(runner, runner.status === "paused" ? "resume" : "start")}>
                  {runner.status === "paused" ? "Resume" : "Start"}
                </Button>
              )}
              {runner.status === "running" && (
                <Button variant="subtle" size="sm" disabled={busy !== null} onClick={() => void action(runner, "pause")}>Pause</Button>
              )}
              {runner.status !== "stopped" && runner.status !== "done" && runner.status !== "failed" && (
                <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void action(runner, "stop")}>Stop</Button>
              )}
              {runner.sessionId && (
                <Button variant="ghost" size="sm" onClick={() => openSession(runner.sessionId as string)}>Open session</Button>
              )}
              <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void action(runner, "delete")}>Delete</Button>
            </div>
            <div className="fa-form-actions">
              <input
                value={steer[runner.id] ?? ""}
                onChange={(e) => setSteer((prev) => ({ ...prev, [runner.id]: e.target.value }))}
                placeholder="Steer this runner…"
                aria-label={`Steer ${runner.title}`}
              />
              <Button variant="subtle" size="sm" disabled={busy !== null || !(steer[runner.id] ?? "").trim()} onClick={() => void action(runner, "steer")}>Steer</Button>
            </div>
          </article>
        ))}
      </div>
    </Card>
  );
}

export function LanesPanel({
  state,
  refresh,
  notify,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
}) {
  const proved = state.helpers.filter((h) => h.canDelegate && !h.blockedReason);
  const [workspaceId, setWorkspaceId] = useState(state.workspaces[0]?.id ?? "");
  const [prompt, setPrompt] = useState("");
  const [mode, setMode] = useState("build");
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [openDiff, setOpenDiff] = useState<string | null>(null);

  useEffect(() => {
    if (!workspaceId && state.workspaces[0]) setWorkspaceId(state.workspaces[0].id);
  }, [workspaceId, state.workspaces]);

  const provedKey = proved.map((h) => h.id).join(",");
  useEffect(() => {
    const ids = provedKey ? provedKey.split(",") : [];
    setSelected((prev) => {
      const next = prev.filter((id) => ids.includes(id));
      return next.length === prev.length ? prev : next;
    });
  }, [provedKey]);

  const runLanes = async () => {
    if (!prompt.trim() || !workspaceId || selected.length === 0) return;
    setBusy("run");
    try {
      const lanes = await apiPost<unknown[]>("/lanes/run", {
        workspaceId,
        mode,
        lanes: selected.map((helperId) => ({ helperId, prompt: prompt.trim(), workspaceId, mode })),
      });
      notify(`${lanes.length} run(s) finished. Compare the changes, then keep the ones you want.`, "ok");
      await refresh();
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const laneAction = async (id: string, verb: "merge" | "reject" | "revert") => {
    setBusy(`${id}:${verb}`);
    try {
      await apiPost(`/lanes/${id}/${verb}`, {});
      await refresh();
      notify(`Run ${verb} requested.`, "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="Parallel helper runs"
      subtitle="Helpers that passed their check work in separate copies. Nothing is committed or pushed. Keep a run only after you compare the changes."
    >
      <div className="fa-form-grid">
        <label className="fa-field">
          <span>Workspace</span>
          <select value={workspaceId} onChange={(e) => setWorkspaceId(e.target.value)}>
            {state.workspaces.map((ws) => <option key={ws.id} value={ws.id}>{ws.name}</option>)}
          </select>
        </label>
        <label className="fa-field">
          <span>Mode</span>
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="build">build</option>
            <option value="review">review</option>
            <option value="plan">plan</option>
            <option value="research">research</option>
          </select>
        </label>
        <label className="fa-field fa-field-wide">
          <span>Task prompt</span>
          <textarea rows={2} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="Fix the failing test and explain the change." />
        </label>
      </div>
      <div className="fa-chip-row" style={{ marginTop: 8 }}>
        {proved.length === 0 && <span className="fa-muted fa-small">No connected helpers yet. Add one in Connect, then Marketplace. Blocked helpers are never launched.</span>}
        {proved.map((helper) => (
          <label key={helper.id} className="fa-check-line">
            <input
              type="checkbox"
              checked={selected.includes(helper.id)}
              onChange={(e) => setSelected((prev) => (e.target.checked ? [...prev, helper.id] : prev.filter((id) => id !== helper.id)))}
            />
            {helper.name}
          </label>
        ))}
      </div>
      <div className="fa-form-actions">
        <Button variant="primary" size="sm" onClick={() => void runLanes()} disabled={busy !== null || !prompt.trim() || selected.length === 0}>
          {busy === "run" ? "Running…" : `Start ${selected.length || ""} run(s)`}
        </Button>
        <span className="fa-muted fa-small">Most running at once: {state.config.harness.helperConcurrency}</span>
      </div>

      <div className="fa-stack-sm" style={{ marginTop: 14 }}>
        {state.lanes.length === 0 && <EmptyState icon="fleet" title="No runs yet" text="Pick helpers that passed their check and give them a task. Each one works in its own throwaway copy and leaves a record of what it did." />}
        {state.lanes.map((lane) => (
          <article className="fa-lane-card" key={lane.id}>
            <div className="fa-lane-head">
              <strong>{lane.title}</strong>
              <Badge tone={statusTone(lane.status)}>{statusLabel(lane.status)}</Badge>
              <Badge tone="neutral">{lane.helperName}</Badge>
            </div>
            <div className="fa-chip-row">
              <Badge tone="neutral">{lane.changedFiles.length} file(s)</Badge>
              <Badge tone="neutral">{lane.durationMs} ms</Badge>
              <Badge tone="neutral">{lane.mode}</Badge>
              {lane.mergedAt && <Badge tone="info">changes kept</Badge>}
              {lane.rejectedAt && <Badge tone="neutral">rejected</Badge>}
              {lane.error && <Badge tone="bad">{lane.error}</Badge>}
            </div>
            {lane.changedFiles.length > 0 && <p className="fa-small-note">Files: {lane.changedFiles.join(", ")}</p>}
            {lane.output && <p className="fa-small-note">{lane.output.slice(0, 260)}</p>}
            <div className="fa-chip-row">
              <Button variant="subtle" size="sm" onClick={() => setOpenDiff(openDiff === lane.id ? null : lane.id)}>
                {openDiff === lane.id ? "Hide diff" : "Compare diff"}
              </Button>
              <Button variant="primary" size="sm" disabled={busy !== null || lane.status !== "done" || lane.changedFiles.length === 0} onClick={() => void laneAction(lane.id, "merge")}>Keep changes…</Button>
              <Button variant="ghost" size="sm" disabled={busy !== null || lane.status === "rejected"} onClick={() => void laneAction(lane.id, "reject")}>Reject</Button>
              <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void laneAction(lane.id, "revert")}>Undo kept changes</Button>
            </div>
            {openDiff === lane.id && <pre className="fa-preview fa-lane-diff">{lane.diff || "(no diff)"}</pre>}
          </article>
        ))}
      </div>

      <div className="fa-inspector-sub" style={{ marginTop: 14 }}>
        <span className="fa-eyebrow">Helper scoreboard</span>
        {state.scoreboard.length === 0 ? (
          <p className="fa-muted fa-small">No helper runs recorded yet.</p>
        ) : (
          <div className="fa-stack-sm">
            {state.scoreboard.map((score) => (
              <div className="fa-mini-row" key={score.helperId}>
                <span>
                  <strong>{score.name}</strong> · runs {score.runs} · ok {score.successes} · fail {score.failures} · avg {score.avgDurationMs} ms · tokens {score.tokens} · cost ${score.costUsd.toFixed(2)} · quota {score.quotaState} · fit {score.jobFit.join("/") || "any"}
                  {score.circuitOpen ? " · circuit open" : ""}
                </span>
                <Badge tone={score.circuitOpen ? "bad" : score.quotaState === "ok" ? "ok" : "neutral"}>{score.health}</Badge>
              </div>
            ))}
          </div>
        )}
      </div>
    </Card>
  );
}

export function WrappedAppsPanel({
  state,
  refresh,
  notify,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
}) {
  const { connections } = useConnections();
  const [busy, setBusy] = useState<string | null>(null);
  const [handoffInput, setHandoffInput] = useState<Record<string, string>>({});
  const [handoffText, setHandoffText] = useState<Record<string, string>>({});

  const act = async (appId: string, verb: "grant" | "revoke" | "handoff" | "prove", grantId?: string) => {
    setBusy(`${appId}:${verb}`);
    try {
      if (verb === "grant") await apiPost(`/apps/${appId}/grant`, { minutes: 15 });
      else if (verb === "revoke" && grantId) await apiDelete(`/apps/grants/${grantId}`);
      else if (verb === "handoff") {
        const app = state.wrappedApps.find((a) => a.manifest.id === appId);
        const raw = (handoffInput[appId] ?? "").trim();
        const body = app?.manifest.tier === "pty-handoff" ? { command: raw || undefined } : { url: raw || undefined };
        await apiPost(`/apps/${appId}/handoff`, body);
      } else if (verb === "prove") {
        const proof = await apiPost<{ ok: boolean; detail: string }>(`/apps/${appId}/prove`);
        notify(`${appId}: ${proof.ok ? "check passed" : "check did not pass"} — ${proof.detail}`, proof.ok ? "ok" : "info");
      }
      await refresh();
      if (verb !== "prove") notify(`Wrapped app ${verb} finished.`, "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const handoffAction = async (id: string, verb: "input" | "close") => {
    setBusy(`${id}:${verb}`);
    try {
      if (verb === "input") await apiPost(`/apps/handoffs/${id}/input`, { text: handoffText[id] ?? "" });
      else await apiPost(`/apps/handoffs/${id}/close`, {});
      if (verb === "input") setHandoffText((prev) => ({ ...prev, [id]: "" }));
      await refresh();
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="Outside apps"
      subtitle="Rules for apps outside Faraday. Freebuff is operated by you only. Permissions expire on a timer and are always visible. Faraday never pulls out passwords, gets past CAPTCHAs or runs hidden automation."
    >
      <div className="fa-stack-sm">
        {state.wrappedApps.filter((app) => isAppOnThisComputer(app, connections ?? [])).map((app) => {
          const m = app.manifest;
          return (
            <AccordionRow
              key={m.id}
              title={m.name}
              icon={<Icon name="connect" size={15} />}
              status={{ label: STATUS_LABEL[app.status] ?? app.status, tone: app.status === "ready" ? "ok" : app.status === "blocked" ? "bad" : "warn" }}
              statuses={[
                { label: TIER_LABEL[m.tier] ?? m.tier, tone: "neutral" },
                { label: m.automationAllowed ? "Faraday may automate" : "you operate it", tone: m.automationAllowed ? "info" : "neutral" },
              ]}
            >
              <p className="fa-muted">{m.policyNote}</p>
              <p className="fa-small-note">{m.note}</p>
              <div className="fa-chip-row">
                <Badge tone="neutral">auth: {m.authState}</Badge>
                <Badge tone="neutral">approval: {m.approvalRule}</Badge>
                <Badge tone="neutral">kill: {m.killSwitch}</Badge>
                {m.rateLimitPerMinute > 0 && <Badge tone="neutral">rate {m.rateLimitPerMinute}/min</Badge>}
                {app.grant && <Badge tone="gold">grant until {fmtDateTime(app.grant.expiresAt)}</Badge>}
              </div>
              <div className="fa-form-actions">
                <input
                  value={handoffInput[m.id] ?? ""}
                  onChange={(e) => setHandoffInput((prev) => ({ ...prev, [m.id]: e.target.value }))}
                  placeholder={m.tier === "pty-handoff" ? "Command to run (sh, bash, node, python3)" : "Web address to open (optional)"}
                  aria-label={`Handoff input for ${m.name}`}
                />
                <Button variant="primary" size="sm" disabled={busy !== null} onClick={() => void act(m.id, "handoff")}>Open for me to use</Button>
                <Button variant="subtle" size="sm" disabled={busy !== null} onClick={() => void act(m.id, "grant")}>Allow for 15 min</Button>
                {app.grant && <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void act(m.id, "revoke", app.grant?.id)}>Take back permission</Button>}
                <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void act(m.id, "prove")}>Check</Button>
              </div>
              {app.receipts.length > 0 && (
                <p className="fa-small-note">Last record: {app.receipts[0].action} · {app.receipts[0].result} · {fmtDateTime(app.receipts[0].at)}</p>
              )}
            </AccordionRow>
          );
        })}
      </div>

      {state.handoffs.length > 0 && (
        <div className="fa-inspector-sub" style={{ marginTop: 14 }}>
          <span className="fa-eyebrow">Handoffs</span>
          {state.handoffs.map((handoff) => (
            <article className="fa-app-card" key={handoff.id}>
              <div className="fa-app-head">
                <strong>{handoff.appId} · {handoff.kind}</strong>
                <Badge tone={handoff.status === "open" ? "ok" : "neutral"}>{handoff.status}</Badge>
              </div>
              <p className="fa-small-note">{handoff.url ?? handoff.command ?? ""} {handoff.note}</p>
              {handoff.output && <pre className="fa-preview fa-lane-diff">{handoff.output.slice(-2000)}</pre>}
              {handoff.status === "open" && handoff.kind === "pty" && (
                <div className="fa-form-actions">
                  <input
                    value={handoffText[handoff.id] ?? ""}
                    onChange={(e) => setHandoffText((prev) => ({ ...prev, [handoff.id]: e.target.value }))}
                    placeholder="Send input to the PTY handoff…"
                    aria-label={`Input for handoff ${handoff.id}`}
                  />
                  <Button variant="subtle" size="sm" disabled={busy !== null} onClick={() => void handoffAction(handoff.id, "input")}>Send</Button>
                  <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void handoffAction(handoff.id, "close")}>Close</Button>
                </div>
              )}
              {handoff.status === "open" && handoff.kind === "browser" && (
                <div className="fa-form-actions">
                  <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void handoffAction(handoff.id, "close")}>Close</Button>
                </div>
              )}
            </article>
          ))}
        </div>
      )}
    </Card>
  );
}

export { HarnessSettingsPanel } from "./HarnessSettingsForm.tsx";

export function SkillsSettingsPanel({
  state,
  refresh,
  notify,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [body, setBody] = useState("");
  const [importText, setImportText] = useState("");
  const [editing, setEditing] = useState<Record<string, { description: string; body: string; enabled: boolean; autoLoad: boolean; modes: string; agents: string; workspaces: string }>>({});
  const [busy, setBusy] = useState<string | null>(null);

  const create = async () => {
    if (!name.trim() || !body.trim()) return;
    setBusy("create");
    try {
      await apiPost("/skills", { name: name.trim(), description: description.trim() || "Local skill", body: body.trim() });
      setName("");
      setDescription("");
      setBody("");
      await refresh();
      notify("Skill created as a draft. Test it before you activate it.", "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const importSkill = async () => {
    if (!importText.trim()) return;
    setBusy("import");
    try {
      const skill = await apiPost<SkillRecord>("/skills/import", { markdown: importText });
      setImportText("");
      await refresh();
      notify(`Imported draft skill ${skill.name}.`, "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const action = async (skill: SkillRecord, verb: "test" | "activate" | "retire" | "export") => {
    setBusy(`${skill.id}:${verb}`);
    try {
      if (verb === "export") {
        const result = await apiGet<{ markdown: string }>(`/skills/${skill.id}/export`);
        const blob = new Blob([result.markdown], { type: "text/markdown" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${skill.name}.md`;
        link.click();
        URL.revokeObjectURL(url);
        notify(`Exported ${skill.name}.md.`, "ok");
      } else {
        await apiPost(`/skills/${skill.id}/${verb}`);
        await refresh();
        notify(`Skill ${verb === "test" ? "tested" : verb === "activate" ? "activated" : "retired"}.`, "ok");
      }
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const startEdit = (skill: SkillRecord) => {
    setEditing((prev) => ({
      ...prev,
      [skill.id]: {
        description: skill.description,
        body: skill.body,
        enabled: skill.enabled,
        autoLoad: skill.autoLoad,
        modes: (skill.appliesTo?.modes ?? []).join(","),
        agents: (skill.appliesTo?.agents ?? []).join(","),
        workspaces: (skill.appliesTo?.workspaces ?? []).join(","),
      },
    }));
  };

  const saveEdit = async (skill: SkillRecord) => {
    const draft = editing[skill.id];
    if (!draft) return;
    setBusy(`${skill.id}:save`);
    try {
      const split = (value: string): string[] | undefined => {
        const list = value.split(",").map((v) => v.trim()).filter(Boolean);
        return list.length > 0 ? list : undefined;
      };
      const appliesTo = draft.modes.trim() || draft.agents.trim() || draft.workspaces.trim()
        ? { modes: split(draft.modes), agents: split(draft.agents), workspaces: split(draft.workspaces) }
        : undefined;
      await apiPatch(`/skills/${skill.id}`, {
        description: draft.description,
        body: draft.body,
        enabled: draft.enabled,
        autoLoad: draft.autoLoad,
        appliesTo,
      });
      setEditing((prev) => {
        const next = { ...prev };
        delete next[skill.id];
        return next;
      });
      await refresh();
      notify(`Skill ${skill.name} updated. Content changes bump the version and need a retest.`, "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="fa-two-col fa-two-col-wide-left">
      <Card title="Skills" subtitle="A skill is a named, versioned method. Only enabled, active, auto-load skills that match the mode, agent and workspace enter context. Draft → tested → active → retired.">
        {state.skills.length === 0 ? (
          <EmptyState icon="library" title="No skills yet" text="Create or import a small reusable method and test it before activation." />
        ) : (
          <div className="fa-stack-sm">
            {state.skills.map((skill) => {
              const draft = editing[skill.id];
              return (
                <article className="fa-skill-card" key={skill.id}>
                  <div className="fa-skill-head">
                    <div>
                      <strong>{skill.name}</strong>
                      <span className="fa-muted fa-small"> · {skill.origin} · v{skill.version} · {skill.id}</span>
                    </div>
                    <Badge tone={statusTone(skill.status)}>{skill.status}</Badge>
                  </div>
                  <p className="fa-muted">{skill.description}</p>
                  <div className="fa-chip-row">
                    <Badge tone={skill.enabled ? "ok" : "neutral"}>{skill.enabled ? "enabled" : "disabled"}</Badge>
                    <Badge tone={skill.autoLoad ? "info" : "neutral"}>auto-load {skill.autoLoad ? "on" : "off"}</Badge>
                    {skill.appliesTo?.modes?.length ? <Badge tone="neutral">modes {skill.appliesTo.modes.join(",")}</Badge> : null}
                    {skill.appliesTo?.agents?.length ? <Badge tone="neutral">agents {skill.appliesTo.agents.join(",")}</Badge> : null}
                    {skill.appliesTo?.workspaces?.length ? <Badge tone="neutral">workspaces {skill.appliesTo.workspaces.join(",")}</Badge> : null}
                  </div>
                  <div className="fa-chip-row">
                    <Button variant="subtle" size="sm" disabled={busy !== null} onClick={() => void action(skill, "test")}>Test</Button>
                    <Button variant="primary" size="sm" disabled={busy !== null || skill.status === "active"} onClick={() => void action(skill, "activate")}>Activate</Button>
                    <Button variant="ghost" size="sm" disabled={busy !== null || skill.status === "retired"} onClick={() => void action(skill, "retire")}>Retire</Button>
                    <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void action(skill, "export")}>Export</Button>
                    <Button variant="ghost" size="sm" onClick={() => (draft ? setEditing((prev) => { const next = { ...prev }; delete next[skill.id]; return next; }) : startEdit(skill))}>
                      {draft ? "Close editor" : "Edit"}
                    </Button>
                  </div>
                  {draft && (
                    <div className="fa-skill-edit">
                      <label className="fa-field"><span>Description</span><input value={draft.description} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, description: e.target.value } }))} /></label>
                      <label className="fa-field"><span>Instructions</span><textarea rows={5} value={draft.body} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, body: e.target.value } }))} /></label>
                      <div className="fa-chip-row">
                        <label className="fa-check-line"><input type="checkbox" checked={draft.enabled} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, enabled: e.target.checked } }))} /> Enabled</label>
                        <label className="fa-check-line"><input type="checkbox" checked={draft.autoLoad} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, autoLoad: e.target.checked } }))} /> Auto-load</label>
                      </div>
                      <div className="fa-form-grid">
                        <label className="fa-field"><span>Modes (comma list)</span><input value={draft.modes} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, modes: e.target.value } }))} placeholder="build,review" /></label>
                        <label className="fa-field"><span>Agents (comma list)</span><input value={draft.agents} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, agents: e.target.value } }))} placeholder="builder" /></label>
                        <label className="fa-field"><span>Workspaces (comma list)</span><input value={draft.workspaces} onChange={(e) => setEditing((prev) => ({ ...prev, [skill.id]: { ...draft, workspaces: e.target.value } }))} placeholder="workspace id" /></label>
                      </div>
                      <div className="fa-form-actions">
                        <Button variant="primary" size="sm" disabled={busy !== null} onClick={() => void saveEdit(skill)}>Save changes</Button>
                      </div>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </Card>
      <div className="fa-stack">
        <Card title="Create a skill" subtitle="New skills start as drafts. They cannot run until tested and activated.">
          <label className="fa-field"><span>Name</span><input value={name} onChange={(e) => setName(e.target.value)} placeholder="release-check" /></label>
          <label className="fa-field"><span>Description</span><input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Run tests and list changed files" /></label>
          <label className="fa-field"><span>Instructions</span><textarea rows={6} value={body} onChange={(e) => setBody(e.target.value)} placeholder="# Release check&#10;Steps the agent should follow…" /></label>
          <Button variant="primary" size="sm" disabled={busy !== null || !name.trim() || !body.trim()} onClick={() => void create()}>Create draft</Button>
        </Card>
        <Card title="Import Markdown" subtitle="Front matter or a # heading gives the name. Secrets are screened before saving.">
          <label className="fa-field">
            <span>Skill Markdown</span>
            <textarea rows={6} value={importText} onChange={(e) => setImportText(e.target.value)} placeholder={"---\nname: release-check\ndescription: Run tests and list changed files\n---\n\n# Release check\n..."} />
          </label>
          <Button variant="primary" size="sm" disabled={busy !== null || !importText.trim()} onClick={() => void importSkill()}>Import draft</Button>
        </Card>
      </div>
    </div>
  );
}
