import { useEffect, useState, type FormEvent } from "react";
import { apiDelete, apiGet, apiPost } from "../api.ts";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, Card, EmptyState, Toggle } from "../ui.tsx";
import {
  APPROVAL_WARNING,
  MAX_TOOL_SERVERS,
  actionsFor,
  approveErrorMessage,
  buildAddBody,
  buildApprovePayload,
  countText,
  splitArgs,
  stateLabel,
  stopAllEnabled,
  validateServerForm,
  type ToolServerStatus,
} from "../toolServers.ts";

interface ServersResponse {
  servers: ToolServerStatus[];
  max: number;
  folder?: string;
}

const ENV_HELP = "Names only. Faraday never stores or shows the values; they are read from your computer's environment when the server starts.";
const LOCATION_HELP =
  "Programs must live outside your home folder (for example /usr/bin or /opt) or in Faraday's mcp-servers folder, because the sandbox hides the rest of your home folder.";

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function errorStatus(err: unknown): number {
  return typeof err === "object" && err !== null && "status" in err ? Number((err as { status?: unknown }).status) : 0;
}

export function ToolServersPanel({ notify }: { notify: NotifyFn }) {
  const [servers, setServers] = useState<ToolServerStatus[]>([]);
  const [loadError, setLoadError] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [approvingId, setApprovingId] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const [stoppingAll, setStoppingAll] = useState(false);
  const [label, setLabel] = useState("");
  const [command, setCommand] = useState("");
  const [argsText, setArgsText] = useState("");
  const [envText, setEnvText] = useState("");
  const [network, setNetwork] = useState(false);
  const [localText, setLocalText] = useState("");
  const [formErrors, setFormErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [folder, setFolder] = useState("");
  const [maxServers, setMaxServers] = useState(MAX_TOOL_SERVERS);

  const parsedArgs = splitArgs(argsText);
  const atLimit = servers.length >= maxServers;
  const anyStarting = servers.some((server) => server.state === "starting");

  const load = async () => {
    try {
      const data = await apiGet<ServersResponse>("/mcp/servers");
      setServers(data.servers);
      setMaxServers(data.max ?? MAX_TOOL_SERVERS);
      setFolder(data.folder ?? "");
      setLoadError("");
    } catch (err) {
      setLoadError(errorMessage(err));
    }
  };

  useEffect(() => {
    void load();
  }, []);

  // While a server is starting, check again every second and a half so Running shows without a reload.
  useEffect(() => {
    if (!anyStarting) return;
    const timer = window.setInterval(() => void load(), 1500);
    return () => window.clearInterval(timer);
  }, [anyStarting]);

  const runAction = async (id: string, path: string) => {
    setBusyId(id);
    try {
      await apiPost(path);
    } catch (err) {
      notify(errorMessage(err), "error");
    } finally {
      setBusyId(null);
      await load();
    }
  };

  const approve = async (server: ToolServerStatus) => {
    const body = buildApprovePayload(server);
    if (body === null) return;
    setBusyId(server.id);
    try {
      await apiPost(`/mcp/servers/${server.id}/approve`, body);
      setApprovingId(null);
      notify(`${server.label} is approved. Press Start to run it.`, "ok");
    } catch (err) {
      const status = errorStatus(err);
      if (status === 409) setApprovingId(null);
      notify(approveErrorMessage(status, errorMessage(err)), "error");
    } finally {
      setBusyId(null);
      await load();
    }
  };

  const setPublic = async (server: ToolServerStatus, value: boolean) => {
    setBusyId(server.id);
    try {
      await apiPost(`/mcp/servers/${server.id}/public`, { public: value });
    } catch (err) {
      notify(errorMessage(err), "error");
    } finally {
      setBusyId(null);
      await load();
    }
  };

  const remove = async (server: ToolServerStatus) => {
    setBusyId(server.id);
    try {
      await apiDelete(`/mcp/servers/${server.id}`);
      setRemovingId(null);
      notify(`${server.label} was removed.`, "ok");
    } catch (err) {
      notify(errorMessage(err), "error");
    } finally {
      setBusyId(null);
      await load();
    }
  };

  const stopAll = async () => {
    setStoppingAll(true);
    try {
      await apiPost("/mcp/stop-all");
      notify("All tool servers are stopped.", "ok");
    } catch (err) {
      notify(errorMessage(err), "error");
    } finally {
      setStoppingAll(false);
      await load();
    }
  };

  const addServer = async (event: FormEvent) => {
    event.preventDefault();
    const form = validateServerForm({ label, command, argsText, envText });
    setFormErrors(form.errors);
    if (form.errors.length > 0) return;
    setSaving(true);
    try {
      await apiPost("/mcp/servers", buildAddBody(form, network, localText));
      setLabel("");
      setCommand("");
      setArgsText("");
      setEnvText("");
      setNetwork(false);
      setLocalText("");
      notify("Server added. Approve it before you start it.", "ok");
    } catch (err) {
      setFormErrors([errorMessage(err)]);
    } finally {
      setSaving(false);
      await load();
    }
  };

  const renderServer = (server: ToolServerStatus) => {
    const state = stateLabel(server);
    const actions = actionsFor(server);
    const busy = busyId === server.id;
    return (
      <article key={server.id} className="fa-tool-server">
        <div className="fa-tool-head">
          <h4 className="fa-tool-name">{server.label}</h4>
          <Badge tone={state.tone}>{state.label}</Badge>
        </div>
        {server.state === "running" && <p className="fa-muted">{`${server.toolCount} ${server.toolCount === 1 ? "tool" : "tools"} available`}</p>}
        {server.state === "stopped" && server.reason && <p className="fa-form-error">{server.reason}</p>}
        {server.approved && (
          <div className="fa-tool-toggle">
            <div>
              <span className="fa-field-title">Results are public</span>
              <p className="fa-muted">
                {server.public
                  ? "What this plugin returns may be sent to online models. Never turn this on for mail, calendar, files or anything personal."
                  : "Off: what this plugin returns stays with the models on your computer."}
              </p>
            </div>
            <Toggle checked={server.public === true} onChange={(next) => void setPublic(server, next)} label={`Results of ${server.label} are public`} disabled={busy} />
          </div>
        )}
        {server.stderrTail.trim() !== "" && <pre className="fa-tool-log">{server.stderrTail}</pre>}

        {approvingId === server.id && (
          <div className="fa-tool-approve">
            <p className="fa-field-title">{`Approve ${server.label}?`}</p>
            <pre className="fa-tool-log">{server.approvalText}</pre>
            {server.envNames !== undefined && (
              <p className="fa-muted">{`Environment variable names: ${server.envNames.length > 0 ? server.envNames.join(", ") : "none"}`}</p>
            )}
            <p className="fa-muted">{APPROVAL_WARNING}</p>
            <div className="fa-form-actions">
              <Button variant="primary" size="sm" disabled={busy} onClick={() => void approve(server)}>
                Approve this version
              </Button>
              <Button size="sm" onClick={() => setApprovingId(null)}>
                Cancel
              </Button>
            </div>
          </div>
        )}

        {removingId === server.id && (
          <div className="fa-tool-approve">
            <p className="fa-muted">{`Remove ${server.label}? Faraday forgets this server. The program on your computer is not deleted.`}</p>
            <div className="fa-form-actions">
              <Button variant="danger" size="sm" disabled={busy} onClick={() => void remove(server)}>
                Remove server
              </Button>
              <Button size="sm" onClick={() => setRemovingId(null)}>
                Keep it
              </Button>
            </div>
          </div>
        )}

        <div className="fa-form-actions">
          {actions.approve && approvingId !== server.id && (
            <Button variant="primary" size="sm" disabled={busy} onClick={() => setApprovingId(server.id)}>
              Approve
            </Button>
          )}
          {actions.start && (
            <Button variant="primary" size="sm" disabled={busy} onClick={() => void runAction(server.id, `/mcp/servers/${server.id}/start`)}>
              Start
            </Button>
          )}
          {actions.stop && (
            <Button size="sm" disabled={busy} onClick={() => void runAction(server.id, `/mcp/servers/${server.id}/stop`)}>
              Stop
            </Button>
          )}
          {actions.remove && (
            <Button variant="subtle" size="sm" disabled={busy} onClick={() => setRemovingId(server.id)}>
              Remove
            </Button>
          )}
        </div>
      </article>
    );
  };

  return (
    <>
      <h2 className="fa-connect-group">Tool servers</h2>
      <Card
        title={countText(servers.length, maxServers)}
        subtitle="Programs you choose that give Faraday extra tools. Nothing starts until you approve it and press Start, and every tool call asks you first."
        actions={
          <Button variant="danger" size="sm" disabled={!stopAllEnabled(servers) || stoppingAll} onClick={() => void stopAll()}>
            Stop all
          </Button>
        }
      >
        {loadError && <p className="fa-form-error">{loadError}</p>}
        {servers.length > 0 && <div className="fa-stack-sm">{servers.map(renderServer)}</div>}
        {servers.length === 0 && !loadError && (
          <EmptyState title="No tool servers yet" text="Add a program below to give Faraday extra tools. Nothing starts until you approve it and press Start." />
        )}
      </Card>

      <Card title="Add a server" subtitle={atLimit ? `${maxServers} servers is the limit. Remove one to add another.` : undefined}>
        <form className="fa-stack-sm" onSubmit={(event) => void addServer(event)} noValidate>
          <p className="fa-small-note">
            {LOCATION_HELP}
            {folder !== "" && (
              <>
                {" "}Faraday's mcp-servers folder is <code className="fa-inline-code">{folder}</code>.
              </>
            )}
          </p>
          <div className="fa-form-grid">
            <label className="fa-field">
              <span>Label</span>
              <input value={label} onChange={(event) => setLabel(event.target.value)} disabled={atLimit} />
            </label>
            <label className="fa-field">
              <span>Command</span>
              <input value={command} onChange={(event) => setCommand(event.target.value)} disabled={atLimit} />
            </label>
            <label className="fa-field fa-field-wide">
              <span>Arguments</span>
              <input value={argsText} onChange={(event) => setArgsText(event.target.value)} disabled={atLimit} />
              {parsedArgs.error !== null && <span className="fa-field-error">{parsedArgs.error}</span>}
            </label>
          </div>
          {parsedArgs.error === null && (command.trim() !== "" || parsedArgs.args.length > 0) && (
            <div className="fa-muted">
              <span>Will run exactly:</span>
              <ul className="fa-tool-argv">
                <li>
                  <code>{command.trim() || "(no command yet)"}</code>
                </li>
                {parsedArgs.args.map((arg, index) => (
                  <li key={`${index}-${arg}`}>
                    <code>{arg === "" ? '""' : arg}</code>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <label className="fa-field">
            <span>Environment variable names</span>
            <input value={envText} onChange={(event) => setEnvText(event.target.value)} disabled={atLimit} />
            <span className="fa-small-note">{ENV_HELP}</span>
          </label>
          <div className="fa-tool-toggle">
            <div>
              <span className="fa-field-title">Allow network access</span>
              <p className="fa-muted">Off by default. Turn it on only if this program needs the internet. It still cannot reach this computer or your network.</p>
            </div>
            <Toggle checked={network} onChange={setNetwork} label="Allow network access" disabled={atLimit} />
          </div>
          {network && (
            <label className="fa-field">
              <span>Local addresses it needs (leave empty for none)</span>
              <input value={localText} onChange={(event) => setLocalText(event.target.value)} disabled={atLimit} placeholder="127.0.0.1:11434" /> {/* placeholder-ok */}
              <span className="fa-small-note">Only these, on this computer or your network. Written as address:port.</span>
            </label>
          )}
          {formErrors.map((text) => (
            <p key={text} className="fa-form-error" role="alert">
              {text}
            </p>
          ))}
          <div className="fa-form-actions">
            <Button type="submit" variant="primary" disabled={atLimit || saving}>
              Add server
            </Button>
          </div>
        </form>
      </Card>
    </>
  );
}
