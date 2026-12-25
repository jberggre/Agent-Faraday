import { useEffect, useMemo, useRef, useState } from "react";
import { showPendingApproval, useFollowChat } from "../useFollowChat.ts";
import { RunActivity } from "../RunActivity.tsx";
import type { ReactNode } from "react";
import { WorkspaceChips } from "./WorkspaceChips.tsx";
import { Starters } from "./Starters.tsx";
import type { Artifact, AttachmentRef, BootstrapState, FaradayEvent, OllamaModelInfo, OwnerQuestion, RouteName, RunMode } from "@faraday/protocol";
import { RUN_MODES, ROUTES } from "@faraday/protocol";
import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from "../api.ts";
import { ApprovalCard } from "../ApprovalCard.tsx";
import { HandoffCard } from "../HandoffCard.tsx";
import { SessionPlanCard } from "../PlanCard.tsx";
import { createPlan, probePlansEnabled } from "../planApi.ts";
import { requestPlan } from "../planTaskFlow.ts";
import type { NotifyFn, Page, SessionDetail } from "../types.ts";
import { SidebarRail, UtilityPanel } from "../panel/UtilityPanel.tsx";
import { sideChatIds } from "../panel/shared.ts";
import { isNoModelError, plainSendError } from "../sendError.ts";
import { sendFirstMessage } from "../firstSend.ts";
import { PendingChips, SentChips, useNoStrayDrops, usePendingFiles, type PendingFiles } from "../Attachments.tsx";
import { usePanelLayout } from "../panel/usePanelLayout.ts";
import { Badge, Button, Card, EmptyState, Icon, MarkdownText, fmtTime, statusTone, timeAgo } from "../ui.tsx";
import { NebulaMark } from "../NebulaMark.tsx";
import { ComposerResizeHandle } from "../ComposerResizeHandle.tsx";
import { PictureCard } from "../pictures/PictureCard.tsx";
import { DeleteChat } from "../DeleteChat.tsx";
import { browserComposerStorage, readStoredComposerHeight, writeStoredComposerHeight } from "../composerSize.ts";

const MODE_LABEL: Record<RunMode, string> = {
  build: "Build",
  plan: "Plan",
  review: "Review",
  ask: "Ask",
  research: "Research",
};

/** Tools that only look. Matches READ_ONLY_TOOLS in packages/kernel/src/serviceTypes.ts. */
const LOOKING_TOOLS = new Set(["fs_read", "fs_read_range", "fs_outline", "fs_search", "fs_list", "git_status", "git_diff", "git_log", "memory_search"]);

const MODE_HELP: Record<RunMode, string> = {
  build: "Build: the agent may change files and run commands, within your access level.",
  plan: "Plan: writes a plan only. It does not edit files.",
  review: "Review: reads the work and reports on it. It does not edit files.",
  ask: "Ask: answers questions about the project. It does not edit files.",
  research: "Research: looks up and summarizes information. It does not edit files.",
};

const ROUTE_LABEL: Record<RouteName, string> = {
  auto: "Auto",
  deep: "Most capable",
  fast: "Quick",
  private: "This computer only",
};

// Plain-words names for the internal tool calls shown in the chat. The raw name stays in the tooltip.
const TOOL_LABEL: Record<string, string> = {
  fs_list: "list files",
  fs_read: "read file",
  fs_search: "search files",
  fs_patch: "edit file",
  fs_write: "write file",
  run_command: "run command",
  run_check: "run check",
  run_background: "start background command",
  git_status: "git status",
  git_diff: "git changes",
  git_log: "Git log",
  web_fetch: "open web page",
  web_search: "search the web",
  memory_search: "search memory",
  update_plan: "update plan",
  ask_owner: "ask you",
};

function str(data: Record<string, unknown>, key: string): string {
  return typeof data[key] === "string" ? String(data[key]) : "";
}

function num(data: Record<string, unknown>, key: string): number | undefined {
  return typeof data[key] === "number" ? Number(data[key]) : undefined;
}

function Composer({
  value,
  onChange,
  onSend,
  onPlan,
  planning,
  onStop,
  stopping,
  placeholder,
  mode,
  setMode,
  route,
  setRoute,
  model,
  models,
  setModel,
  trustPill,
  busy,
  running,
  disabled,
  autoFocus,
  notice,
  noticeActions,
  files,
}: {
  value: string;
  onChange: (next: string) => void;
  onSend: () => void;
  onPlan?: () => void;
  planning?: boolean;
  onStop?: () => void;
  stopping?: boolean;
  placeholder: string;
  mode: RunMode;
  setMode: (mode: RunMode) => void;
  route: RouteName;
  setRoute: (route: RouteName) => void;
  model: string;
  models: OllamaModelInfo[];
  setModel: (model: string) => void;
  trustPill: ReactNode;
  busy: boolean;
  running?: boolean;
  disabled?: boolean;
  autoFocus?: boolean;
  notice?: string | null;
  noticeActions?: ReactNode;
  files: PendingFiles;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  // Height chosen by dragging the top edge. Null keeps the stylesheet default.
  const [height, setHeight] = useState<number | null>(() => readStoredComposerHeight(browserComposerStorage(), window.innerHeight));
  const changeHeight = (next: number | null) => {
    setHeight(next);
    writeStoredComposerHeight(browserComposerStorage(), next);
  };
  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus]);
  return (
    <>
    {notice && <p className="fa-field-error" role="alert">{notice}</p>}
    {notice && noticeActions}
    <div
      className={`fa-composer ${disabled ? "is-disabled" : ""} ${dragging ? "is-dropping" : ""}`}
      onDragOver={(e) => {
        if (disabled || !e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={(e) => {
        setDragging(false);
        if (disabled || e.dataTransfer.files.length === 0) return;
        e.preventDefault();
        files.add(Array.from(e.dataTransfer.files));
      }}
    >
      <ComposerResizeHandle
        currentHeight={() => ref.current?.getBoundingClientRect().height ?? height ?? 0}
        valueNow={height ?? undefined}
        onResize={(next) => changeHeight(next)}
        onReset={() => changeHeight(null)}
      />
      <textarea
        ref={ref}
        style={height == null ? undefined : { height }}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            if (value.trim() && !busy && !disabled && !files.blocked) onSend();
          }
        }}
        onPaste={(e) => {
          // Copied text often carries a picture of itself too. Then the text is what was meant.
          if (e.clipboardData.files.length === 0 || e.clipboardData.types.includes("text/plain")) return;
          e.preventDefault();
          files.add(Array.from(e.clipboardData.files));
        }}
        placeholder={placeholder}
        rows={3}
        disabled={disabled}
        aria-label="Message Faraday"
      />
      <PendingChips files={files} />
      <div className="fa-composer-bar">
        <div className="fa-composer-left">
          <input
            ref={picker}
            type="file"
            multiple
            hidden
            data-testid="attach-input"
            onChange={(e) => {
              files.add(Array.from(e.target.files ?? []));
              e.target.value = "";
            }}
          />
          <button type="button" className="fa-attach-button" onClick={() => picker.current?.click()} disabled={disabled} aria-label="Attach files" title="Attach text, PDF or Word files, or pictures. You can also drop or paste them.">
            <Icon name="clip" size={16} />
          </button>
          <label className="fa-select-wrap" title={MODE_HELP[mode]}>
            <span className="fa-select-label">Mode</span>
            <select value={mode} onChange={(e) => setMode(e.target.value as RunMode)} aria-label="Mode">
              {RUN_MODES.map((item) => (
                <option key={item} value={item} title={MODE_HELP[item]}>
                  {MODE_LABEL[item]}
                </option>
              ))}
            </select>
          </label>
          <label className="fa-select-wrap" title="Model route">
            <span className="fa-select-label">Route</span>
            <select value={route} onChange={(e) => setRoute(e.target.value as RouteName)} aria-label="Route">
              {ROUTES.map((item) => (
                <option key={item} value={item}>
                  {ROUTE_LABEL[item]}
                </option>
              ))}
            </select>
          </label>
          <label className="fa-select-wrap" title="Model that runs on this computer (used by the This computer only route)">
            <span className="fa-select-label">Model</span>
            <select value={model} onChange={(e) => setModel(e.target.value)} aria-label="Model">
              {model && !models.some((item) => item.name === model) && <option value={model}>{model}</option>}
              {models.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          {trustPill}
        </div>
        <div className="fa-composer-right">
          <span className="fa-composer-hint">Enter sends · Shift+Enter new line</span>
          {running && onStop ? (
            <Button variant="danger" size="md" onClick={onStop} disabled={stopping}>
              {stopping ? "Stopping…" : "Stop"} <Icon name="x" size={15} />
            </Button>
          ) : (
            <>
              {onPlan && (
                <Button variant="subtle" size="md" onClick={onPlan} disabled={disabled || busy || !value.trim() || files.items.length > 0} title={files.items.length > 0 ? "Plan task does not take attached files. Use Send." : undefined}>
                  {planning ? "Planning…" : "Plan task"}
                </Button>
              )}
              <Button variant="primary" size="md" onClick={onSend} disabled={disabled || busy || !value.trim() || files.blocked}>
                {busy && !planning ? "Working…" : "Send"} <Icon name="send" size={15} />
              </Button>
            </>
          )}
        </div>
      </div>
      <p className="fa-composer-help" title={MODE_HELP[mode]}>{MODE_HELP[mode]}</p>
    </div>
    </>
  );
}

function ToolCard({ event, finished }: { event: FaradayEvent; finished?: FaradayEvent }) {
  const action = event.data.action as { summary?: string; preview?: { kind?: string; body?: string }; risk?: string; ownerAct?: boolean } | undefined;
  const denied = Boolean(finished?.data.denied);
  const ok = Boolean(finished?.data.ok);
  const pending = !finished;
  const summary = action?.summary ?? str(event.data, "name");
  return (
    <details className={`fa-tool ${pending ? "is-pending" : denied || !ok ? "is-bad" : "is-ok"}`}>
      <summary>
        <span className="fa-tool-icon">
          <Icon name={str(event.data, "name") === "run_command" || str(event.data, "name") === "run_check" ? "terminal" : str(event.data, "name").startsWith("fs_") ? "folder" : "cpu"} size={15} />
        </span>
        <span className="fa-tool-name" title={str(event.data, "name")}>{TOOL_LABEL[str(event.data, "name")] ?? str(event.data, "name")}</span>
        <span className="fa-tool-summary">{summary}</span>
        {pending && <Badge tone="warn">running</Badge>}
        {finished && denied && <Badge tone="bad">denied</Badge>}
        {finished && !denied && ok && (
          <Badge tone="ok">
            done{num(finished.data, "durationMs") !== undefined ? ` · ${num(finished.data, "durationMs")} ms` : ""}
          </Badge>
        )}
        {finished && !denied && !ok && <Badge tone="bad">failed</Badge>}
      </summary>
      <div className="fa-tool-body">
        {action?.preview?.body && (
          <div className="fa-tool-section">
            <span className="fa-eyebrow">{action.preview.kind ?? "preview"}</span>
            <pre className="fa-preview">{action.preview.body}</pre>
          </div>
        )}
        {denied && (
          <div className="fa-tool-section">
            <span className="fa-eyebrow">Why it stopped</span>
            <p>{str(finished?.data ?? {}, "reason")}</p>
          </div>
        )}
        {finished && str(finished.data, "output") && (
          <div className="fa-tool-section">
            <span className="fa-eyebrow">Result</span>
            <pre className="fa-preview">{str(finished.data, "output")}</pre>
          </div>
        )}
      </div>
    </details>
  );
}

function QuestionCard({ question, refresh, notify }: { question: OwnerQuestion; refresh: () => Promise<void>; notify: NotifyFn }) {
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (value: string) => {
    const clean = value.trim();
    if (!clean) return;
    setBusy(true);
    try {
      await apiPost(`/questions/${question.id}/answer`, { answer: clean });
      setAnswer("");
      notify("Answer sent to the run.", "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="fa-approval is-pending fa-question-card" data-question-id={question.id}>
      <div className="fa-approval-head">
        <span className="fa-eyebrow">Question from Faraday</span>
        <Badge tone="gold">waiting for you</Badge>
      </div>
      <p className="fa-question-text">{question.question}</p>
      {question.options && question.options.length > 0 && (
        <div className="fa-form-actions">
          {question.options.map((option) => (
            <Button key={option} variant="subtle" size="sm" disabled={busy} onClick={() => void submit(option)}>
              {option}
            </Button>
          ))}
        </div>
      )}
      <div className="fa-form-actions">
        <input
          value={answer}
          onChange={(e) => setAnswer(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void submit(answer);
          }}
          placeholder="Type your answer…"
          aria-label={`Answer to: ${question.question}`}
        />
        <Button variant="primary" size="sm" disabled={busy || !answer.trim()} onClick={() => void submit(answer)}>
          {busy ? "Sending…" : "Answer"}
        </Button>
      </div>
    </div>
  );
}

export function WorkPage({
  state,
  detail,
  selectedSessionId,
  refresh,
  notify,
  openSession,
  trustPill,
  fullPhrase,
  requestFullAccess,
  navigate,
  openWizard,
}: {
  state: BootstrapState;
  detail: SessionDetail | null;
  selectedSessionId: string | null;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  openSession: (id: string) => void;
  trustPill: ReactNode;
  fullPhrase: string | null;
  requestFullAccess: () => void;
  navigate: (page: Page) => void;
  openWizard: () => void;
}) {
  const prefs = state.preferences;
  const [mode, setMode] = useState<RunMode>(state.config.harness.defaultMode ?? "build");
  const [route, setRoute] = useState<RouteName>(state.config.harness.defaultRoute);
  const [text, setText] = useState("");
  const [landingWorkspace, setLandingWorkspace] = useState<string>(state.workspaces[0]?.id ?? "");
  const [showAdd, setShowAdd] = useState(false);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const beginRename = (id: string, title: string) => {
    setRenamingId(id);
    setRenameDraft(title);
  };
  const saveRename = async (id: string, current: string) => {
    const title = renameDraft.trim();
    setRenamingId(null);
    if (!title || title === current) return;
    try {
      await apiPatch(`/sessions/${id}`, { title });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };
  const [newPath, setNewPath] = useState("");
  const [missingFolder, setMissingFolder] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newPrivate, setNewPrivate] = useState(false);
  const [sending, setSending] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [plansEnabled, setPlansEnabled] = useState(false);
  const [planIdsBySession, setPlanIdsBySession] = useState<Record<string, string>>({});

  useEffect(() => {
    let alive = true;
    void probePlansEnabled().then((enabled) => {
      if (alive) setPlansEnabled(enabled);
    });
    return () => {
      alive = false;
    };
  }, []);
  const [sendNotice, setSendNotice] = useState<string | null>(null);
  // Set by the button under that notice, for this visit only.
  const [allowDemo, setAllowDemo] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const layout = usePanelLayout();
  useNoStrayDrops();
  const chatKey = detail?.session.id ?? "new";
  const timelineRef = useFollowChat(detail?.session.id);

  useEffect(() => {
    if (!landingWorkspace && state.workspaces[0]) setLandingWorkspace(state.workspaces[0].id);
  }, [landingWorkspace, state.workspaces]);

  useEffect(() => {
    const lastMode = detail?.runs?.at(-1)?.mode;
    if (lastMode) setMode(lastMode);
  }, [detail?.session.id]);

  const lastPrompt = detail ? [...detail.events].reverse().find((event) => event.type === "turn.started") : undefined;
  // A finished Build run that changed and ran nothing just answered a question: there is no plan to carry out.
  const onlyAnswered = (runId?: string): boolean =>
    detail?.runs.some((run) => run.id === runId && run.status === "done" && run.mode === "build") === true &&
    !detail.events.some((e) => e.runId === runId && e.type === "tool.requested" && !LOOKING_TOOLS.has(String(e.data.name)));
  const activeRun = useMemo(() => {
    if (!detail) return undefined;
    return [...detail.runs].reverse().find((run) => !["done", "failed", "cancelled"].includes(run.status));
  }, [detail]);
  const pendingApproval = detail ? detail.approvals.find((a) => a.status === "pending") : undefined;
  const busy = Boolean(activeRun) || sending || planning;
  const workspace = detail ? state.workspaces.find((w) => w.id === detail.session.workspaceId) : undefined;

  const stopRun = async (runId: string) => {
    setStopping(true);
    try {
      await apiPost(`/runs/${runId}/cancel`);
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setStopping(false);
    }
  };

  const changeRoute = async (next: RouteName) => {
    setRoute(next);
    try {
      await apiPut("/route", { route: next });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  // Installed local models for the composer dropdown. Saving sets the default local model.
  const [localModels, setLocalModels] = useState<OllamaModelInfo[]>([]);
  const [localModel, setLocalModel] = useState(state.config.models.localModel);
  useEffect(() => {
    apiGet<{ models: OllamaModelInfo[] }>("/models/local")
      .then((result) => setLocalModels(result.models.filter((m) => !/embed/i.test(m.name))))
      .catch(() => setLocalModels([]));
  }, []);
  useEffect(() => {
    setLocalModel(state.config.models.localModel);
  }, [state.config.models.localModel]);
  const files = usePendingFiles(chatKey, { route, workspaceId: detail?.session.workspaceId ?? (landingWorkspace || (state.workspaces[0]?.id ?? "")), model: localModel });
  const changeModel = async (next: string) => {
    setLocalModel(next);
    try {
      await apiPut("/models/local", { localModel: next });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const noModelActions = isNoModelError(sendNotice) ? (
    <div className="fa-form-actions">
      <Button variant="primary" size="sm" onClick={openWizard}>
        Choose a model
      </Button>
      <Button
        size="sm"
        onClick={() => {
          setAllowDemo(true);
          setSendNotice("The Demo model will answer from now on. It gives fixed replies and can only fix the sample project. Send your message again.");
        }}
      >
        Try the Demo model
      </Button>
    </div>
  ) : null;

  const send = async (sessionId: string, content: string, sendMode: RunMode = mode, attachments: string[] = []) => {
    if (!content.trim()) return;
    if (prefs.access === "full" && !fullPhrase) {
      requestFullAccess();
      notify("Full access needs the typed confirmation phrase for each tab.", "info");
      return;
    }
    setSending(true);
    try {
      await apiPost(`/sessions/${sessionId}/messages`, {
        text: content,
        mode: sendMode,
        access: prefs.access,
        route,
        allowDemo,
        attachments,
        confirmFull: prefs.access === "full" ? fullPhrase ?? undefined : undefined,
      });
      if (attachments.length > 0 && attachments === files.ids) files.sent(sessionId);
      // Try again and Carry out send other text: a half-typed message stays.
      setText((typed) => (typed === content ? "" : typed));
      setSendNotice(null);
      await refresh();
    } catch (error) {
      setSendNotice(plainSendError(error instanceof Error ? error.message : String(error)));
    } finally {
      setSending(false);
    }
  };

  const planTask = async (sessionId: string, content: string) => {
    setPlanning(true);
    try {
      const result = await requestPlan(content, sessionId, createPlan);
      if (result.ok) {
        setPlanIdsBySession((prev) => ({ ...prev, [sessionId]: result.plan.id }));
        setText("");
        setSendNotice(null);
      } else {
        setSendNotice(result.error);
      }
    } finally {
      setPlanning(false);
    }
  };

  const createSessionFor = async (workspaceId: string): Promise<string | null> => {
    try {
      const session = await apiPost<{ id: string }>("/sessions", { workspaceId });
      await refresh();
      return session.id;
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
      return null;
    }
  };

  const startNewSession = async (workspaceId: string): Promise<void> => {
    const id = await createSessionFor(workspaceId);
    if (id) {
      openSession(id);
      setText("");
    }
  };

  const addWorkspace = async (create = false) => {
    if (!newPath.trim()) return;
    setMissingFolder(null);
    try {
      const ws = await apiPost<{ id: string }>("/workspaces", { path: newPath.trim(), name: newName.trim() || undefined, private: newPrivate, create });
      setLandingWorkspace(ws.id);
      // The next job belongs to the new project, so leave whatever chat is open.
      if (selectedSessionId) openSession("");
      setShowAdd(false);
      setNewPath("");
      setNewName("");
      setNewPrivate(false);
      await refresh();
      notify("Workspace added.", "ok");
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (message.startsWith("Folder does not exist: ")) setMissingFolder(message.slice("Folder does not exist: ".length));
      else notify(message, "error");
    }
  };

  const createFolderAsk = missingFolder && (
    <div className="fa-create-folder">
      <p className="fa-small">{missingFolder} does not exist yet. Create this folder?</p>
      <div className="fa-form-actions">
        <Button variant="primary" size="sm" onClick={() => void addWorkspace(true)}>
          Create folder
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setMissingFolder(null)}>
          No
        </Button>
      </div>
    </div>
  );

  const removeWorkspace = async (ws: { id: string; name: string; path: string }) => {
    if (!window.confirm(`Take “${ws.name}” off this list? Its files and chats stay as they are. To bring it back, add the folder again: ${ws.path}`)) return;
    try {
      await apiDelete(`/workspaces/${ws.id}`);
      if (landingWorkspace === ws.id) setLandingWorkspace(state.workspaces.find((other) => other.id !== ws.id)?.id ?? "");
      await refresh();
      notify(`${ws.name} is off the list. Its files were not touched.`, "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const revert = async (runId: string) => {
    try {
      const result = await apiPost<{ restored: number; skipped: string[] }>(`/runs/${runId}/revert`);
      notify(`Reverted ${result.restored} file(s).${result.skipped.length ? ` Skipped: ${result.skipped.join("; ")}` : ""}`, "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const buildPlan = async (planText: string) => {
    if (!detail) return;
    if (prefs.access === "full" && !fullPhrase) {
      requestFullAccess();
      notify("Full access needs the typed confirmation phrase for each tab.", "info");
      return;
    }
    setSending(true);
    try {
      await apiPost(`/sessions/${detail.session.id}/messages`, {
        text: `Build this plan:\n\n${planText}`,
        mode: "build",
        access: prefs.access,
        route,
        allowDemo,
        confirmFull: prefs.access === "full" ? fullPhrase ?? undefined : undefined,
      });
      notify("Plan sent to Build.", "ok");
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setSending(false);
    }
  };

  const toolsFinished = useMemo(() => {
    const map = new Map<string, FaradayEvent>();
    for (const event of detail?.events ?? []) {
      if (event.type === "tool.finished" && typeof event.data.toolCallId === "string") map.set(event.data.toolCallId, event);
    }
    return map;
  }, [detail]);

  const latestPlanIndex = useMemo(() => {
    let index = -1;
    (detail?.events ?? []).forEach((event, i) => {
      if (event.type === "plan.updated") index = i;
    });
    return index;
  }, [detail]);

  const hiddenSideChats = sideChatIds();
  const sessionsWithWorkspace = state.sessions
    .filter((session) => !hiddenSideChats.has(session.id) || session.id === selectedSessionId)
    .map((session) => ({
      session,
      workspace: state.workspaces.find((w) => w.id === session.workspaceId),
    }));

  return (
    <div className={`fa-work ${layout.leftCollapsed ? "is-left-collapsed" : ""}`}>
      <SidebarRail layout={layout} />
      <button type="button" className="fa-mobile-sessions-toggle" onClick={() => setSidebarOpen((s) => !s)}>
        <Icon name="work" size={15} /> Sessions {sidebarOpen ? "▴" : "▾"}
      </button>
      <aside className={`fa-sessions ${sidebarOpen ? "is-open" : ""}`}>
        <div className="fa-sessions-head">
          <span className="fa-eyebrow">Workspaces</span>
          <button type="button" className="fa-icon-button" title="Hide sidebar (Ctrl+\)" aria-label="Hide sidebar" onClick={layout.toggleLeft}>
            <Icon name="chevron" size={16} />
          </button>
          <button type="button" className="fa-icon-button" title="Add workspace" onClick={() => setShowAdd((s) => !s)}>
            <Icon name="plus" size={16} />
          </button>
        </div>
        <div className="fa-workspace-list">
          {state.workspaces.map((ws) => (
            <div className="fa-workspace-row" key={ws.id}>
              <button
                type="button"
                className={`fa-workspace-item ${landingWorkspace === ws.id ? "is-active" : ""}`}
                onClick={() => {
                  setLandingWorkspace(ws.id);
                  if (selectedSessionId) openSession("");
                }}
                title={ws.path}
              >
                <Icon name="folder" size={15} />
                <span className="fa-row-main">
                  <strong>{ws.name}</strong>
                  {ws.private && <span className="fa-muted fa-small">Private</span>}
                </span>
              </button>
              <button type="button" className="fa-icon-button fa-session-edit" title="Remove from this list" aria-label={`Remove ${ws.name} from this list`} onClick={() => void removeWorkspace(ws)}>
                <Icon name="x" size={14} />
              </button>
            </div>
          ))}
          {state.workspaces.length === 0 && <p className="fa-muted fa-small">No workspace yet. Add one to begin.</p>}
        </div>
        {showAdd && (
          <div className="fa-add-form">
            <input placeholder="Folder path, e.g. ~/Documents" value={newPath} onChange={(e) => { setNewPath(e.target.value); setMissingFolder(null); }} aria-label="Workspace path" /> {/* placeholder-ok: visible input hint */}
            <input placeholder="Name (optional)" value={newName} onChange={(e) => setNewName(e.target.value)} aria-label="Workspace name" />
            <label className="fa-check-line">
              <input type="checkbox" checked={newPrivate} onChange={(e) => setNewPrivate(e.target.checked)} /> Private project
            </label>
            <div className="fa-form-actions">
              <Button variant="primary" size="sm" onClick={() => void addWorkspace()}>
                Add
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setShowAdd(false)}>
                Cancel
              </Button>
            </div>
            {createFolderAsk}
          </div>
        )}
        <div className="fa-sessions-head fa-sessions-head-second">
          <span className="fa-eyebrow">Sessions</span>
          <button
            type="button"
            className="fa-icon-button"
            title="New session"
            disabled={!landingWorkspace && !state.workspaces[0]}
            onClick={() => void startNewSession(landingWorkspace || state.workspaces[0]?.id || "")}
          >
            <Icon name="plus" size={16} />
          </button>
        </div>
        <div className="fa-session-list">
          {sessionsWithWorkspace.map(({ session, workspace: ws }) => {
            const isActive = state.runs.some((r) => r.sessionId === session.id && !["done", "failed", "cancelled"].includes(r.status));
            return (
              <div key={session.id} className={`fa-session-item ${selectedSessionId === session.id ? "is-active" : ""}`}>
                {renamingId === session.id ? (
                  <input
                    className="fa-session-rename"
                    aria-label="Session title"
                    autoFocus
                    maxLength={120}
                    value={renameDraft}
                    onChange={(e) => setRenameDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        void saveRename(session.id, session.title);
                      } else if (e.key === "Escape") {
                        e.preventDefault();
                        setRenamingId(null);
                      }
                    }}
                    onBlur={() => setRenamingId(null)}
                  />
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        openSession(session.id);
                        setSidebarOpen(false);
                      }}
                      onDoubleClick={() => beginRename(session.id, session.title)}
                    >
                      {isActive && <span className="fa-live-dot" />}
                      <span className="fa-row-main">
                        <strong>{session.title}</strong>
                        <span className="fa-muted fa-small">
                          {ws?.name ?? "Workspace"} · {timeAgo(session.updatedAt)}
                        </span>
                      </span>
                    </button>
                    <button type="button" className="fa-icon-button fa-session-edit" title="Rename session" aria-label={`Rename ${session.title}`} onClick={() => beginRename(session.id, session.title)}>
                      <Icon name="pencil" size={14} />
                    </button>
                  </>
                )}
              </div>
            );
          })}
          {sessionsWithWorkspace.length === 0 && <p className="fa-muted fa-small">A session is one conversation with its own checkpoints, approvals and receipts.</p>}
        </div>
        {!state.server.sandbox.proven && (
          <div className="fa-sessions-foot">
            <Badge tone="warn">Sandbox not working</Badge>
          </div>
        )}
      </aside>

      <main className="fa-work-main">
        {!selectedSessionId || !detail ? (
          <div className="fa-landing">
            <div className="fa-landing-inner">
              <div className="fa-landing-mark">
                <NebulaMark
                  width={64}
                  height={26}
                  fontPx={6.5}
                  mood="idle"
                  persona={prefs.companion}
                  reducedMotion={prefs.reducedMotion}
                  label="Faraday, ready"
                  className="fa-landing-nebula"
                />
              </div>
              <p className="fa-eyebrow">Work · {prefs.depth} depth</p>
              <h1>What can I help with?</h1>
              <p className="fa-landing-text">
                Plans, letters, lists, your files or code. Faraday works in the folder you pick below, shows every change and keeps the receipts.
              </p>
              {state.workspaces.length === 0 ? (
                <Card title="Add a workspace" subtitle="Point Faraday at a folder on this machine.">
                  <div className="fa-add-form fa-add-form-inline">
                    <input placeholder="Folder path" value={newPath} onChange={(e) => { setNewPath(e.target.value); setMissingFolder(null); }} aria-label="Workspace path" /> {/* placeholder-ok: visible input hint */}
                    <input placeholder="Name (optional)" value={newName} onChange={(e) => setNewName(e.target.value)} aria-label="Workspace name" />
                    <Button variant="primary" size="sm" onClick={() => void addWorkspace()}>
                      Add workspace
                    </Button>
                    {createFolderAsk}
                  </div>
                </Card>
              ) : (
                <>
                  <WorkspaceChips
                    workspaces={state.workspaces}
                    selectedId={landingWorkspace}
                    onSelect={setLandingWorkspace}
                    onAdd={() => setShowAdd((s) => !s)}
                  />
                  {/* Landing composer has no active sessionId yet until the first message creates one, so onPlan is omitted. */}
                  <Composer
                    value={text}
                    onChange={(next) => {
                      setText(next);
                      setSendNotice(null);
                    }}
                    notice={sendNotice}
                noticeActions={noModelActions}
                    onSend={() => {
                      void (async () => {
                        const wsId = landingWorkspace || state.workspaces[0]?.id;
                        if (!wsId) return;
                        setSending(true);
                        try {
                          const result = await sendFirstMessage({
                            create: () => apiPost<{ id: string }>("/sessions", { workspaceId: wsId }),
                            post: (sessionId) =>
                              apiPost(`/sessions/${sessionId}/messages`, {
                                text,
                                mode,
                                access: prefs.access,
                                route,
                                allowDemo,
                                attachments: files.ids,
                                confirmFull: prefs.access === "full" ? fullPhrase ?? undefined : undefined,
                              }),
                            discard: (sessionId) => apiDelete(`/sessions/${sessionId}`),
                          });
                          if (result.ok) {
                            files.sent("new");
                            setText("");
                            setSendNotice(null);
                            openSession(result.id);
                          } else {
                            // The text stays in the box. The session created for this send was discarded if it was empty.
                            setSendNotice(plainSendError(result.error));
                            await refresh();
                          }
                        } finally {
                          setSending(false);
                        }
                      })();
                    }}
                    placeholder={`Ask in “${state.workspaces.find((w) => w.id === landingWorkspace)?.name ?? state.workspaces[0]?.name ?? "workspace"}” — try “Plan a week of dinners”`} // placeholder-ok: visible input hint
                    mode={mode}
                    setMode={setMode}
                    route={route}
                    setRoute={(next) => void changeRoute(next)}
                    model={localModel}
                    models={localModels}
                    setModel={(next) => void changeModel(next)}
                    trustPill={trustPill}
                    busy={sending}
                    disabled={prefs.access === "full" && !fullPhrase}
                    autoFocus
                    files={files}
                  />
                  <Starters onPick={(next) => { setText(next); setSendNotice(null); }} />
                  <p className="fa-muted fa-small fa-landing-folder">Files are saved in {(state.workspaces.find((w) => w.id === landingWorkspace) ?? state.workspaces[0])?.path}</p>
                  <p className="fa-landing-note">
                    <Icon name="shield" size={14} /> {prefs.access === "ask" ? "Ask first: every write or command waits for your approval." : prefs.access === "auto" ? "Auto mode: routine sandboxed steps run; risky steps still ask." : "Full mode is on for this chat window. Protected files and sensitive actions still need you."}
                  </p>
                </>
              )}
            </div>
          </div>
        ) : (
          <div className="fa-session-view">
            <header className="fa-session-head">
              <div>
                <p className="fa-eyebrow">{workspace?.name ?? "Workspace"} · {MODE_LABEL[mode]} · {ROUTE_LABEL[route]}</p>
                <h1>{detail.session.title}</h1>
              </div>
              <div className="fa-session-head-right">
                {activeRun ? (
                  <Badge tone={pendingApproval ? "gold" : "warn"}>
                    {pendingApproval ? "waiting for you" : activeRun.status.replace("_", " ")}
                  </Badge>
                ) : (
                  <Badge tone="neutral">ready</Badge>
                )}
                {detail.events.some((e) => e.type !== "session.created") && (
                  <Button variant="subtle" size="sm" onClick={() => void startNewSession(detail.session.workspaceId)}>
                    <Icon name="plus" size={14} /> New session
                  </Button>
                )}
              </div>
            </header>

            <div className="fa-session-columns">
              <div className="fa-timeline" ref={timelineRef}>
                {!detail.events.some((e) => e.type !== "session.created") && (
                  <EmptyState icon="work" title="Say what you need" text="Faraday will show its plan, each tool step, approvals, and the result." />
                )}
                {detail.events.map((event, index) => {
                  if (event.type === "session.created") return null;
                  if (event.type === "turn.started") {
                    return (
                      <div className="fa-msg fa-msg-user" key={event.seq}>
                        <div className="fa-msg-meta">
                          <span>You</span>
                          <span>{fmtTime(event.at)}</span>
                          <Badge tone="neutral">{String(event.data.mode ?? "build")}</Badge>
                          <Badge tone={event.data.route === "private" ? "info" : "neutral"}>{String(event.data.route ?? "auto")}</Badge>
                        </div>
                        <div className="fa-bubble">{String(event.data.prompt ?? "")}</div>
                        <SentChips refs={(event.data.attachments as AttachmentRef[] | undefined) ?? []} kept={detail.attachments ?? []} onRemoved={() => void refresh()} />
                      </div>
                    );
                  }
                  if (event.type === "assistant.delta") {
                    if (index > 0 && detail.events[index - 1]?.type === "assistant.delta") return null;
                    const rest = detail.events.slice(index);
                    if (rest.some((item) => item.type !== "assistant.delta")) return null;
                    const liveText = rest.map((item) => str(item.data, "text")).join("");
                    return (
                      <div className="fa-msg fa-msg-assistant is-streaming" key={event.seq}>
                        <div className="fa-msg-meta">
                          <span className="fa-assistant-mark"><Icon name="spark" size={14} /></span>
                          <strong>Faraday</strong>
                          <span>{str(event.data, "model")}</span>
                          <Badge tone="warn">streaming</Badge>
                        </div>
                        <div className="fa-assistant-bubble">
                          <MarkdownText text={liveText} />
                        </div>
                      </div>
                    );
                  }
                  if (event.type === "plan.updated") {
                    if (index !== latestPlanIndex || onlyAnswered(event.runId)) return null;
                    const items = Array.isArray(event.data.items) ? (event.data.items as string[]) : [];
                    const rawSteps = Array.isArray(event.data.steps) ? (event.data.steps as Array<{ title?: string; status?: string }>) : [];
                    const steps = rawSteps.length > 0 ? rawSteps.map((step) => ({ title: step.title ?? "", status: step.status ?? "pending" })) : items.map((title) => ({ title, status: "pending" }));
                    const planArtifact = [...detail.artifacts].reverse().find((a) => a.kind === "plan");
                    const planText = planArtifact?.body ?? [str(event.data, "goal"), ...steps.map((step) => `- [${step.status}] ${step.title}`)].filter(Boolean).join("\n");
                    const hasPlanArtifact = detail.artifacts.some((a) => a.kind === "plan");
                    return (
                      <div className="fa-plan" key={event.seq}>
                        <span className="fa-eyebrow">Plan{str(event.data, "goal") ? ` · ${str(event.data, "goal")}` : ""}</span>
                        {steps.map((step, i) => (
                          <div className="fa-plan-line" key={i}>
                            <span className="fa-plan-dot" />
                            {step.status !== "pending" && <Badge tone={step.status === "done" ? "ok" : "warn"}>{step.status}</Badge>}
                            {step.title}
                          </div>
                        ))}
                        {hasPlanArtifact && <span className="fa-muted fa-small">Plan artifact saved under Outputs in the side panel.</span>}
                        {!activeRun && steps.length > 0 && (
                          <div className="fa-form-actions">
                            <Button variant="primary" size="sm" disabled={busy} onClick={() => void buildPlan(planText)}>
                              Carry out this plan
                            </Button>
                            <span className="fa-muted fa-small">Starts a Build run in this chat with the plan above. Build lets the agent edit files.</span>
                          </div>
                        )}
                      </div>
                    );
                  }
                  if (event.type === "note") {
                    const kind = str(event.data, "kind");
                    if (kind === "route") {
                      return (
                        <div className="fa-note" key={event.seq}>
                          <Icon name="cpu" size={14} />
                          <span>
                            <strong>{str(event.data, "model")}</strong> ({str(event.data, "modelKind")}) · {str(event.data, "reason")}
                          </span>
                        </div>
                      );
                    }
                    if (kind === "attachments" || kind === "personal") {
                      return (
                        <div className="fa-note" key={event.seq}>
                          <Icon name={kind === "personal" ? "shield" : "clip"} size={14} />
                          <span className="fa-note-lines">{str(event.data, "text")}</span>
                        </div>
                      );
                    }
                    if (kind === "picture-progress") {
                      const body = JSON.stringify({ id: str(event.data, "id"), prompt: str(event.data, "prompt"), state: "running", workflow: "", width: 0, height: 0, seconds: 0 });
                      return <PictureCard key={event.seq} title={str(event.data, "prompt")} body={body} sessionId={detail.session.id} />;
                    }
                    if (kind === "fallback" || kind === "fence") {
                      return (
                        <div className={`fa-note ${kind === "fence" ? "fa-note-warn" : ""}`} key={event.seq}>
                          <Icon name={kind === "fence" ? "shield" : "alert"} size={14} />
                          <span>{str(event.data, "text")}</span>
                        </div>
                      );
                    }
                    if (kind === "context") {
                      const skills = Array.isArray(event.data.skills) ? (event.data.skills as string[]) : [];
                      const docs = Array.isArray(event.data.knowledge) ? (event.data.knowledge as string[]) : [];
                      return (
                        <div className="fa-note fa-note-quiet" key={event.seq}>
                          <Icon name="book" size={14} />
                          <span>
                            Context prepared: ~{String(event.data.estimatedTokens ?? "?")} of {String(event.data.budgetTokens ?? "?")} tokens (a token is a short piece of text)
                            {event.data.compacted ? " · shortened" : ""} · fixed part {str(event.data, "prefixHash").slice(0, 10)}
                            {skills.length > 0 ? ` · skills ${skills.join(", ")}` : " · no active skills"}
                            {docs.length > 0 ? ` · docs ${docs.join(", ")}` : ""}
                          </span>
                        </div>
                      );
                    }
                    if (kind === "subagent") {
                      return (
                        <details className="fa-note fa-note-quiet" key={event.seq}>
                          <summary>
                            <Icon name="cpu" size={14} />
                            <span>
                              Subagent ({str(event.data, "role")}) · {String(event.data.steps ?? 0)} step(s) · {str(event.data, "prompt")}
                            </span>
                          </summary>
                          <pre className="fa-preview">{str(event.data, "text")}</pre>
                        </details>
                      );
                    }
                    if (kind === "notes") {
                      return (
                        <details className="fa-note fa-note-quiet" key={event.seq}>
                          <summary><Icon name="book" size={14} /><span>Faraday wrote down what it learned so far</span></summary>
                          <pre className="fa-preview">{str(event.data, "text")}</pre>
                        </details>
                      );
                    }
                    if (kind === "helper") {
                      const ok = Boolean(event.data.ok);
                      const applied = Array.isArray(event.data.appliedFiles) ? (event.data.appliedFiles as string[]) : [];
                      const skipped = Array.isArray(event.data.skipped) ? (event.data.skipped as string[]) : [];
                      return (
                        <details className={`fa-note ${ok ? "fa-note-quiet" : "fa-note-warn"}`} key={event.seq}>
                          <summary>
                            <Icon name="plug" size={14} />
                            <span>
                              External helper {str(event.data, "helper")} · {str(event.data, "mode")} · {ok ? "answered" : "failed"} · {String(event.data.durationMs ?? 0)} ms
                              {applied.length > 0 ? ` · applied ${applied.length} file(s)` : ""}
                            </span>
                          </summary>
                          {str(event.data, "detail") && <p className="fa-small-note">{str(event.data, "detail")}</p>}
                          {applied.length > 0 && <p className="fa-small-note">Applied with checkpoints: {applied.join(", ")}</p>}
                          {skipped.length > 0 && <p className="fa-small-note">Skipped: {skipped.join("; ")}</p>}
                          <pre className="fa-preview">{str(event.data, "output")}</pre>
                        </details>
                      );
                    }
                    return null;
                  }
                  if (event.type === "tool.requested") {
                    const toolCallId = str(event.data, "toolCallId");
                    return <ToolCard key={event.seq} event={event} finished={toolsFinished.get(toolCallId)} />;
                  }
                  if (event.type === "tool.finished" || event.type === "tool.started") return null;
                  if (event.type === "approval.requested") {
                    const approvalId = str(event.data, "approvalId");
                    return (
                      <ApprovalCard
                        key={event.seq}
                        approvalId={approvalId}
                        state={state}
                        refresh={refresh}
                        notify={notify}
                        reason={str(event.data, "reason")}
                        alternative={str(event.data, "alternative")}
                      />
                    );
                  }
                  if (event.type === "approval.decided") return null;
                  if (event.type === "question.asked") {
                    const question = event.data.question as OwnerQuestion | undefined;
                    if (!question) return null;
                    const answeredInEvents = detail.events.some((item) => item.type === "question.answered" && item.data.questionId === question.id);
                    const stored = detail.questions?.find((item) => item.id === question.id);
                    if (answeredInEvents || stored?.status === "answered" || stored?.status === "cancelled") return null;
                    return <QuestionCard key={event.seq} question={question} refresh={refresh} notify={notify} />;
                  }
                  if (event.type === "question.answered") return null;
                  if (event.type === "assistant.message") {
                    return (
                      <div className="fa-msg fa-msg-assistant" key={event.seq}>
                        <div className="fa-msg-meta">
                          <span className="fa-assistant-mark"><Icon name="spark" size={14} /></span>
                          <strong>Faraday</strong>
                          <span>{str(event.data, "model")}</span>
                          <span>{fmtTime(event.at)}</span>
                        </div>
                        <div className="fa-assistant-bubble">
                          <MarkdownText text={str(event.data, "text")} />
                        </div>
                      </div>
                    );
                  }
                  if (event.type === "turn.finished" || event.type === "receipt.issued") {
                    if (event.type === "receipt.issued") return null;
                    return (
                      <div className="fa-receipt" key={event.seq}>
                        <Icon name="shield" size={14} />
                        <span>
                          Finished: {String(event.data.status ?? "done")} with {str(event.data, "model")} · {String(event.data.steps ?? 0)} step(s) · ${Number(event.data.costUsd ?? 0).toFixed(2)}
                        </span>
                      </div>
                    );
                  }
                  if (event.type === "turn.failed" || event.type === "turn.cancelled") {
                    return (
                      <div className="fa-error-card" key={event.seq}>
                        <Icon name="alert" size={16} />
                        <div>
                          <strong>Run stopped</strong>
                          <p>{str(event.data, "error") || "The run was cancelled."}</p>
                          {event.type === "turn.failed" && !event.data.cancelled && !activeRun && lastPrompt && event.seq > lastPrompt.seq && (
                            <Button variant="primary" size="sm" disabled={busy} onClick={() => void send(detail.session.id, String(lastPrompt.data.prompt ?? ""), mode, ((lastPrompt.data.attachments as AttachmentRef[] | undefined) ?? []).map((ref) => ref.id).filter((id) => detail.attachments?.includes(id)))}>
                              Try again
                            </Button>
                          )}
                        </div>
                      </div>
                    );
                  }
                  if (event.type === "artifact.created") {
                    const artifact = event.data.artifact as Artifact | undefined;
                    if (!artifact || artifact.kind === "diff" || artifact.kind === "plan") return null;
                    // Cast: "picture" is not in every build of the protocol's Artifact kinds.
                    if ((artifact.kind as string) === "picture") return <PictureCard key={event.seq} title={artifact.title} body={artifact.body} sessionId={detail.session.id} />;
                    return (
                      <div className="fa-note fa-note-quiet" key={event.seq}>
                        <Icon name="library" size={14} />
                        <span>Artifact saved: {artifact.kind} · {artifact.title} (see the side panel)</span>
                      </div>
                    );
                  }
                  return null;
                })}
                {activeRun && !pendingApproval && (
                  <div className="fa-working">
                    <span className="fa-working-dots">
                      <span />
                      <span />
                      <span />
                    </span>
                    {activeRun.status === "awaiting_approval" ? "Waiting for your approval…" : <RunActivity events={detail.events} runId={activeRun.id} />}
                  </div>
                )}
                {pendingApproval && !detail.events.some((e) => e.type === "approval.requested" && e.data.approvalId === pendingApproval.id) && (
                  <ApprovalCard approvalId={pendingApproval.id} state={state} refresh={refresh} notify={notify} />
                )}
                <SessionPlanCard sessionId={detail.session.id} planId={planIdsBySession[detail.session.id] ?? detail.planId} notify={notify} />
                {(detail.questions ?? [])
                  .filter((question) => question.status === "pending" && !detail.events.some((e) => e.type === "question.asked" && (e.data.question as { id?: string } | undefined)?.id === question.id))
                  .map((question) => (
                    <QuestionCard key={question.id} question={question} refresh={refresh} notify={notify} />
                  ))}
                {!activeRun && detail.events.some((e) => e.type === "note" && (e.data.kind === "personal" || (e.data.kind === "route" && e.data.private === true))) && (
                  <DeleteChat key={detail.session.id} sessionId={detail.session.id} notify={notify} onGone={() => { openSession(""); void refresh(); }} />
                )}
                <HandoffCard sessionId={detail.session.id} runs={detail.runs} refresh={refresh} notify={notify} navigate={navigate} />
              </div>
            </div>

            <div className="fa-composer-dock">
              {pendingApproval && (
                <button type="button" className="fa-dock-note" onClick={() => showPendingApproval()}>
                  <Icon name="shield" size={14} /> An action is waiting for your decision. Show it
                </button>
              )}
              <Composer
                value={text}
                onChange={(next) => {
                  setText(next);
                  setSendNotice(null);
                }}
                notice={sendNotice}
                noticeActions={noModelActions}
                onSend={() => void send(detail.session.id, text, mode, files.ids)}
                onPlan={plansEnabled ? () => void planTask(detail.session.id, text) : undefined}
                planning={planning}
                onStop={activeRun ? () => void stopRun(activeRun.id) : undefined}
                stopping={stopping}
                running={Boolean(activeRun)}
                placeholder={detail.session.title === "New session" ? `Ask in “${state.workspaces.find((w) => w.id === detail.session.workspaceId)?.name ?? "this workspace"}”…` : `Reply in “${detail.session.title}”…`} // placeholder-ok: visible input hint
                mode={mode}
                setMode={setMode}
                route={route}
                setRoute={(next) => void changeRoute(next)}
                model={localModel}
                models={localModels}
                setModel={(next) => void changeModel(next)}
                trustPill={trustPill}
                busy={busy}
                disabled={prefs.access === "full" && !fullPhrase}
                files={files}
              />
            </div>
          </div>
        )}
      </main>
      <UtilityPanel ctx={{ state, detail, refresh, notify, navigate }} layout={layout} />
    </div>
  );
}
