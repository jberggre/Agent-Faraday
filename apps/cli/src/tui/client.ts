// Console backend: talks to the local daemon over HTTP/SSE when the launcher
// provides one, or to an in-process FaradayService for direct CLI runs.

import { FULL_ACCESS_PHRASE, resolveRunDefaults } from "@faraday/protocol";
import type {
  AccessMode,
  Approval,
  ApprovalDecision,
  Artifact,
  BootstrapState,
  CheckRecord,
  FaradayEvent,
  OwnerQuestion,
  RouteName,
  RunMode,
  RunRecord,
  SessionRecord,
} from "@faraday/protocol";
import { FaradayService, defaultDataDir, defaultWorkDir } from "@faraday/kernel";

export interface SessionDetail {
  session: SessionRecord;
  events: FaradayEvent[];
  runs: RunRecord[];
  artifacts: Artifact[];
  checks: CheckRecord[];
  approvals: Approval[];
  questions: OwnerQuestion[];
}

export interface SendMessageInput {
  text: string;
  mode?: RunMode;
  access?: AccessMode;
  route?: RouteName;
  confirmFull?: string;
}

export interface ConsoleBackend {
  bootstrap(): Promise<BootstrapState>;
  addWorkspace(path: string, name?: string): Promise<{ id: string; name: string; path: string }>;
  setAutonomyStopped(stopped: boolean): Promise<{ stopped: boolean }>;
  sessionDetail(id: string): Promise<SessionDetail>;
  createSession(workspaceId: string, title?: string): Promise<SessionRecord>;
  sendMessage(sessionId: string, input: SendMessageInput): Promise<{ runId: string; sessionId: string }>;
  decideApproval(id: string, decision: ApprovalDecision): Promise<void>;
  answerQuestion(id: string, answer: string): Promise<void>;
  cancelRun(runId: string): Promise<void>;
  subscribe(onEvent: (event: FaradayEvent) => void): () => void;
  close(): Promise<void>;
}

export class HttpBackend implements ConsoleBackend {
  private readonly baseUrl: string;
  private readonly token: string;
  private readonly abort = new AbortController();

  constructor(baseUrl: string, token: string) {
    this.baseUrl = baseUrl.endsWith("/") ? baseUrl : `${baseUrl}/`;
    this.token = token;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    headers.set("authorization", `Bearer ${this.token}`);
    if (init.body && !headers.has("content-type")) headers.set("content-type", "application/json");
    const res = await fetch(new URL(`api${path}`, this.baseUrl), { ...init, headers, signal: init.signal ?? this.abort.signal });
    const data = (await res.json().catch(() => ({}))) as { error?: string };
    if (!res.ok) throw new Error(data.error ?? `Request failed (${res.status})`);
    return data as T;
  }

  bootstrap(): Promise<BootstrapState> {
    return this.request<BootstrapState>("/bootstrap");
  }

  addWorkspace(path: string, name?: string): Promise<{ id: string; name: string; path: string }> {
    return this.request("/workspaces", { method: "POST", body: JSON.stringify({ path, name }) });
  }

  setAutonomyStopped(stopped: boolean): Promise<{ stopped: boolean }> {
    return this.request("/autonomy/stop", { method: "POST", body: JSON.stringify({ stopped }) });
  }

  sessionDetail(id: string): Promise<SessionDetail> {
    return this.request<SessionDetail>(`/sessions/${id}`);
  }

  createSession(workspaceId: string, title?: string): Promise<SessionRecord> {
    return this.request<SessionRecord>("/sessions", { method: "POST", body: JSON.stringify({ workspaceId, title }) });
  }

  sendMessage(sessionId: string, input: SendMessageInput): Promise<{ runId: string; sessionId: string }> {
    return this.request(`/sessions/${sessionId}/messages`, { method: "POST", body: JSON.stringify(input) });
  }

  async decideApproval(id: string, decision: ApprovalDecision): Promise<void> {
    await this.request(`/approvals/${id}`, { method: "POST", body: JSON.stringify({ decision }) });
  }

  async answerQuestion(id: string, answer: string): Promise<void> {
    await this.request(`/questions/${id}/answer`, { method: "POST", body: JSON.stringify({ answer }) });
  }

  async cancelRun(runId: string): Promise<void> {
    await this.request(`/runs/${runId}/cancel`, { method: "POST", body: "{}" });
  }

  subscribe(onEvent: (event: FaradayEvent) => void): () => void {
    let closed = false;
    let controller = new AbortController();
    let reconnect: NodeJS.Timeout | null = null;
    const connect = async (): Promise<void> => {
      if (closed) return;
      controller = new AbortController();
      try {
        const res = await fetch(new URL("api/events", this.baseUrl), {
          headers: { authorization: `Bearer ${this.token}` },
          signal: controller.signal,
        });
        if (!res.ok || !res.body) throw new Error("stream unavailable");
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (!closed) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let index = buffer.indexOf("\n\n");
          while (index >= 0) {
            const frame = buffer.slice(0, index);
            buffer = buffer.slice(index + 2);
            for (const line of frame.split("\n")) {
              if (!line.startsWith("data: ")) continue;
              try {
                onEvent(JSON.parse(line.slice(6)) as FaradayEvent);
              } catch {
                // ignore malformed frame
              }
            }
            index = buffer.indexOf("\n\n");
          }
        }
      } catch {
        // reconnect below
      }
      if (!closed) reconnect = setTimeout(() => void connect(), 1200);
    };
    void connect();
    return () => {
      closed = true;
      controller.abort();
      if (reconnect) clearTimeout(reconnect);
    };
  }

  async close(): Promise<void> {
    this.abort.abort();
  }
}

export class ServiceBackend implements ConsoleBackend {
  private readonly service: FaradayService;
  private readonly port: number;

  constructor(service: FaradayService, port = 0) {
    this.service = service;
    this.port = port;
  }

  bootstrap(): Promise<BootstrapState> {
    return this.service.bootstrap(this.port);
  }

  async addWorkspace(path: string, name?: string): Promise<{ id: string; name: string; path: string }> {
    return this.service.sessions.addWorkspace({ path, name });
  }

  async setAutonomyStopped(stopped: boolean): Promise<{ stopped: boolean }> {
    return this.service.setAutonomyStopped(stopped);
  }

  async sessionDetail(id: string): Promise<SessionDetail> {
    const session = this.service.sessions.getSession(id);
    if (!session) throw new Error("Session not found.");
    return {
      session,
      events: this.service.store.listEvents(session.id),
      runs: this.service.store.listSessionRuns(session.id),
      artifacts: this.service.store.listArtifacts(session.id),
      checks: this.service.store.listChecks(session.id),
      approvals: this.service.store.listApprovals(undefined, 100).filter((a) => a.sessionId === session.id),
      questions: this.service.store.listQuestions(100).filter((q) => q.sessionId === session.id),
    };
  }

  async createSession(workspaceId: string, title?: string): Promise<SessionRecord> {
    return this.service.sessions.createSession(workspaceId, title);
  }

  async sendMessage(sessionId: string, input: SendMessageInput): Promise<{ runId: string; sessionId: string }> {
    const { access } = resolveRunDefaults(this.service.config.config.harness, { access: input.access });
    if (access === "full" && input.confirmFull !== FULL_ACCESS_PHRASE) {
      throw new Error(`Type exactly "${FULL_ACCESS_PHRASE}" to use Full access.`);
    }
    return this.service.runControl.startTurn(sessionId, {
      text: input.text,
      mode: input.mode,
      access,
      confirmFull: input.confirmFull,
      route: input.route,
    });
  }

  async decideApproval(id: string, decision: ApprovalDecision): Promise<void> {
    this.service.runControl.decideApproval(id, decision);
  }

  async answerQuestion(id: string, answer: string): Promise<void> {
    this.service.runControl.answerQuestion(id, answer);
  }

  async cancelRun(runId: string): Promise<void> {
    this.service.runControl.cancelRun(runId);
  }

  subscribe(onEvent: (event: FaradayEvent) => void): () => void {
    return this.service.subscribe(onEvent);
  }

  async close(): Promise<void> {
    this.service.close();
  }
}

export async function createBackend(): Promise<ConsoleBackend> {
  const url = process.env.FARADAY_DAEMON_URL;
  const token = process.env.FARADAY_DAEMON_TOKEN ?? "";
  if (url) return new HttpBackend(url, token);
  const service = new FaradayService({ dataDir: defaultDataDir(), seedSample: true, workDir: defaultWorkDir(), startScheduler: true });
  await service.init();
  return new ServiceBackend(service);
}
