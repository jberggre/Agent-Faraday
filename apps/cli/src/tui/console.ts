// Interactive Faraday console. Raw terminal, alternate screen, SSE-backed
// state, and the old conversation-first layout.

import { FACES, loadFace, parseFace, saveFace } from "./emblem.ts";
import type { FaceName } from "./emblem.ts";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FULL_ACCESS_PHRASE, RUN_MODES, ROUTES, ACCESS_MODES, resolveRunDefaults } from "@faraday/protocol";
import type {
  AccessMode,
  Approval,
  ApprovalDecision,
  BootstrapState,
  FaradayEvent,
  OwnerQuestion,
  RouteName,
  RunMode,
  SessionRecord,
} from "@faraday/protocol";
import type { NebulaMood } from "@faraday/nebula";
import { parseKeys } from "./input.ts";
import type { Key } from "./input.ts";
import { renderConsole } from "./render.ts";
import type { ConsoleRenderState, OverlayItem, OverlayState, TranscriptItem } from "./render.ts";
import { detectColorDepth } from "./theme.ts";
import type { ColorDepth } from "./theme.ts";
import { createBackend } from "./client.ts";
import type { ConsoleBackend, SessionDetail } from "./client.ts";

export interface ConsoleFlags {
  workspace?: string;
  mode?: RunMode;
  route?: RouteName;
  access?: AccessMode;
  resume?: string;
  noTui?: boolean;
}

const MOOD_CYCLE: NebulaMood[] = ["idle", "listening", "thinking", "coding", "speaking", "verifying", "sleeping", "alert"];

const PALETTE_COMMANDS: OverlayItem[] = [
  { label: "/help", hint: "keys and commands" },
  { label: "/mode build|plan|review|ask|research", hint: "change mode" },
  { label: "/route auto|deep|fast|private", hint: "change model route" },
  { label: "/access ask|auto", hint: "change trust level" },
  { label: "/plan", hint: "show the current plan" },
  { label: "/build", hint: "build the latest plan artifact" },
  { label: "/skills", hint: "skills and settings" },
  { label: "/missions", hint: "missions" },
  { label: "/loops", hint: "loops" },
  { label: "/fleet", hint: "helpers and scoreboard" },
  { label: "/apps", hint: "wrapped apps and handoffs" },
  { label: "/settings", hint: "harness settings" },
  { label: "/new", hint: "new session" },
  { label: "/sessions", hint: "session history" },
  { label: "/clear", hint: "clear the view" },
  { label: "/face", hint: "eye, sparky or vesper" },
  { label: "/stop", hint: "toggle the STOP switch" },
  { label: "/quit", hint: "leave the console" },
];

export class Console {
  private readonly backend: ConsoleBackend;
  private readonly flags: ConsoleFlags;
  private readonly depth: ColorDepth;
  private boot!: BootstrapState;
  private sessionId = "";
  private sessionTitle = "New session";
  private workspaceId = "";
  private workspaceName = "";
  private mode: RunMode = "build";
  private route: RouteName = "auto";
  private access: AccessMode = "ask";
  private fullPhrase: string | undefined;
  private items: TranscriptItem[] = [];
  private liveText = "";
  private busy = false;
  private activeRunId: string | undefined;
  private composer = "";
  private overlay: OverlayState | null = null;
  private planGoal = "";
  private planSteps: Array<{ title: string; status: string }> = [];
  private message = "";
  private mood: NebulaMood = "idle";
  private time = 0;
  private face: FaceName = loadFace();
  private detail: SessionDetail | null = null;
  private pendingApproval: Approval | null = null;
  private pendingQuestion: OwnerQuestion | null = null;
  private dismissedApprovalId: string | null = null;
  private dismissedQuestionId: string | null = null;
  private paletteAll: OverlayItem[] = [];
  private paletteQuery = "";
  private history: string[] = [];
  private historyIndex = -1;
  private itemSeq = 0;
  private unsubscribe: (() => void) | null = null;
  private refreshTimer: NodeJS.Timeout | null = null;
  private renderTimer: NodeJS.Timeout | null = null;
  private refreshing = false;
  private dirty = true;
  private suspended = false;
  private quitting = false;
  private resolveDone!: () => void;
  private readonly onData = (chunk: string): void => {
    for (const key of parseKeys(chunk)) this.handleKey(key);
  };
  private readonly onResize = (): void => {
    this.dirty = true;
    this.render();
  };

  constructor(backend: ConsoleBackend, flags: ConsoleFlags) {
    this.backend = backend;
    this.flags = flags;
    this.depth = detectColorDepth();
  }

  async start(): Promise<void> {
    this.boot = await this.backend.bootstrap();
    const defaults = resolveRunDefaults(this.boot.config.harness, { mode: this.flags.mode, route: this.flags.route, access: this.flags.access });
    this.mode = defaults.mode;
    this.route = defaults.route;
    this.access = defaults.access;
    if (this.access === "full") {
      this.access = "ask";
      this.message = "Full access needs the typed phrase. Use /access full <phrase>.";
    }
    let workspace = this.boot.workspaces[0];
    if (this.flags.workspace) {
      const wanted = this.flags.workspace;
      const found = this.boot.workspaces.find((w) => w.path === wanted || w.name === wanted || w.id === wanted);
      if (found) workspace = found;
      else {
        try {
          const added = await this.backend.addWorkspace(wanted);
          this.boot = await this.backend.bootstrap();
          workspace = this.boot.workspaces.find((w) => w.id === added.id) ?? workspace;
        } catch (error) {
          this.message = `Workspace not added: ${error instanceof Error ? error.message : String(error)}`;
        }
      }
    }
    if (!workspace) {
      const added = await this.backend.addWorkspace(process.cwd());
      this.boot = await this.backend.bootstrap();
      workspace = this.boot.workspaces.find((w) => w.id === added.id) ?? this.boot.workspaces[0];
    }
    if (!workspace) throw new Error("No workspace is available.");
    this.workspaceId = workspace.id;
    this.workspaceName = workspace.name;
    if (this.flags.resume) {
      const match = this.boot.sessions.find((s) => s.id === this.flags.resume || s.id.startsWith(this.flags.resume ?? ""));
      if (match) await this.loadSession(match.id);
      else {
        const session = await this.backend.createSession(this.workspaceId);
        await this.loadSession(session.id);
        this.message = `Session ${this.flags.resume} was not found; started a new one.`;
      }
    } else {
      const session = await this.backend.createSession(this.workspaceId);
      await this.loadSession(session.id);
    }
    this.unsubscribe = this.backend.subscribe((event) => this.onEvent(event));
    this.enterTerminal();
    this.renderTimer = setInterval(() => {
      if (this.suspended || this.quitting) return;
      this.time += 0.08;
      if (!this.boot.preferences.reducedMotion || this.dirty) this.render();
    }, 90);
    this.render();
    return new Promise<void>((resolvePromise) => {
      this.resolveDone = resolvePromise;
    });
  }

  private enterTerminal(): void {
    process.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H");
    if (process.stdin.isTTY) {
      process.stdin.setRawMode(true);
      process.stdin.resume();
      process.stdin.setEncoding("utf8");
      process.stdin.on("data", this.onData);
    }
    process.stdout.on("resize", this.onResize);
  }

  private leaveTerminal(): void {
    process.stdout.off("resize", this.onResize);
    process.stdin.off("data", this.onData);
    if (process.stdin.isTTY) {
      try {
        process.stdin.setRawMode(false);
      } catch {
        // terminal already gone
      }
      process.stdin.pause();
    }
    process.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l");
  }

  private suspend(): void {
    if (this.suspended) return;
    this.suspended = true;
    process.stdout.off("resize", this.onResize);
    process.stdin.off("data", this.onData);
    if (process.stdin.isTTY) {
      try {
        process.stdin.setRawMode(false);
      } catch {
        // ignore
      }
      process.stdin.pause();
    }
    process.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l");
  }

  private resume(): void {
    if (!this.suspended) return;
    this.suspended = false;
    process.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H");
    if (process.stdin.isTTY) {
      process.stdin.setRawMode(true);
      process.stdin.resume();
      process.stdin.setEncoding("utf8");
      process.stdin.on("data", this.onData);
    }
    process.stdout.on("resize", this.onResize);
    this.dirty = true;
    this.render();
  }

  private async quit(): Promise<void> {
    if (this.quitting) return;
    this.quitting = true;
    if (this.renderTimer) clearInterval(this.renderTimer);
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.unsubscribe?.();
    this.leaveTerminal();
    await this.backend.close().catch(() => {});
    this.resolveDone?.();
  }

  private nextId(prefix: string): string {
    this.itemSeq += 1;
    return `${prefix}-${this.itemSeq}`;
  }

  private addItem(item: Omit<TranscriptItem, "id">): void {
    this.items.push({ id: this.nextId(item.role), ...item });
    this.dirty = true;
  }

  private modelName(): string {
    const route = this.boot.routes.find((r) => r.route === this.route);
    return route?.chosen ?? this.boot.config.models.localModel ?? "demo";
  }

  private render(): void {
    if (this.suspended || this.quitting) return;
    const width = process.stdout.columns || 80;
    const height = process.stdout.rows || 24;
    const state: ConsoleRenderState = {
      width,
      height,
      depth: this.depth,
      reducedMotion: this.boot.preferences.reducedMotion,
      time: this.time,
      face: this.face,
      mood: this.mood,
      sessionId: this.sessionId,
      sessionTitle: this.sessionTitle,
      workspaceName: this.workspaceName,
      mode: this.mode,
      access: this.access,
      route: this.route,
      model: this.modelName(),
      busy: this.busy,
      liveText: this.liveText,
      items: this.items,
      composer: this.composer,
      overlay: this.overlay,
      planGoal: this.planGoal,
      planSteps: this.planSteps,
      message: this.message,
      stopped: this.boot.autonomy.stopped,
      viewLabel: this.overlay?.kind === "view" ? this.overlay.title.toUpperCase() : "CHAT",
    };
    const lines = renderConsole(state);
    process.stdout.write(`\x1b[H${lines.join("\r\n")}\x1b[0m\x1b[J`);
    this.dirty = false;
  }

  private scheduleRefresh(): void {
    if (this.refreshTimer) return;
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.refresh();
    }, 250);
  }

  private async refresh(): Promise<void> {
    if (this.refreshing) return;
    this.refreshing = true;
    try {
      this.boot = await this.backend.bootstrap();
      if (this.sessionId) {
        try {
          this.detail = await this.backend.sessionDetail(this.sessionId);
        } catch {
          // session may have been removed
        }
      }
      this.syncPending();
      this.dirty = true;
    } catch (error) {
      this.message = `Refresh failed: ${error instanceof Error ? error.message : String(error)}`;
    } finally {
      this.refreshing = false;
    }
  }

  private syncPending(): void {
    const approvals = this.boot.approvals.filter((a) => a.status === "pending" && a.sessionId === this.sessionId);
    const questions = this.boot.questions.filter((q) => q.status === "pending" && q.sessionId === this.sessionId);
    this.pendingApproval = approvals[0] ?? null;
    this.pendingQuestion = questions[0] ?? null;
    if (this.overlay) return;
    if (this.pendingApproval && this.pendingApproval.id !== this.dismissedApprovalId) {
      this.overlay = {
        kind: "approval",
        title: "Approval needed",
        approval: this.pendingApproval,
        footer: "y once · s session · p project · n deny · Esc later",
      };
      this.dirty = true;
      return;
    }
    if (this.pendingQuestion && this.pendingQuestion.id !== this.dismissedQuestionId) {
      this.overlay = {
        kind: "question",
        title: "Question from Faraday",
        question: this.pendingQuestion,
        input: "",
        footer: "Enter sends · Esc later",
      };
      this.dirty = true;
    }
  }

  private async loadSession(id: string): Promise<void> {
    const detail = await this.backend.sessionDetail(id);
    this.detail = detail;
    this.sessionId = detail.session.id;
    this.sessionTitle = detail.session.title;
    const workspace = this.boot.workspaces.find((w) => w.id === detail.session.workspaceId);
    if (workspace) {
      this.workspaceId = workspace.id;
      this.workspaceName = workspace.name;
    }
    this.items = [];
    this.liveText = "";
    this.planGoal = "";
    this.planSteps = [];
    this.overlay = null;
    this.dismissedApprovalId = null;
    this.dismissedQuestionId = null;
    this.buildItemsFromEvents(detail.events);
    const active = detail.runs.find((r) => !["done", "failed", "cancelled"].includes(r.status));
    this.busy = Boolean(active);
    this.activeRunId = active?.id;
    this.mood = this.busy ? "thinking" : "idle";
    this.pendingApproval = detail.approvals.find((a) => a.status === "pending") ?? null;
    this.pendingQuestion = detail.questions.find((q) => q.status === "pending") ?? null;
    this.syncPending();
    this.dirty = true;
  }

  private buildItemsFromEvents(events: FaradayEvent[]): void {
    for (const event of events) {
      if (event.type === "turn.started" && typeof event.data.prompt === "string") {
        this.addItem({ role: "you", text: event.data.prompt });
      } else if (event.type === "assistant.message" && typeof event.data.text === "string") {
        this.addItem({ role: "faraday", text: event.data.text });
      } else if (event.type === "tool.requested") {
        const action = event.data.action as { summary?: string; preview?: { body?: string } } | undefined;
        this.addItem({
          role: "tool",
          name: String(event.data.name ?? "tool"),
          text: action?.preview?.body ?? "",
          meta: action?.summary ?? "",
          status: "running",
        });
      } else if (event.type === "tool.finished") {
        const name = String(event.data.name ?? "tool");
        const item = [...this.items].reverse().find((i) => i.role === "tool" && i.name === name && i.status === "running");
        if (item) {
          item.status = event.data.denied ? "denied" : event.data.ok ? "ok" : "failed";
          item.meta = `${String(event.data.durationMs ?? 0)} ms`;
          const extra = event.data.denied ? String(event.data.reason ?? "not allowed") : String(event.data.output ?? "");
          if (extra) item.text = `${item.text}${item.text ? "\n" : ""}${extra}`;
        }
      } else if (event.type === "plan.updated") {
        const steps = Array.isArray(event.data.steps)
          ? (event.data.steps as Array<{ title?: string; status?: string }>)
          : Array.isArray(event.data.items)
            ? (event.data.items as string[]).map((title) => ({ title, status: "pending" }))
            : [];
        this.planGoal = String(event.data.goal ?? this.planGoal ?? "");
        this.planSteps = steps.map((s) => ({ title: String(s.title ?? ""), status: String(s.status ?? "pending") }));
        this.addItem({ role: "plan", text: `[plan] ${this.planGoal || "Plan"}\n${this.planSteps.map((s) => `  [${s.status}] ${s.title}`).join("\n")}` });
      } else if (event.type === "check.finished") {
        this.addItem({ role: "system", text: `[check] ${String(event.data.name ?? "check")}: ${event.data.passed ? "passed" : "failed"}` });
      } else if (event.type === "turn.failed") {
        this.addItem({ role: "system", text: `Run failed: ${String(event.data.error ?? "unknown error")}` });
      } else if (event.type === "note" && event.data.kind === "revert") {
        this.addItem({ role: "system", text: String(event.data.text ?? "Reverted changes.") });
      }
    }
  }

  private onEvent(event: FaradayEvent): void {
    if (event.sessionId !== this.sessionId) {
      if (event.type.startsWith("runner.") || event.type.startsWith("lane.") || event.type.startsWith("app.")) this.scheduleRefresh();
      return;
    }
    if (event.type === "turn.started") {
      this.busy = true;
      this.activeRunId = event.runId;
      this.liveText = "";
      this.mood = "thinking";
    } else if (event.type === "assistant.delta") {
      this.liveText += String(event.data.text ?? "");
      this.mood = "speaking";
    } else if (event.type === "assistant.message") {
      const text = String(event.data.text ?? "");
      if (text) this.addItem({ role: "faraday", text });
      this.liveText = "";
      this.mood = "idle";
    } else if (event.type === "tool.requested") {
      const action = event.data.action as { summary?: string; preview?: { body?: string } } | undefined;
      this.addItem({
        role: "tool",
        name: String(event.data.name ?? "tool"),
        text: action?.preview?.body ?? "",
        meta: action?.summary ?? "",
        status: "running",
      });
      this.mood = "coding";
    } else if (event.type === "tool.finished") {
      const name = String(event.data.name ?? "tool");
      const item = [...this.items].reverse().find((i) => i.role === "tool" && i.name === name && i.status === "running");
      if (item) {
        item.status = event.data.denied ? "denied" : event.data.ok ? "ok" : "failed";
        item.meta = `${String(event.data.durationMs ?? 0)} ms`;
        const extra = event.data.denied ? String(event.data.reason ?? "not allowed") : String(event.data.output ?? "");
        if (extra) item.text = `${item.text}${item.text ? "\n" : ""}${extra}`;
      }
    } else if (event.type === "check.finished") {
      this.addItem({ role: "system", text: `[check] ${String(event.data.name ?? "check")}: ${event.data.passed ? "passed" : "failed"}` });
    } else if (event.type === "plan.updated") {
      const steps = Array.isArray(event.data.steps)
        ? (event.data.steps as Array<{ title?: string; status?: string }>)
        : Array.isArray(event.data.items)
          ? (event.data.items as string[]).map((title) => ({ title, status: "pending" }))
          : [];
      this.planGoal = String(event.data.goal ?? this.planGoal ?? "");
      this.planSteps = steps.map((s) => ({ title: String(s.title ?? ""), status: String(s.status ?? "pending") }));
      this.addItem({ role: "plan", text: `[plan] ${this.planGoal || "Plan"}\n${this.planSteps.map((s) => `  [${s.status}] ${s.title}`).join("\n")}` });
    } else if (event.type === "approval.requested") {
      this.scheduleRefresh();
    } else if (event.type === "question.asked") {
      const question = event.data.question as OwnerQuestion | undefined;
      if (question?.id) {
        this.pendingQuestion = question;
        if (!this.overlay) {
          this.overlay = { kind: "question", title: "Question from Faraday", question, input: "", footer: "Enter sends · Esc later" };
        }
      }
    } else if (event.type === "turn.finished") {
      this.busy = false;
      this.activeRunId = undefined;
      if (this.liveText.trim()) this.addItem({ role: "faraday", text: this.liveText.trim() });
      this.liveText = "";
      this.mood = "idle";
      this.scheduleRefresh();
    } else if (event.type === "turn.failed") {
      this.busy = false;
      this.activeRunId = undefined;
      this.liveText = "";
      this.addItem({ role: "system", text: `Run failed: ${String(event.data.error ?? "unknown error")}` });
      this.mood = "alert";
      this.scheduleRefresh();
    } else if (event.type === "turn.cancelled") {
      this.busy = false;
      this.activeRunId = undefined;
      this.liveText = "";
      this.addItem({ role: "system", text: "Run cancelled." });
      this.mood = "idle";
      this.scheduleRefresh();
    } else if (event.type === "note" && (event.data.kind === "revert" || event.data.kind === "fence")) {
      this.addItem({ role: "system", text: String(event.data.text ?? "") });
    }
    this.dirty = true;
  }

  private handleKey(key: Key): void {
    if (this.quitting) return;
    if (this.overlay) {
      this.handleOverlayKey(key);
      this.dirty = true;
      return;
    }
    if (key.name === "text" && key.text) {
      this.composer += key.text;
      this.message = "";
      this.dirty = true;
      return;
    }
    switch (key.name) {
      case "enter":
      case "ctrl+j":
        void this.submitComposer();
        break;
      case "backspace":
        this.composer = [...this.composer].slice(0, -1).join("");
        break;
      case "ctrl+u":
        this.composer = "";
        break;
      case "ctrl+w": {
        const trimmed = this.composer.replace(/\s+$/, "");
        const cut = trimmed.lastIndexOf(" ");
        this.composer = cut >= 0 ? trimmed.slice(0, cut + 1) : "";
        break;
      }
      case "tab":
        this.mode = RUN_MODES[(RUN_MODES.indexOf(this.mode) + 1) % RUN_MODES.length];
        this.message = `Mode: ${this.mode}`;
        break;
      case "shift+tab": {
        const options: AccessMode[] = ["ask", "auto"];
        this.access = options[(options.indexOf(this.access === "full" ? "ask" : this.access) + 1) % options.length];
        this.message = `Access: ${this.access}${this.access === "full" ? " (needs phrase)" : ""}`;
        break;
      }
      case "up":
        if (this.history.length > 0) {
          this.historyIndex = this.historyIndex < 0 ? this.history.length - 1 : Math.max(0, this.historyIndex - 1);
          this.composer = this.history[this.historyIndex] ?? "";
        }
        break;
      case "down":
        if (this.history.length > 0 && this.historyIndex >= 0) {
          this.historyIndex = Math.min(this.history.length - 1, this.historyIndex + 1);
          this.composer = this.history[this.historyIndex] ?? "";
        }
        break;
      case "ctrl+b":
        this.openNav();
        break;
      case "ctrl+r":
        void this.openInspector();
        break;
      case "ctrl+k":
        this.openPalette();
        break;
      case "ctrl+o":
        this.openHistory();
        break;
      case "ctrl+e":
        this.openEditor();
        break;
      case "ctrl+x":
        if (this.activeRunId) void this.cancelActive();
        else this.message = "No active run to cancel.";
        break;
      case "ctrl+l":
        this.items = [];
        this.message = "View cleared.";
        break;
      case "ctrl+n":
        this.mood = MOOD_CYCLE[(MOOD_CYCLE.indexOf(this.mood) + 1) % MOOD_CYCLE.length];
        this.message = `Nebula mood: ${this.mood}`;
        break;
      case "ctrl+c":
        if (this.busy && this.activeRunId) void this.cancelActive();
        else if (this.composer) this.composer = "";
        else this.message = "Ctrl+Q quits.";
        break;
      case "ctrl+q":
        void this.quit();
        break;
      case "escape":
        this.message = "";
        break;
      default:
        break;
    }
    this.dirty = true;
  }

  private handleOverlayKey(key: Key): void {
    const overlay = this.overlay;
    if (!overlay) return;
    if (overlay.kind === "approval" && overlay.approval) {
      if (key.name === "text" && key.text) {
        const ch = key.text.toLowerCase();
        if (ch === "y") void this.decideApproval("once");
        else if (ch === "s") void this.decideApproval("session");
        else if (ch === "p") void this.decideApproval("project");
        else if (ch === "n") void this.decideApproval("deny");
      } else if (key.name === "escape") {
        this.dismissedApprovalId = overlay.approval.id;
        this.overlay = null;
      }
      return;
    }
    if (overlay.kind === "question" && overlay.question) {
      if (key.name === "text" && key.text) overlay.input = `${overlay.input ?? ""}${key.text}`;
      else if (key.name === "backspace") overlay.input = [...(overlay.input ?? "")].slice(0, -1).join("");
      else if (key.name === "enter" || key.name === "ctrl+j") void this.submitQuestion();
      else if (key.name === "escape") {
        this.dismissedQuestionId = overlay.question.id;
        this.overlay = null;
      }
      return;
    }
    if (overlay.kind === "palette") {
      if (key.name === "text" && key.text) {
        this.paletteQuery += key.text;
        this.filterPalette();
      } else if (key.name === "backspace") {
        this.paletteQuery = [...this.paletteQuery].slice(0, -1).join("");
        this.filterPalette();
      } else if (key.name === "up") {
        overlay.selected = Math.max(0, (overlay.selected ?? 0) - 1);
      } else if (key.name === "down") {
        overlay.selected = Math.min((overlay.items?.length ?? 1) - 1, (overlay.selected ?? 0) + 1);
      } else if (key.name === "enter" || key.name === "ctrl+j") {
        const item = overlay.items?.[overlay.selected ?? 0];
        if (item) this.runPaletteItem(item.label);
      } else if (key.name === "escape") {
        this.overlay = null;
      }
      return;
    }
    if (overlay.kind === "nav" || overlay.kind === "history") {
      if (key.name === "up") overlay.selected = Math.max(0, (overlay.selected ?? 0) - 1);
      else if (key.name === "down") overlay.selected = Math.min((overlay.items?.length ?? 1) - 1, (overlay.selected ?? 0) + 1);
      else if (key.name === "enter" || key.name === "ctrl+j") {
        const index = overlay.selected ?? 0;
        if (overlay.kind === "nav") this.openViewByIndex(index);
        else {
          const session = this.boot.sessions[index];
          if (session) {
            this.overlay = null;
            void this.loadSession(session.id);
          }
        }
      } else if (key.name === "escape") this.overlay = null;
      return;
    }
    if (key.name === "escape") this.overlay = null;
  }

  private async submitComposer(): Promise<void> {
    const text = this.composer.trim();
    if (!text) return;
    if (text.startsWith("/")) {
      this.composer = "";
      await this.handleSlash(text);
      return;
    }
    if (this.busy) {
      this.message = "A run is active. Wait for it or press Ctrl+X to cancel.";
      return;
    }
    this.composer = "";
    await this.sendText(text);
  }

  private async sendText(text: string): Promise<void> {
    if (!text.trim()) return;
    if (this.busy) {
      this.message = "A run is active. Wait for it or press Ctrl+X to cancel.";
      return;
    }
    this.addItem({ role: "you", text });
    this.history.push(text);
    this.historyIndex = -1;
    this.busy = true;
    this.mood = "thinking";
    this.message = "";
    this.dirty = true;
    try {
      const handle = await this.backend.sendMessage(this.sessionId, {
        text,
        mode: this.mode,
        access: this.access,
        route: this.route,
        confirmFull: this.fullPhrase,
      });
      this.activeRunId = handle.runId;
    } catch (error) {
      this.busy = false;
      this.mood = "alert";
      this.addItem({ role: "system", text: `Error: ${error instanceof Error ? error.message : String(error)}` });
    }
    this.dirty = true;
  }

  private async cancelActive(): Promise<void> {
    if (!this.activeRunId) return;
    try {
      await this.backend.cancelRun(this.activeRunId);
      this.message = "Cancel requested.";
    } catch (error) {
      this.message = `Cancel failed: ${error instanceof Error ? error.message : String(error)}`;
    }
  }

  private async decideApproval(decision: ApprovalDecision): Promise<void> {
    const approval = this.overlay?.approval;
    if (!approval) return;
    try {
      await this.backend.decideApproval(approval.id, decision);
      this.overlay = null;
      this.message = `Approval: ${decision}.`;
      await this.refresh();
    } catch (error) {
      this.message = `Approval failed: ${error instanceof Error ? error.message : String(error)}`;
    }
  }

  private async submitQuestion(): Promise<void> {
    const overlay = this.overlay;
    if (!overlay?.question) return;
    const answer = (overlay.input ?? "").trim();
    if (!answer) return;
    try {
      await this.backend.answerQuestion(overlay.question.id, answer);
      this.overlay = null;
      this.message = "Answer sent.";
      await this.refresh();
    } catch (error) {
      this.message = `Answer failed: ${error instanceof Error ? error.message : String(error)}`;
    }
  }

  private async handleSlash(text: string): Promise<void> {
    const parts = text.trim().split(/\s+/);
    const cmd = parts[0].toLowerCase();
    const args = parts.slice(1);
    const arg = args.join(" ");
    switch (cmd) {
      case "/help":
        this.openHelp();
        break;
      case "/mode": {
        const next = args[0] as RunMode | undefined;
        if (next && RUN_MODES.includes(next)) {
          this.mode = next;
          this.message = `Mode: ${this.mode}`;
        } else this.message = `Mode must be one of: ${RUN_MODES.join(", ")}.`;
        break;
      }
      case "/route": {
        const next = args[0] as RouteName | undefined;
        if (next && ROUTES.includes(next)) {
          this.route = next;
          this.message = `Route: ${this.route}`;
        } else this.message = `Route must be one of: ${ROUTES.join(", ")}.`;
        break;
      }
      case "/access": {
        const next = args[0] as AccessMode | undefined;
        if (next === "full") {
          const phrase = args.slice(1).join(" ");
          if (phrase === FULL_ACCESS_PHRASE) {
            this.access = "full";
            this.fullPhrase = phrase;
            this.message = "Full access is on for this session. Protected paths and owner acts still stop.";
          } else {
            this.message = `Full access needs the exact phrase: /access full ${FULL_ACCESS_PHRASE}`;
          }
        } else if (next && ACCESS_MODES.includes(next)) {
          this.access = next;
          this.fullPhrase = undefined;
          this.message = `Access: ${this.access}`;
        } else this.message = `Access must be one of: ${ACCESS_MODES.join(", ")}.`;
        break;
      }
      case "/workspace": {
        if (!arg) {
          this.message = `Workspace: ${this.workspaceName}. Use /workspace <path>.`;
          break;
        }
        try {
          const added = await this.backend.addWorkspace(arg);
          this.boot = await this.backend.bootstrap();
          this.workspaceId = added.id;
          this.workspaceName = added.name;
          const session = await this.backend.createSession(added.id);
          await this.loadSession(session.id);
          this.message = `Workspace: ${added.name}`;
        } catch (error) {
          this.message = `Workspace failed: ${error instanceof Error ? error.message : String(error)}`;
        }
        break;
      }
      case "/new": {
        try {
          const session = await this.backend.createSession(this.workspaceId);
          await this.loadSession(session.id);
          this.message = "New session.";
        } catch (error) {
          this.message = `New session failed: ${error instanceof Error ? error.message : String(error)}`;
        }
        break;
      }
      case "/sessions":
        this.openHistory();
        break;
      case "/face": {
        const next = arg ? parseFace(arg) : FACES[(FACES.indexOf(this.face) + 1) % FACES.length];
        if (!next) {
          this.message = "Face must be one of: eye, sparky, vesper.";
          break;
        }
        this.face = next;
        this.message = saveFace(next) ? `Face: ${next}` : `Face: ${next} (could not be saved for next time)`;
        break;
      }
      case "/clear":
        this.items = [];
        this.message = "View cleared.";
        break;
      case "/plan":
        this.openPlan();
        break;
      case "/build": {
        const plan = this.detail?.artifacts.filter((a) => a.kind === "plan").slice(-1)[0];
        if (!plan) {
          this.message = "No plan artifact yet. Run a Plan turn first.";
          break;
        }
        this.mode = "build";
        await this.sendText(`Build this plan:\n\n${plan.body}`);
        break;
      }
      case "/skills":
        this.openView("Skills", this.boot.skills.map((s) => `${s.name}  ${s.status}  v${s.version}  ${s.enabled ? "enabled" : "disabled"}  auto=${s.autoLoad ? "on" : "off"}  — ${s.description}`));
        break;
      case "/missions":
        this.openView("Missions", this.boot.runners.filter((r) => r.kind === "mission").map((r) => `${r.status}  ${r.title}  turns ${r.turns}/${r.maxTurns}  ${r.stopReason ?? ""}`));
        break;
      case "/loops":
        this.openView("Loops", this.boot.runners.filter((r) => r.kind === "loop").map((r) => `${r.status}  ${r.title}  iterations ${r.iterations}/${r.maxIterations}  ${r.stopReason ?? ""}`));
        break;
      case "/fleet":
        this.openView("Fleet", [
          ...this.boot.scoreboard.map((s) => `${s.name}: runs ${s.runs}, ok ${s.successes}, fail ${s.failures}, avg ${s.avgDurationMs} ms, quota ${s.quotaState}${s.circuitOpen ? ", circuit open" : ""}`),
          ...this.boot.helpers.filter((h) => !h.canDelegate).map((h) => `${h.name}: ${h.status}${h.blockedReason ? ` — ${h.blockedReason}` : ""}`),
        ]);
        break;
      case "/apps":
        this.openView("Wrapped apps", this.boot.wrappedApps.map((a) => `${a.manifest.name}  [${a.manifest.tier}]  ${a.status}  ${a.manifest.automationAllowed ? "automation allowed" : "user handoff only"}  — ${a.manifest.policyNote}`));
        break;
      case "/settings":
        this.openSettings();
        break;
      case "/stop": {
        try {
          const next = !this.boot.autonomy.stopped;
          await this.backend.setAutonomyStopped(next);
          await this.refresh();
          this.message = next ? "STOP is on. Autonomous work is paused." : "STOP is off. Autonomous work can start again.";
        } catch (error) {
          this.message = `STOP failed: ${error instanceof Error ? error.message : String(error)}`;
        }
        break;
      }
      case "/app":
        this.message = "Run `faraday app` in another terminal to open the web app.";
        break;
      case "/quit":
      case "/exit":
        await this.quit();
        break;
      default:
        this.message = `Unknown command ${cmd}. Try /help.`;
    }
    this.dirty = true;
  }

  private openNav(): void {
    const items: OverlayItem[] = [
      { label: "Chat", hint: "conversation" },
      { label: "Runs", hint: "recent runs" },
      { label: "Work", hint: "missions and lanes" },
      { label: "Automations", hint: "jobs, loops and STOP" },
      { label: "Agents", hint: "helpers and scoreboard" },
      { label: "MCP", hint: "connectors" },
      { label: "Plugins", hint: "packs" },
      { label: "Settings", hint: "harness settings" },
      { label: "Logs", hint: "audit trail" },
    ];
    this.overlay = { kind: "nav", title: "Navigate", items, selected: 0, footer: "↑↓ move · Enter open · Esc close" };
  }

  private openViewByIndex(index: number): void {
    const title = ["Chat", "Runs", "Work", "Automations", "Agents", "MCP", "Plugins", "Settings", "Logs"][index] ?? "View";
    if (title === "Chat") {
      this.overlay = null;
      return;
    }
    if (title === "Settings") {
      this.openSettings();
      return;
    }
    let lines: string[] = [];
    if (title === "Runs") {
      lines = this.boot.runs.slice(0, 30).map((r) => `${r.status}  ${r.mode}  ${r.model}  ${r.prompt.slice(0, 70)}`);
    } else if (title === "Work") {
      lines = [
        ...this.boot.runners.map((r) => `${r.kind}  ${r.status}  ${r.title}  turns ${r.turns}/${r.maxTurns}  iterations ${r.iterations}/${r.maxIterations}`),
        ...this.boot.lanes.map((l) => `lane  ${l.status}  ${l.helperName}  ${l.title}  ${l.changedFiles.length} file(s)`),
      ];
    } else if (title === "Automations") {
      lines = [
        `STOP: ${this.boot.autonomy.stopped ? "on" : "off"} (${this.boot.autonomy.stopFile})`,
        ...this.boot.jobs.map((j) => `job  ${j.enabled ? "enabled" : "paused"}  ${j.title}  ${j.schedule.kind}  last=${j.lastStatus ?? "never"}`),
        ...this.boot.runners.filter((r) => r.kind === "loop").map((r) => `loop  ${r.status}  ${r.title}  iterations ${r.iterations}/${r.maxIterations}`),
      ];
    } else if (title === "Agents") {
      lines = [
        ...this.boot.scoreboard.map((s) => `${s.name}: runs ${s.runs}, ok ${s.successes}, fail ${s.failures}, avg ${s.avgDurationMs} ms, quota ${s.quotaState}${s.circuitOpen ? ", circuit open" : ""}`),
        ...this.boot.helpers.map((h) => `${h.name}: ${h.status}${h.canDelegate ? " · delegate ready" : h.blockedReason ? ` · blocked: ${h.blockedReason}` : " · needs proof"}`),
      ];
    } else if (title === "MCP") {
      lines = this.boot.connectors.filter((c) => c.kind === "mcp").map((c) => `${c.name}  ${c.enabled ? "enabled" : "off"}  ${c.status}  ${c.note}`);
      if (lines.length === 0) lines = ["No MCP connectors declared. Add one in faraday app → Connect."];
    } else if (title === "Plugins") {
      lines = this.boot.packs.map((p) => `${p.name}  ${p.enabled ? "enabled" : "off"}  ${p.status}  — ${p.description}`);
    } else if (title === "Logs") {
      lines = this.boot.audit.slice(0, 40).map((a) => `${new Date(a.at * 1000).toISOString()}  ${a.kind}: ${a.summary}`);
    }
    this.openView(title, lines);
  }

  private openView(title: string, lines: string[]): void {
    this.overlay = { kind: "view", title, lines: lines.length > 0 ? lines : ["(nothing here yet)"], footer: "Esc closes" };
  }

  private async openInspector(): Promise<void> {
    try {
      if (this.sessionId) this.detail = await this.backend.sessionDetail(this.sessionId);
    } catch {
      // keep old detail
    }
    const detail = this.detail;
    const lines: string[] = [];
    if (!detail) {
      lines.push("No session detail yet.");
    } else {
      const diffs = detail.artifacts.filter((a) => a.kind === "diff");
      lines.push(`Session: ${detail.session.id}  ${detail.session.title}`);
      lines.push(`Workspace: ${this.workspaceName}  Mode: ${this.mode}  Access: ${this.access}  Route: ${this.route}`);
      lines.push(`Runs: ${detail.runs.length}  Checks: ${detail.checks.length}  Artifacts: ${detail.artifacts.length}`);
      lines.push("");
      lines.push("Changes:");
      if (diffs.length === 0) lines.push("  none");
      for (const diff of diffs.slice(-3)) {
        lines.push(`  ${diff.title}`);
        for (const line of diff.body.split("\n").slice(0, 8)) lines.push(`    ${line}`);
      }
      lines.push("");
      lines.push("Checks:");
      if (detail.checks.length === 0) lines.push("  none");
      for (const check of detail.checks.slice(-5)) lines.push(`  ${check.passed ? "PASS" : "FAIL"} ${check.name} (${check.durationMs} ms)`);
      lines.push("");
      lines.push("Plan:");
      if (!this.planGoal && this.planSteps.length === 0) lines.push("  none");
      if (this.planGoal) lines.push(`  ${this.planGoal}`);
      for (const step of this.planSteps) lines.push(`  [${step.status}] ${step.title}`);
      lines.push("");
      lines.push("Artifacts:");
      if (detail.artifacts.length === 0) lines.push("  none");
      for (const artifact of detail.artifacts.slice(-6)) lines.push(`  ${artifact.kind}  ${artifact.title}`);
      const context = [...detail.events].reverse().find((e) => e.type === "note" && e.data.kind === "context");
      if (context) {
        lines.push("");
        lines.push(`Context: ${String(context.data.estimatedTokens ?? "?")} tokens, skills ${Array.isArray(context.data.skills) ? (context.data.skills as string[]).join(", ") || "none" : "none"}`);
      }
    }
    this.overlay = { kind: "inspector", title: "Inspector", lines, footer: "Esc closes" };
  }

  private openPalette(): void {
    this.paletteAll = PALETTE_COMMANDS;
    this.paletteQuery = "";
    this.overlay = { kind: "palette", title: "Command palette", items: this.paletteAll, selected: 0, input: "", footer: "Type to filter · ↑↓ move · Enter run · Esc close" };
  }

  private filterPalette(): void {
    if (!this.overlay) return;
    const q = this.paletteQuery.trim().toLowerCase();
    const items = q ? this.paletteAll.filter((item) => `${item.label} ${item.hint ?? ""}`.toLowerCase().includes(q)) : this.paletteAll;
    this.overlay.items = items;
    this.overlay.selected = 0;
    this.overlay.input = this.paletteQuery;
  }

  private runPaletteItem(label: string): void {
    this.overlay = null;
    const command = label.split(" ")[0];
    if (["/mode", "/route", "/access"].includes(command)) {
      this.composer = `${command} `;
      this.message = `Type the value after ${command} and press Enter.`;
      return;
    }
    void this.handleSlash(command);
  }

  private openHistory(): void {
    const items: OverlayItem[] = this.boot.sessions.slice(0, 40).map((session) => ({
      label: session.title,
      hint: `${session.id.slice(-8)} · ${this.boot.workspaces.find((w) => w.id === session.workspaceId)?.name ?? "workspace"}`,
      active: session.id === this.sessionId,
    }));
    this.overlay = { kind: "history", title: "Session history", items: items.length > 0 ? items : [{ label: "(no sessions yet)" }], selected: 0, footer: "↑↓ move · Enter open · Esc close" };
  }

  private openSettings(): void {
    const h = this.boot.config.harness;
    const lines = [
      `default mode: ${h.defaultMode}`,
      `default route: ${h.defaultRoute}`,
      `default access: ${h.defaultAccess}`,
      `max steps: ${h.maxSteps}`,
      `turn timeout: ${h.turnTimeoutMs} ms`,
      `check-in interval: ${h.checkinSeconds} s`,
      `mission max turns: ${h.missionMaxTurns}`,
      `mission max minutes: ${h.missionMaxMinutes}`,
      `loop max iterations: ${h.loopMaxIterations}`,
      `loop max minutes: ${h.loopMaxMinutes}`,
      `compaction threshold: ${h.compactionThreshold}`,
      `helper concurrency: ${h.helperConcurrency}`,
      `skill auto-load: ${h.skillAutoLoad ? "on" : "off"}`,
      `notifications: ${h.notifications ? "on" : "off"}`,
      "",
      "Change with: faraday settings set <key> <value>",
      "Or in faraday app → Control → Harness settings.",
    ];
    this.overlay = { kind: "settings", title: "Harness settings", lines, footer: "Esc closes" };
  }

  private openHelp(): void {
    const lines = [
      "Keys:",
      "  Ctrl+B  navigate views          Ctrl+R  inspector",
      "  Ctrl+K  command palette         Ctrl+O  session history",
      "  Ctrl+E  external editor         Ctrl+X  cancel active run",
      "  Ctrl+L  clear view              Ctrl+N  cycle nebula mood",
      "  Ctrl+Q  quit                    Tab     cycle mode",
      "  Shift+Tab cycle access          Enter   send",
      "",
      "Commands:",
      "  /mode build|plan|review|ask|research",
      "  /route auto|deep|fast|private",
      "  /access ask|auto   (full needs the typed phrase)",
      "  /workspace <path>   /new   /sessions   /clear",
      "  /plan   /build   /skills   /missions   /loops",
      "  /fleet  /apps   /settings   /stop   /app   /quit",
      "  /face eye|sparky|vesper",
      "",
      "Plan and Review are read-only. Owner acts always need you.",
    ];
    this.overlay = { kind: "help", title: "Help", lines, footer: "Esc closes" };
  }

  private openPlan(): void {
    const lines: string[] = [];
    if (this.planGoal) lines.push(`Goal: ${this.planGoal}`);
    if (this.planSteps.length > 0) {
      lines.push("");
      for (const step of this.planSteps) lines.push(`[${step.status}] ${step.title}`);
    }
    const plan = this.detail?.artifacts.filter((a) => a.kind === "plan").slice(-1)[0];
    if (plan) {
      lines.push("", `Artifact: ${plan.title}`, ...plan.body.split("\n"));
    }
    if (lines.length === 0) lines.push("No plan yet. Switch to Plan mode and ask for a plan.");
    this.overlay = { kind: "plan", title: "Plan", lines, footer: "Esc closes · /build builds the latest plan" };
  }

  private openEditor(): void {
    const editor = process.env.EDITOR || process.env.VISUAL || "vi";
    const dir = mkdtempSync(join(tmpdir(), "faraday-composer-"));
    const file = join(dir, "composer.md");
    try {
      writeFileSync(file, this.composer, "utf8");
      this.suspend();
      const result = spawnSync(editor, [file], { stdio: "inherit" });
      this.resume();
      if (result.error) {
        this.message = `Editor failed: ${result.error.message}`;
      } else {
        this.composer = readFileSync(file, "utf8").replace(/\r\n/g, "\n").trim();
        this.message = "Editor closed. Press Enter to send.";
      }
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  }
}

export async function runConsole(flags: ConsoleFlags): Promise<void> {
  const backend = await createBackend();
  const console = new Console(backend, flags);
  await console.start();
}
