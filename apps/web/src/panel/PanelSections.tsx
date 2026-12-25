import { useEffect, useMemo, useState } from "react";
import { apiGet } from "../api.ts";
import { Badge, Button, Icon, statusLabel } from "../ui.tsx";
import { helperDisplayState } from "../helperState.ts";
import { canBeUsed, isAppInUse } from "../offered.ts";
import type { PanelContext } from "./shared.ts";
import { diffTotalsByWorkspace, latestArtifacts, sessionTitle } from "./shared.ts";

interface WorkspaceInfo {
  id: string;
  branch: string | null;
  isGit: boolean;
}

// Environment: where Faraday runs, which folders and branches are active, and the summary rows.
export function EnvironmentSection({ ctx }: { ctx: PanelContext }) {
  const { state, navigate, detail } = ctx;
  const [infos, setInfos] = useState<Record<string, WorkspaceInfo>>({});
  const totals = useMemo(() => diffTotalsByWorkspace(state), [state]);
  const outputs = latestArtifacts(state);
  const sessionOutputs = detail ? outputs.filter((a) => a.sessionId === detail.session.id) : [];
  const autoSkills = state.skills.filter((s) => s.enabled && s.autoLoad).length;
  const toReconnect = state.connectors.filter((c) => c.status === "unavailable").length;
  const connected = state.connectors.filter((c) => c.status === "connected").length;

  useEffect(() => {
    let cancelled = false;
    Promise.all(
      state.workspaces.map((ws) =>
        apiGet<WorkspaceInfo>(`/workspaces/${ws.id}/info`).catch(() => ({ id: ws.id, branch: null, isGit: ws.isGit })),
      ),
    ).then((list) => {
      if (cancelled) return;
      setInfos(Object.fromEntries(list.map((info) => [info.id, info])));
    });
    return () => {
      cancelled = true;
    };
  }, [state.workspaces]);

  return (
    <details className="fa-panel-section" open>
      <summary>Environment</summary>
      <div className="fa-panel-stack">
        <div className="fa-panel-row">
          <span>Environment</span>
          <span className="fa-panel-row-end">
            <Badge tone="neutral">Local</Badge>
          </span>
        </div>
        <div className="fa-panel-block-label">Folders and branches</div>
        <ul className="fa-panel-list">
          {state.workspaces.map((ws) => {
            const info = infos[ws.id];
            const diff = totals.get(ws.id);
            return (
              <li key={ws.id} className="fa-panel-row">
                <span className="fa-panel-stack-tight">
                  <span className="fa-small fa-panel-strong">{ws.name}</span>
                  <span className="fa-muted fa-small" title={ws.path}>
                    {info?.isGit === false || !ws.isGit ? "not a git repository" : info?.branch ? `branch ${info.branch}` : "branch unknown"}
                  </span>
                </span>
                <span className="fa-small" title="Totals from diffs Faraday recorded in this workspace">
                  {diff ? <><span className="fa-diff-add">+{diff.added}</span> <span className="fa-diff-del">-{diff.removed}</span></> : <span className="fa-muted">no changes</span>}
                </span>
              </li>
            );
          })}
          {state.workspaces.length === 0 && <li className="fa-muted fa-small">No folders yet.</li>}
        </ul>
        <div className="fa-panel-row">
          <span>Instructions</span>
          <span className="fa-panel-row-end">
            <span className="fa-small fa-muted">{autoSkills} auto-loaded skill(s)</span>
            <Button size="sm" variant="ghost" onClick={() => navigate("library")}>
              Open Library
            </Button>
          </span>
        </div>
        <div className="fa-panel-row">
          <span>Memory</span>
          <span className="fa-small fa-muted">{state.facts.length} fact(s), {state.knowledge.length} document(s)</span>
        </div>
        <div className="fa-panel-row">
          <span>Connectors</span>
          <span className="fa-panel-row-end">
            <span className="fa-small fa-muted">
              {toReconnect} to reconnect · {connected} connected
            </span>
            <Button size="sm" variant="ghost" onClick={() => navigate("connect")}>
              Open Connect
            </Button>
          </span>
        </div>
        <div className="fa-panel-block-label">Outputs</div>
        <ul className="fa-panel-list">
          {(detail ? sessionOutputs : outputs).slice(0, 5).map((a) => (
            <li key={a.id} className="fa-small">
              <Icon name="library" size={14} /> {a.title} <span className="fa-muted">· {sessionTitle(state, a.sessionId)}</span>
            </li>
          ))}
          {(detail ? sessionOutputs : outputs).length === 0 && <li className="fa-muted fa-small">No outputs yet.</li>}
        </ul>
      </div>
    </details>
  );
}

type TileState = "ok" | "attention" | "idle";

interface Tile {
  id: string;
  label: string;
  kind: string;
  state: TileState;
  detail: string;
  body?: string;
  appStatus?: string;
}

// Subagents & apps dock: status tiles for helpers, subagents and wrapped apps. Click a tile to expand it.
export function DockSection({ ctx }: { ctx: PanelContext }) {
  const { state, detail } = ctx;
  const [openId, setOpenId] = useState<string | null>(null);
  // Wrapped apps are only shown here; launching or typing into them stays on the Connect page.

  const tiles: Tile[] = [];
  for (const app of state.wrappedApps.filter(isAppInUse)) {
    const attention = app.status === "blocked";
    tiles.push({
      id: `app-${app.manifest.id}`,
      label: app.manifest.name,
      kind: "app",
      state: attention ? "attention" : app.status === "ready" ? "ok" : "idle",
      detail: `${statusLabel(app.status)} · ${app.grant ? "access allowed" : "no access yet"} · ${app.receipts.length} record(s)`,
      body: app.manifest.policyNote,
      appStatus: app.status,
    });
  }
  for (const helper of state.helpers.filter(canBeUsed)) {
    const shown = helperDisplayState(helper);
    if (shown === "hidden") continue;
    tiles.push({
      id: `helper-${helper.id}`,
      label: helper.name,
      kind: "helper",
      state: shown === "connected" ? "ok" : "attention",
      detail: shown === "connected" ? (helper.signedIn === false ? "not signed in" : "ready to start") : helper.blockedReason ? `Needs check: ${helper.blockedReason}` : "Needs check",
      body: helper.strengths?.join(", "),
    });
  }
  if (detail) {
    detail.events.forEach((event) => {
      if (event.type !== "note") return;
      if (event.data.kind === "subagent") {
        tiles.push({
          id: `sub-${event.seq}`,
          label: `Subagent (${String(event.data.role ?? "helper")})`,
          kind: "subagent",
          state: "ok",
          detail: `${String(event.data.steps ?? 0)} step(s)`,
          body: String(event.data.text ?? ""),
        });
      }
      if (event.data.kind === "helper") {
        const ok = Boolean(event.data.ok);
        tiles.push({
          id: `ext-${event.seq}`,
          label: `External helper ${String(event.data.helper ?? "")}`,
          kind: "helper run",
          state: ok ? "ok" : "attention",
          detail: ok ? "answered" : "did not finish",
          body: String(event.data.output ?? ""),
        });
      }
    });
  }
  const attentionCount = tiles.filter((t) => t.state === "attention").length;

  return (
    <details className="fa-panel-section" open>
      <summary>
        Subagents &amp; apps{" "}
        {attentionCount > 0 && <Badge tone="warn">{attentionCount} need attention</Badge>}
      </summary>
      <div className="fa-panel-stack">
        {tiles.length === 0 && <p className="fa-panel-muted">No helpers, subagents or wrapped apps yet.</p>}
        <div className="fa-panel-tiles">
          {tiles.map((tile) => (
            <div key={tile.id} className={`fa-panel-tile is-${tile.state}`}>
              <button type="button" onClick={() => setOpenId(openId === tile.id ? null : tile.id)} aria-expanded={openId === tile.id}>
                <span className="fa-small fa-panel-strong">{tile.label}</span>
                <span className="fa-muted fa-small">{tile.kind} · {tile.detail}</span>
              </button>
              {tile.appStatus !== undefined && (
                <div className="fa-panel-row">
                  <span className="fa-muted fa-small">Status: {statusLabel(tile.appStatus)}</span>
                  <Button size="sm" onClick={() => ctx.navigate("connect")}>
                    Open in Connect
                  </Button>
                </div>
              )}
              {openId === tile.id && tile.body && <pre className="fa-preview fa-panel-code">{tile.body.slice(0, 4000)}</pre>}
            </div>
          ))}
        </div>
      </div>
    </details>
  );
}
