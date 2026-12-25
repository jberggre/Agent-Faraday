import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type { FaradayEvent } from "@faraday/protocol";
import { apiGet, apiPost } from "../api.ts";
import { ApprovalCard } from "../ApprovalCard.tsx";
import { TerminalView } from "./TerminalView.tsx";
import type { SessionDetail } from "../types.ts";
import { Badge, Button, Icon, MarkdownText, fmtTime, timeAgo } from "../ui.tsx";
import type { PanelContext } from "./shared.ts";
import { ApprovalHistory, ArtifactsView, ChecksView, PlanView, RouteBlock } from "./SessionViews.tsx";
import { countDiffLines, formatElapsed, isRunActive, rememberSideChat, sessionTitle, useNow } from "./shared.ts";
import type { PanelTab } from "./usePanelLayout.ts";

function Muted({ children }: { children: ReactNode }) {
  return <p className="fa-panel-muted">{children}</p>;
}

// Changes: the session's recorded diffs. The full review and revert stay in the session Inspector.
export function ChangesTab({ ctx }: { ctx: PanelContext }) {
  const { detail, state, refresh, notify } = ctx;
  const revert = async (runId: string) => {
    try {
      const result = await apiPost<{ restored: number; skipped: string[] }>(`/runs/${runId}/revert`);
      notify(`Reverted ${result.restored} file(s).${result.skipped.length ? ` Skipped: ${result.skipped.join("; ")}` : ""}`, "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };
  if (!detail) return <Muted>Open a session to see the files it changed.</Muted>;
  const diffs = detail.artifacts.filter((a) => a.kind === "diff");
  if (diffs.length === 0) return (
    <div className="fa-panel-stack">
      <Muted>No changes recorded in this session yet. Diffs appear here after an applied edit.</Muted>
      <ApprovalHistory detail={detail} state={state} />
    </div>
  );
  const totals = diffs.map((d) => countDiffLines(d.body)).reduce((sum, c) => ({ added: sum.added + c.added, removed: sum.removed + c.removed }), { added: 0, removed: 0 });
  return (
    <div className="fa-panel-stack">
      <div className="fa-panel-row">
        <span className="fa-panel-strong">{sessionTitle(state, detail.session.id)}</span>
        <span className="fa-diff-add">+{totals.added}</span> <span className="fa-diff-del">-{totals.removed}</span>
      </div>
      {diffs.map((diff) => {
        const counts = countDiffLines(diff.body);
        return (
          <div className="fa-panel-stack-tight" key={diff.id}>
            <details className="fa-panel-block">
              <summary>
                {diff.title} <span className="fa-diff-add">+{counts.added}</span> <span className="fa-diff-del">-{counts.removed}</span>
              </summary>
              <pre className="fa-diff">{diff.body.slice(0, 20_000)}</pre>
            </details>
            {diff.runId && detail.runs.find((r) => r.id === diff.runId && !isRunActive(r)) && (
              <Button variant="subtle" size="sm" onClick={() => void revert(diff.runId as string)}>
                <Icon name="refresh" size={14} /> Revert run
              </Button>
            )}
          </div>
        );
      })}
      <ApprovalHistory detail={detail} state={state} />
    </div>
  );
}

// Browser: a sandboxed frame for http and https pages. No same-origin access, so it cannot read the daemon token.
export function BrowserTab() {
  const [draft, setDraft] = useState("");
  const [current, setCurrent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const go = (event: FormEvent) => {
    event.preventDefault();
    try {
      const parsed = new URL(draft.trim().startsWith("http") ? draft.trim() : `https://${draft.trim()}`);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") throw new Error("Only http and https pages can open here.");
      setError(null);
      setCurrent(parsed.toString());
    } catch (err) {
      setError(err instanceof Error ? err.message : "That address is not valid.");
    }
  };

  return (
    <div className="fa-panel-stack">
      <form className="fa-panel-urlbar" onSubmit={go}>
        <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="http://127.0.0.1:5173/" aria-label="Browser address" />
        <Button size="sm" variant="ghost" type="submit">
          Go
        </Button>
      </form>
      {error && <p className="fa-panel-error">{error}</p>}
      {current ? (
        <iframe
          className="fa-panel-frame"
          title="Browser preview"
          src={current}
          sandbox="allow-scripts allow-forms"
          referrerPolicy="no-referrer"
        />
      ) : (
        <Muted>Type an address and press Go. Sites that refuse embedding will show a blank frame.</Muted>
      )}
    </div>
  );
}

interface FileEntry {
  name: string;
  path: string;
  kind: "dir" | "file";
  size?: number;
}

// Files: read-only workspace tree and viewer. The daemon refuses anything outside the workspace.
export function FilesTab({ ctx }: { ctx: PanelContext }) {
  const { state, detail } = ctx;
  const [workspaceId, setWorkspaceId] = useState<string>(detail?.session.workspaceId ?? state.workspaces[0]?.id ?? "");
  const [path, setPath] = useState("");
  const [entries, setEntries] = useState<FileEntry[]>([]);
  const [openFile, setOpenFile] = useState<{ path: string; content: string; binary: boolean; truncated: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (detail && detail.session.workspaceId !== workspaceId) {
      setWorkspaceId(detail.session.workspaceId);
      setPath("");
    }
  }, [detail, workspaceId]);

  useEffect(() => {
    if (!workspaceId) return;
    let cancelled = false;
    apiGet<{ entries: FileEntry[] }>(`/workspaces/${workspaceId}/tree?path=${encodeURIComponent(path)}`)
      .then((result) => {
        if (cancelled) return;
        setEntries(result.entries);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Could not list this folder.");
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, path]);

  const open = async (entry: FileEntry) => {
    if (entry.kind === "dir") {
      setPath(entry.path);
      setOpenFile(null);
      return;
    }
    try {
      const view = await apiGet<{ path: string; content: string; binary: boolean; truncated: boolean }>(
        `/workspaces/${workspaceId}/file?path=${encodeURIComponent(entry.path)}`,
      );
      setOpenFile(view);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open this file.");
    }
  };

  const segments = path ? path.split("/") : [];
  if (state.workspaces.length === 0) return <Muted>Add a workspace to browse its files.</Muted>;

  return (
    <div className="fa-panel-stack">
      <select value={workspaceId} onChange={(e) => { setWorkspaceId(e.target.value); setPath(""); setOpenFile(null); }} aria-label="Workspace for files">
        {state.workspaces.map((ws) => (
          <option key={ws.id} value={ws.id}>{ws.name}</option>
        ))}
      </select>
      <div className="fa-panel-crumbs">
        <button type="button" onClick={() => { setPath(""); setOpenFile(null); }}>root</button>
        {segments.map((segment, index) => (
          <button type="button" key={index} onClick={() => { setPath(segments.slice(0, index + 1).join("/")); setOpenFile(null); }}>
            / {segment}
          </button>
        ))}
      </div>
      {error && <p className="fa-panel-error">{error}</p>}
      {!openFile && (
        <ul className="fa-panel-list">
          {segments.length > 0 && (
            <li>
              <button type="button" onClick={() => setPath(segments.slice(0, -1).join("/"))}>..</button>
            </li>
          )}
          {entries.map((entry) => (
            <li key={entry.path}>
              <button type="button" onClick={() => void open(entry)}>
                <Icon name={entry.kind === "dir" ? "folder" : "book"} size={14} /> {entry.name}
                {entry.kind === "file" && entry.size !== undefined && <span className="fa-muted fa-small"> {entry.size} B</span>}
              </button>
            </li>
          ))}
          {entries.length === 0 && !error && <Muted>This folder is empty.</Muted>}
        </ul>
      )}
      {openFile && (
        <div className="fa-panel-stack">
          <div className="fa-panel-row">
            <span className="fa-panel-strong">{openFile.path}</span>
            <Button size="sm" variant="ghost" onClick={() => setOpenFile(null)}>Back</Button>
          </div>
          {openFile.binary ? <Muted>Binary file. Not shown.</Muted> : <pre className="fa-preview fa-panel-code">{openFile.content}</pre>}
          {openFile.truncated && <Muted>Showing the first part of a large file.</Muted>}
        </div>
      )}
      <Muted>Read-only. Protected files such as .env are not shown.</Muted>
    </div>
  );
}

// Terminal: owner commands run only inside the bubblewrap sandbox, in the chosen workspace. The daemon audits each run.
export function TerminalTab({ ctx }: { ctx: PanelContext }) {
  const { state, detail } = ctx;
  const [workspaceId, setWorkspaceId] = useState<string>(detail?.session.workspaceId ?? state.workspaces[0]?.id ?? "");

  useEffect(() => {
    if (detail && detail.session.workspaceId !== workspaceId) setWorkspaceId(detail.session.workspaceId);
  }, [detail, workspaceId]);

  if (state.workspaces.length === 0) return <Muted>Add a workspace to open a terminal.</Muted>;
  const workspace = state.workspaces.find((ws) => ws.id === workspaceId) ?? state.workspaces[0];

  return (
    <div className="fa-terminal-tab">
      <div className="fa-terminal-bar">
        <select value={workspace.id} onChange={(e) => setWorkspaceId(e.target.value)} aria-label="Workspace for terminal">
          {state.workspaces.map((ws) => (
            <option key={ws.id} value={ws.id}>{ws.name}</option>
          ))}
        </select>
        <span className="fa-terminal-notice">sandboxed: no network, writes only in this workspace</span>
      </div>
      <TerminalView key={workspace.id} workspaceId={workspace.id} workspaceName={workspace.name} />
    </div>
  );
}

const SIDE_KEY = (workspaceId: string) => `faraday.sidechat.${workspaceId}`;

// Side chat: a secondary session in the same workspace, using the normal session APIs.
export function SideChatTab({ ctx }: { ctx: PanelContext }) {
  const { state, detail, refresh, notify } = ctx;
  const workspaceId = detail?.session.workspaceId ?? state.workspaces[0]?.id ?? "";
  const [sideId, setSideId] = useState<string | null>(null);
  const [side, setSide] = useState<SessionDetail | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const fullAccess = state.preferences.access === "full";

  useEffect(() => {
    if (!workspaceId) return;
    try {
      setSideId(window.localStorage.getItem(SIDE_KEY(workspaceId)));
    } catch {
      setSideId(null);
    }
  }, [workspaceId]);

  useEffect(() => {
    if (!sideId) {
      setSide(null);
      return;
    }
    let cancelled = false;
    const load = () =>
      apiGet<SessionDetail>(`/sessions/${sideId}`)
        .then((result) => {
          if (!cancelled) setSide(result);
        })
        .catch(() => {
          if (!cancelled) setSide(null);
        });
    void load();
    const timer = window.setInterval(() => void load(), 2500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [sideId]);

  const start = async () => {
    if (!workspaceId) return;
    try {
      const session = await apiPost<{ id: string }>("/sessions", { workspaceId, title: "Side chat" });
      window.localStorage.setItem(SIDE_KEY(workspaceId), session.id);
      rememberSideChat(session.id);
      setSideId(session.id);
      await refresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  };

  const send = async () => {
    if (!sideId || !text.trim() || fullAccess) return;
    setBusy(true);
    try {
      await apiPost(`/sessions/${sideId}/messages`, { text, mode: "ask", access: state.preferences.access, route: state.preferences.route });
      setText("");
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusy(false);
    }
  };

  if (!workspaceId) return <Muted>Add a workspace first.</Muted>;
  if (!sideId) {
    return (
      <div className="fa-panel-stack">
        <Muted>A side chat is a second thread in this workspace. It runs in ask mode and shows up in the session list as "Side chat".</Muted>
        <Button size="sm" variant="primary" onClick={() => void start()}>
          Start side chat
        </Button>
      </div>
    );
  }

  const events: FaradayEvent[] = side?.events ?? [];
  const running = side?.runs.some(isRunActive) ?? false;
  return (
    <div className="fa-panel-stack">
      <div className="fa-panel-thread" aria-live="polite">
        {events.map((event) => {
          if (event.type === "turn.started") {
            return (
              <div className="fa-bubble" key={event.seq}>
                {String(event.data.prompt ?? "")}
              </div>
            );
          }
          if (event.type === "assistant.message") {
            return (
              <div className="fa-panel-reply" key={event.seq}>
                <span className="fa-muted fa-small">{fmtTime(event.at)}</span>
                <MarkdownText text={String(event.data.text ?? "")} />
              </div>
            );
          }
          if (event.type === "turn.failed") {
            return <p className="fa-panel-error" key={event.seq}>{String(event.data.error ?? "Side chat turn failed.")}</p>;
          }
          return null;
        })}
        {events.length === 0 && <Muted>No messages yet.</Muted>}
        {side?.approvals
          .filter((a) => a.status === "pending")
          .map((a) => <ApprovalCard key={a.id} approvalId={a.id} state={state} refresh={refresh} notify={notify} />)}
      </div>
      {fullAccess && <Muted>Side chat is paused in Full access. Use the main chat for Full access turns.</Muted>}
      <div className="fa-panel-urlbar">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={running ? "Working…" : "Ask a quick question"}
          aria-label="Side chat message"
          rows={2}
          disabled={fullAccess || running}
        />
        <Button size="sm" variant="primary" disabled={fullAccess || running || busy || !text.trim()} onClick={() => void send()}>
          Send
        </Button>
      </div>
    </div>
  );
}

// Background tasks: run records from the daemon, counted by status. The timer is live for running tasks.
export function TasksTab({ ctx }: { ctx: PanelContext }) {
  const { state } = ctx;
  const active = state.runs.some(isRunActive);
  const now = useNow(active);
  const running = state.runs.filter(isRunActive);
  const finished = state.runs.filter((r) => r.status === "done");
  const failed = state.runs.filter((r) => r.status === "failed");
  const cancelled = state.runs.filter((r) => r.status === "cancelled");
  const rows = [...state.runs].sort((a, b) => b.startedAt - a.startedAt).slice(0, 40);
  return (
    <div className="fa-panel-stack">
      <div className="fa-panel-counts">
        <Badge tone="warn">{running.length} running</Badge>
        <Badge tone="ok">{finished.length} finished</Badge>
        <Badge tone="bad">{failed.length} failed</Badge>
        {cancelled.length > 0 && <Badge tone="neutral">{cancelled.length} cancelled</Badge>}
      </div>
      {rows.length === 0 && <Muted>No runs yet. Tasks appear here as soon as a turn starts.</Muted>}
      <ul className="fa-panel-list">
        {rows.map((run) => {
          const isActive = isRunActive(run);
          const duration = isActive ? now - run.startedAt : (run.finishedAt ?? run.startedAt) - run.startedAt;
          return (
            <li key={run.id} className="fa-panel-task">
              <span className="fa-panel-row">
                <Badge tone={run.status === "done" ? "ok" : run.status === "failed" ? "bad" : isActive ? "warn" : "neutral"}>{run.status}</Badge>
                <span className="fa-small fa-muted">{formatElapsed(duration)}</span>
              </span>
              <span className="fa-small">{run.prompt.slice(0, 90) || "(no prompt)"}</span>
              <span className="fa-muted fa-small">{sessionTitle(state, run.sessionId)} · {timeAgo(run.startedAt)}</span>
              {run.error && <span className="fa-panel-error fa-small">{run.error.slice(0, 160)}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function LogsTab({ ctx }: { ctx: PanelContext }) {
  const entries = ctx.state.audit.slice(-200).reverse();
  if (entries.length === 0) return <Muted>The activity log is empty.</Muted>;
  return (
    <ul className="fa-panel-list fa-panel-logs">
      {entries.map((entry) => (
        <li key={entry.seq}>
          <span className="fa-muted fa-small">{fmtTime(entry.at)}</span> <span className="fa-small fa-panel-strong">{entry.kind}</span>
          <span className="fa-small"> {entry.summary}</span>
        </li>
      ))}
    </ul>
  );
}

// Artifacts: the open session's full artifacts, the same list the session Inspector shows.
export function ArtifactsTab({ ctx }: { ctx: PanelContext }) {
  if (!ctx.detail) return <Muted>Open a session to see its artifacts.</Muted>;
  return <ArtifactsView detail={ctx.detail} />;
}

// Checks: commands and tests the agent ran in the open session, with their output.
export function ChecksTab({ ctx }: { ctx: PanelContext }) {
  if (!ctx.detail) return <Muted>Open a session to see its checks.</Muted>;
  return <ChecksView detail={ctx.detail} />;
}

// Plan: the live plan checklist and any saved plan for the open session.
export function PlanTab({ ctx }: { ctx: PanelContext }) {
  if (!ctx.detail) return <Muted>Open a session to see its plan.</Muted>;
  return <PlanView detail={ctx.detail} />;
}

export function ContextTab({ ctx }: { ctx: PanelContext }) {
  const { detail, state } = ctx;
  if (!detail) return <Muted>Open a session to inspect the context it was given.</Muted>;
  const note = [...detail.events].reverse().find((e) => e.type === "note" && e.data.kind === "context");
  return (
    <div className="fa-panel-stack">
      {note ? (
        <dl className="fa-panel-dl">
          <dt>Tokens</dt>
          <dd>{String(note.data.estimatedTokens ?? "?")} of {String(note.data.budgetTokens ?? "?")}</dd>
          <dt>Compacted</dt>
          <dd>{note.data.compacted ? "yes" : "no"}</dd>
          <dt>Prefix hash</dt>
          <dd className="fa-small">{String(note.data.prefixHash ?? "")}</dd>
          <dt>Skills</dt>
          <dd>{Array.isArray(note.data.skills) && note.data.skills.length > 0 ? (note.data.skills as string[]).join(", ") : "none"}</dd>
          <dt>Knowledge</dt>
          <dd>{Array.isArray(note.data.knowledge) && note.data.knowledge.length > 0 ? (note.data.knowledge as string[]).join(", ") : "none"}</dd>
        </dl>
      ) : (
        <Muted>No context has been compiled in this session yet.</Muted>
      )}
      <RouteBlock detail={detail} />
      <Muted>Routes available: {state.routes.map((r) => `${r.route} → ${r.chosen}`).join(" · ") || "none"}</Muted>
      <Muted>Saved facts: {state.facts.length}. Knowledge documents: {state.knowledge.length}.</Muted>
    </div>
  );
}

export function TabBody({ tab, ctx }: { tab: PanelTab; ctx: PanelContext }) {
  switch (tab) {
    case "changes":
      return <ChangesTab ctx={ctx} />;
    case "checks":
      return <ChecksTab ctx={ctx} />;
    case "plan":
      return <PlanTab ctx={ctx} />;
    case "browser":
      return <BrowserTab />;
    case "files":
      return <FilesTab ctx={ctx} />;
    case "terminal":
      return <TerminalTab ctx={ctx} />;
    case "side":
      return <SideChatTab ctx={ctx} />;
    case "tasks":
      return <TasksTab ctx={ctx} />;
    case "logs":
      return <LogsTab ctx={ctx} />;
    case "artifacts":
      return <ArtifactsTab ctx={ctx} />;
    case "context":
      return <ContextTab ctx={ctx} />;
  }
}

