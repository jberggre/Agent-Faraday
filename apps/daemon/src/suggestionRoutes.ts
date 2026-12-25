// Proactive help: the scan timer, the limits on how often Faraday speaks up or drafts unasked, and the owner's answers
// on the Today card. The server calls the routes only after the token check. State is one WeakMap entry per service.
// Only the local model is ever used here. Limits are counted in code, never left to the model.
import { existsSync, rmSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join } from "node:path";
import type { FaradayService } from "@faraday/kernel";
import { notice } from "./notify.ts";
import type { Workspace } from "@faraday/protocol";
// Relative imports: the suggestions folder is not in the package index.
import { confineWorkspace } from "@faraday/sys";
import { applyDraft, draftWork, isDraftDir, makeDraft, showDraft, type CodeRunner, type DraftDeps } from "../../../packages/kernel/src/suggestions/drafts.ts";
import { waitForGpuTurn } from "../../../packages/kernel/src/gpuTurns.ts";
import { isStepLimitError } from "../../../packages/kernel/src/stepLimit.ts";
import { assertMaySend, isLocalModel } from "../../../packages/kernel/src/reach.ts";
import { lookWithOllama } from "../../../packages/kernel/src/imageCheck.ts";
import { dataDisks, documentFacts, OPEN_TEST, FACTS_PER_SCAN, isFileKey, readDocument, sharedRules, type DocumentRules } from "../../../packages/kernel/src/suggestions/documents.ts";
import { findIdeas, subjectKeys } from "../../../packages/kernel/src/suggestions/ideas.ts";
import { collectFacts, localDay, readCommand, type Exec } from "../../../packages/kernel/src/suggestions/sources.ts";
import { SuggestionStore } from "../../../packages/kernel/src/suggestions/suggestionStore.ts";
import { SOURCES, type Chat, type Maker, type Observation, type ScanResult, type SourceId, type Suggestion } from "../../../packages/kernel/src/suggestions/types.ts";

/** Test seams. Production uses the defaults. */
export interface SuggestionOptions {
  now?: () => Date;
  chat?: Chat;
  exec?: Exec;
  runCode?: CodeRunner;
  makeDraft?: typeof makeDraft;
  timerMs?: number;
  outDir?: string;
  /** The rules for reading the owner's files. */
  rules?: DocumentRules;
  /** Where to look for files. */
  roots?: string[];
}

export interface SuggestionRouteResult {
  status: number;
  body: Record<string, unknown>;
}

interface State {
  store: SuggestionStore;
  options: SuggestionOptions;
  timer: NodeJS.Timeout | null;
  abort: AbortController;
  /** What Faraday is doing right now. One thing at a time. */
  busy: "scan" | "draft" | null;
}

const DAY_MS = 86_400_000;
const SNOOZE_MS = 14 * DAY_MS;
const TICK_MS = 15 * 60 * 1000;
export const SCAN_EVERY_MS = 6 * 60 * 60 * 1000;
export const MAX_NEW_PER_DAY = 3;
export const MAX_WAITING = 5;
export const MAX_DRAFTS_PER_DAY = 2;
const CHAT_TIMEOUT_MS = 600_000;
const STOP_CHECK_MS = 500;
/** A code draft that uses all steps of a run goes on in the same copy, this many runs at most. */
const MAX_DRAFT_ROUNDS = 3;
const CONTINUE_DRAFT = "Continue the same work in this copy from where you stopped. Finish what is left, check it, and end with the summary that was asked for.";
const WAITING = new Set(["proposed", "drafting", "ready", "failed"]);
const ACTIVE_RUN = new Set(["queued", "planning", "acting", "awaiting_approval", "checking", "reviewing"]);
const RESTART_NOTE = "Faraday restarted before this draft was finished. You can start it again.";

/** Off in a new install until the owner turns it on. */
const ASK_FIRST: SourceId[] = ["documents"];

const states = new WeakMap<FaradayService, State>();

function stateFor(service: FaradayService): State {
  const cached = states.get(service);
  if (cached) return cached;
  const path = join(service.dataDir, "suggestions.db");
  const isNew = !existsSync(path);
  const store = new SuggestionStore(path);
  // A new owner is asked first. An install that already has this database keeps what its owner chose.
  if (isNew) store.setMeta("sources_off", JSON.stringify(ASK_FIRST));
  const state: State = { store, options: {}, timer: null, abort: new AbortController(), busy: null };
  states.set(service, state);
  return state;
}

const fail = (status: number, error: string): SuggestionRouteResult => ({ status, body: { ok: false, error } });
const ok = (body: Record<string, unknown>): SuggestionRouteResult => ({ status: 200, body: { ok: true, ...body } });
const clock = (state: State): Date => state.options.now?.() ?? new Date();

/** The workspace a model call is attributed to: a private one when there is one. */
function chatWorkspace(service: FaradayService): Workspace {
  const all = service.store.listWorkspaces();
  const workspace = all.find((w) => w.private) ?? all[0];
  if (!workspace) throw new Error("Open a project in Faraday first.");
  return workspace;
}

interface Job {
  signal: AbortSignal;
  end: () => void;
}

/** One scan or draft. Its signal ends everything in it when Faraday closes or, with `heedStop`, when STOP is turned on. */
function startJob(service: FaradayService, state: State, heedStop: boolean): Job {
  const stop = new AbortController();
  const check = () => {
    if (service.autonomyState().stopped) stop.abort(new Error("Stopped by the STOP switch."));
  };
  if (heedStop) check();
  const timer = heedStop ? setInterval(check, STOP_CHECK_MS) : null;
  return { signal: AbortSignal.any([state.abort.signal, stop.signal]), end: () => { if (timer) clearInterval(timer); } };
}

/** The helper's own model. It did best in the tests on the owner's computer, and a larger main model took up to 13 minutes a call. */
const HELPER_MODEL = "gemma4:12b";

/** The local model only. */
function localChat(service: FaradayService, state: State, heedStop: boolean, signal: AbortSignal): Chat {
  return async (messages) => {
    signal.throwIfAborted();
    // The signal follows the switch within half a second. Asking here closes that gap.
    if (heedStop && service.autonomyState().stopped) throw new Error("Stopped by the STOP switch.");
    if (state.options.chat) return state.options.chat(messages);
    const { adapter } = await service.gateway.resolve("private", true, HELPER_MODEL);
    if (adapter.kind !== "local" || !isLocalModel(adapter)) throw new Error("The local model is not available right now.");
    assertMaySend(adapter, messages);
    // Image renders go first. Closing Faraday or turning STOP on ends the wait.
    await waitForGpuTurn({ configDir: service.config.configDir, adapter, signal });
    const response = await adapter.chat({ messages, tools: [], workspace: chatWorkspace(service), mode: "plan", privateMode: true, think: false, timeoutMs: CHAT_TIMEOUT_MS, signal });
    return response.text;
  };
}

/** Asks the local model that can see about one picture in a draft. */
function localLook(service: FaradayService, signal: AbortSignal): NonNullable<DraftDeps["look"]> {
  return async (path, question) => {
    signal.throwIfAborted();
    const { adapter } = await service.gateway.resolve("private", true, HELPER_MODEL);
    await waitForGpuTurn({ configDir: service.config.configDir, adapter, signal });
    const { verdict } = await lookWithOllama({ path: basename(path), question }, dirname(path), signal);
    signal.throwIfAborted();
    return verdict;
  };
}

/** Faraday's own build mode in the draft copy: private, so no network, and every approval it asks for is refused. */
function codeRunner(service: FaradayService): CodeRunner {
  return async (dir, title, prompt, signal) => {
    const workspace = service.sessions.addWorkspace({ path: dir, name: "Faraday drafts", private: true });
    if (!workspace.private) service.sessions.setWorkspacePrivate(workspace.id, true);
    const session = service.sessions.createSession(workspace.id, `Draft: ${title}`);
    for (let round = 1; ; round += 1) {
      const handle = service.runControl.startTurn(session.id, { text: round === 1 ? prompt : CONTINUE_DRAFT, mode: "build", access: "auto", route: "private" }, { autonomous: true, model: HELPER_MODEL, approve: async () => "deny" });
      const cancel = () => service.runControl.cancelRun(handle.runId);
      if (signal?.aborted) cancel();
      signal?.addEventListener("abort", cancel, { once: true });
      const result = await service.runControl.waitForRun(handle.runId).finally(() => signal?.removeEventListener("abort", cancel));
      if (result.status === "done") return { ok: true, text: result.text, sessionId: session.id };
      const outOfSteps = isStepLimitError(result.error);
      if (outOfSteps && round < MAX_DRAFT_ROUNDS) {
        // The signal follows the STOP switch with a short delay. Waiting that long means no new round starts after STOP.
        await new Promise((done) => setTimeout(done, STOP_CHECK_MS * 1.2));
        if (!signal?.aborted) continue;
      }
      // The report ends with how to go on in a chat, which is not how a card works.
      const report = outOfSteps ? result.text.replace(/\s*Send the same request again[\s\S]*$/, "") : "";
      return { ok: false, text: report || (result.error ?? ""), sessionId: session.id };
    }
  };
}

/** True when nothing of the owner's is running: no Faraday run, and the graphics card is not busy with other work. */
async function isIdle(service: FaradayService, state: State): Promise<boolean> {
  if (service.store.listRuns(50).some((r) => ACTIVE_RUN.has(r.status))) return false;
  const load = (await (state.options.exec ?? readCommand)("nvidia-smi", ["--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"])).split("\n").map(Number);
  return !load.some((n) => n > 25);
}

/** True when an idea rests on one of the owner's own files or on a project they marked private, so nothing about it may go into a web search. */
function isPrivateIdea(service: FaradayService, card: Suggestion): boolean {
  if (card.factKeys.some(isFileKey)) return true;
  return service.store.listWorkspaces().some((w) => {
    if (!w.private) return false;
    return card.project === w.path || card.factKeys.some((key) => key.startsWith(`project:${w.path}:`) || (key.startsWith("history:") && service.store.getSession(key.slice("history:".length))?.workspaceId === w.id));
  });
}

/** Kinds of work Faraday can draft before being asked. All off until the owner turns one on, because a poor draft costs trust. */
const AUTO_DRAFTS: Array<{ id: Maker; label: string }> = [
  { id: "files", label: "Written guides and settings files" },
  { id: "code", label: "Changes to a project, in a separate copy" },
  { id: "design", label: "Designs to 3D print" },
];
const autoDraftKinds = (store: SuggestionStore) => new Set(store.readJson<Maker[]>("auto_draft_kinds", []));

const outFolder = (state: State) => state.options.outDir ?? join(homedir(), "Faraday Drafts");

const offSources = (store: SuggestionStore) => new Set(store.readJson<SourceId[]>("sources_off", []));

function saveScan(state: State, outcome: ScanResult["outcome"], detail: string): void {
  state.store.setMeta("last_scan", JSON.stringify({ at: clock(state).getTime(), outcome, detail } satisfies ScanResult));
}

const rulesFor = (service: FaradayService, state: State): DocumentRules => state.options.rules ?? sharedRules(service.dataDir);
const readFolder = (service: FaradayService) => join(service.dataDir, "file-reading");

/** What is still open in the owner's files. Reads a few per scan and stops when the owner starts a run. */
async function fileFacts(service: FaradayService, state: State, chat: Chat, signal: AbortSignal, now: Date): Promise<Observation[]> {
  const rules = rulesFor(service, state);
  if (state.store.getMeta("open_test") !== OPEN_TEST) {
    state.store.files.forget(state.store.files.list().map((file) => file.path));
    state.store.setMeta("open_test", OPEN_TEST);
  }
  let mounts = "";
  try {
    mounts = readFileSync("/proc/self/mounts", "utf8");
  } catch {
    // Only the home folder then.
  }
  return documentFacts({
    roots: state.options.roots ?? [homedir(), ...dataDisks(mounts)],
    skip: [service.dataDir, outFolder(state)],
    rules, chat, signal,
    memory: state.store.files,
    workDir: readFolder(service),
    home: homedir(),
    today: localDay(now),
    now: now.getTime(),
    keepGoing: () => !service.store.listRuns(50).some((r) => ACTIVE_RUN.has(r.status)),
  });
}

/** One look around: collect facts, retire ideas that are no longer true, think, and keep the best new ones. */
async function scan(service: FaradayService, state: State, signal: AbortSignal): Promise<void> {
  const { store } = state;
  const now = clock(state);
  const at = now.getTime();
  const off = offSources(store);
  const facts = await collectFacts(
    {
      exec: state.options.exec ?? readCommand,
      now,
      workspaces: service.store.listWorkspaces(),
      sessions: service.store.listSessions(60),
      runs: service.store.listRuns(300),
      expiredApprovals: service.store.listApprovals("expired", 100).filter((a) => a.createdAt * 1000 > at - 14 * DAY_MS).length,
      dataDir: service.dataDir,
    },
    off,
  );
  const chat = localChat(service, state, true, signal);
  const files = off.has("documents") ? [] : await fileFacts(service, state, chat, signal, now);
  const seen = new Set([...facts, ...files].map((f) => f.key));
  for (const s of store.list()) {
    if (!["proposed", "failed"].includes(s.status) || subjectKeys(s.factKeys).some((key) => seen.has(key))) continue;
    store.update(s.id, { status: "expired", note: "This is no longer the case.", updatedAt: at });
  }
  if (facts.length + files.length === 0) return saveScan(state, "nothing", "There was nothing to look at.");

  const past = store.list();
  const today = localDay(now);
  const newToday = past.filter((s) => localDay(new Date(s.createdAt)) === today).length;
  const waiting = past.filter((s) => WAITING.has(s.status)).length;
  const room = Math.min(MAX_NEW_PER_DAY - newToday, MAX_WAITING - waiting);
  if (room <= 0) return saveScan(state, "skipped", "There are already enough suggestions waiting for you.");

  const profile = off.has("facts") ? [] : service.store.listFacts(50).map((f) => f.text);
  const ideas = await findIdeas(chat, { facts, profile, past, today }, at);
  // The files get a pass of their own. So nothing from a personal file can end up, unmarked, in an idea about something
  // else, and a file that tries to steer Faraday cannot touch the other ideas.
  if (files.length > 0) {
    const around = facts.filter((f) => f.source === "dates" || f.key.endsWith(":recent"));
    const fromFiles = await findIdeas(chat, { facts: [...files.slice(0, FACTS_PER_SCAN), ...around], profile, past: [...past, ...ideas], today }, at);
    ideas.push(...fromFiles.filter((idea) => idea.factKeys.some(isFileKey)));
    ideas.sort((a, b) => b.score - a.score);
  }
  for (const idea of ideas.slice(0, room)) store.add(idea);
  const kept = Math.min(ideas.length, room);
  if (kept > 0) notice(service, "suggestion");
  saveScan(state, kept > 0 ? "ideas" : "nothing", kept > 0 ? `Found ${kept} new way(s) to help.` : "Looked around and found nothing worth interrupting you for.");
}

async function runScan(service: FaradayService, state: State): Promise<void> {
  if (state.busy) return;
  state.busy = "scan";
  const job = startJob(service, state, true);
  try {
    await scan(service, state, job.signal);
  } catch (error) {
    if (!state.abort.signal.aborted) saveScan(state, "skipped", errorText(error, job.signal));
  } finally {
    job.end();
    state.busy = null;
  }
}

/** Why the work ended. After a stop, that is the reason, whatever the interrupted step said. */
function errorText(error: unknown, signal: AbortSignal): string {
  const cause: unknown = signal.aborted ? signal.reason : error;
  return cause instanceof Error ? cause.message : String(cause);
}

/** Makes one draft and writes the outcome to the card. `asked` is false when Faraday starts it on its own. */
async function runDraft(service: FaradayService, state: State, card: Suggestion, asked: boolean, change = ""): Promise<void> {
  state.busy = "draft";
  // An owner's own request still works while STOP is on. Turning STOP on during a draft ends it.
  const stoppedBefore = service.autonomyState().stopped;
  const job = startJob(service, state, !stoppedBefore);
  const deps: DraftDeps = {
    dataDir: service.dataDir,
    chat: localChat(service, state, !stoppedBefore, job.signal),
    // A draft nobody asked for never uses the internet, and neither does one about a private project.
    search: async (query) => (asked && !isPrivateIdea(service, card) ? service.webSearch(query, 5) : ""),
    runCode: state.options.runCode ?? codeRunner(service),
    look: state.options.chat ? undefined : localLook(service, job.signal),
    readFile: async (path) => {
      if (offSources(state.store).has("documents")) return "";
      return readDocument(path, rulesFor(service, state), readFolder(service));
    },
    signal: job.signal,
  };
  try {
    const profile = offSources(state.store).has("facts") ? [] : service.store.listFacts(50).map((f) => f.text);
    const result = await (state.options.makeDraft ?? makeDraft)(deps, card, profile, change);
    if (state.abort.signal.aborted) return;
    state.store.update(card.id, { status: "ready", draftDir: result.dir, sessionId: result.sessionId, note: result.note, updatedAt: clock(state).getTime() });
    notice(service, "draft");
  } catch (error) {
    if (state.abort.signal.aborted) return;
    const message = errorText(error, job.signal);
    // A failed change keeps the draft the owner already had.
    const kept = isDraftDir(service.dataDir, card.draftDir);
    state.store.update(card.id, { status: kept ? "ready" : "failed", note: kept ? `The change did not work, so this is the earlier draft. ${message}` : message, updatedAt: clock(state).getTime() });
  } finally {
    job.end();
    state.busy = null;
  }
}

/** One timer step: wake snoozed ideas, scan when it is time, then make at most one draft. Exported for tests. */
export async function suggestionTick(service: FaradayService): Promise<void> {
  const state = states.get(service);
  if (!state || state.busy || service.autonomyState().stopped) return;
  const { store } = state;
  const now = clock(state);
  const at = now.getTime();
  let waiting = store.list().filter((s) => WAITING.has(s.status)).length;
  for (const s of store.list()) {
    if (s.status !== "snoozed" || (s.snoozedUntil ?? 0) > at || waiting >= MAX_WAITING) continue;
    store.update(s.id, { status: isDraftDir(service.dataDir, s.draftDir) ? "ready" : "proposed", snoozedUntil: null, updatedAt: at });
    waiting += 1;
  }
  if (now.getHours() < 7 || now.getHours() >= 22 || !(await isIdle(service, state))) return;
  if (at - store.readJson<ScanResult | { at: number }>("last_scan", { at: 0 }).at >= SCAN_EVERY_MS) await runScan(service, state);
  if (state.abort.signal.aborted || state.busy || service.autonomyState().stopped) return;

  const today = localDay(now);
  const made = store.readJson<{ day: string; count: number }>("auto_drafts", { day: today, count: 0 });
  const count = made.day === today ? made.count : 0;
  const kinds = autoDraftKinds(store);
  const next = store.list().filter((s) => s.status === "proposed" && s.autoDraft && kinds.has(s.maker)).sort((a, b) => b.score - a.score)[0];
  if (!next || count >= MAX_DRAFTS_PER_DAY || !(await isIdle(service, state)) || state.busy) return;
  const claimed = store.claim(next.id, ["proposed"]);
  if (!claimed) return;
  store.setMeta("auto_drafts", JSON.stringify({ day: today, count: count + 1 }));
  // Tried once. If it fails, the owner decides whether to try again.
  store.update(next.id, { autoDraft: false });
  await runDraft(service, state, claimed, false);
}

/** Opens the store, puts back any draft a restart cut short, and starts the timer. Calling it again changes nothing. */
export function startSuggestions(service: FaradayService, options: SuggestionOptions = {}): void {
  const state = stateFor(service);
  // Also after a restart: a draft's session can be opened and continued from the Work page.
  confineWorkspace(draftWork(service.dataDir));
  state.options = options;
  if (state.timer) return;
  for (const s of state.store.list()) {
    if (s.status !== "drafting") continue;
    state.store.update(s.id, { status: isDraftDir(service.dataDir, s.draftDir) ? "ready" : "proposed", note: RESTART_NOTE, updatedAt: Date.now() });
  }
  state.timer = setInterval(() => void suggestionTick(service).catch(() => undefined), options.timerMs ?? TICK_MS);
  state.timer.unref();
}

/** Stops the timer, ends any scan or draft and closes the store. Called when the daemon stops. */
export function closeSuggestions(service: FaradayService): void {
  const state = states.get(service);
  if (!state) return;
  states.delete(service);
  if (state.timer) clearInterval(state.timer);
  state.abort.abort();
  state.store.close();
}

/** Facts for the owner to confirm, from <dataDir>/config/suggested-facts.json (a list of text). None when there is no file. */
function proposedFacts(service: FaradayService): string[] {
  try {
    const raw = JSON.parse(readFileSync(join(service.dataDir, "config", "suggested-facts.json"), "utf8")) as unknown;
    return Array.isArray(raw) ? raw.filter((fact): fact is string => typeof fact === "string") : [];
  } catch {
    return [];
  }
}

function listBody(service: FaradayService, state: State): SuggestionRouteResult {
  const off = offSources(state.store);
  return ok({
    suggestions: state.store.list().filter((s) => WAITING.has(s.status)).sort((a, b) => Number(b.status === "ready") - Number(a.status === "ready") || b.score - a.score),
    lastScan: state.store.readJson<ScanResult | null>("last_scan", null),
    busy: state.busy,
    sources: SOURCES.map((s) => ({ ...s, on: !off.has(s.id) })),
    autoDrafts: AUTO_DRAFTS.map((kind) => ({ ...kind, on: autoDraftKinds(state.store).has(kind.id) })),
    proposedFacts: state.store.getMeta("facts_confirmed") === "1" ? [] : proposedFacts(service),
  });
}

function saveFacts(service: FaradayService, state: State, body: Record<string, unknown>): SuggestionRouteResult {
  const facts = body.facts;
  if (!Array.isArray(facts) || !facts.every((f) => typeof f === "string")) return fail(400, "facts must be a list of text");
  const lines = facts.flatMap((entry) => entry.split("\n")).map((line) => line.trim()).filter(Boolean);
  for (const text of lines) service.addFact({ text, scope: "project", source: "owner confirmed" });
  state.store.setMeta("facts_confirmed", "1");
  return ok({ saved: lines.length });
}

function setSource(state: State, body: Record<string, unknown>): SuggestionRouteResult {
  const source = SOURCES.find((s) => s.id === body.id);
  if (!source || typeof body.on !== "boolean") return fail(400, "Name a source and whether it is on.");
  const off = offSources(state.store);
  if (body.on) off.delete(source.id);
  else off.add(source.id);
  state.store.setMeta("sources_off", JSON.stringify([...off]));
  if (source.id === "documents" && !body.on) state.store.files.forget(state.store.files.list().map((f) => f.path));
  return ok({});
}

function setAutoDraft(state: State, body: Record<string, unknown>): SuggestionRouteResult {
  const kind = AUTO_DRAFTS.find((k) => k.id === body.maker);
  if (!kind || typeof body.on !== "boolean") return fail(400, "Name a kind of work and whether it is on.");
  const kinds = autoDraftKinds(state.store);
  if (body.on) kinds.add(kind.id);
  else kinds.delete(kind.id);
  state.store.setMeta("auto_draft_kinds", JSON.stringify([...kinds]));
  return ok({});
}

async function answer(service: FaradayService, state: State, card: Suggestion, action: string, body: Record<string, unknown>): Promise<SuggestionRouteResult | null> {
  const { store } = state;
  const at = clock(state).getTime();
  const hasDraft = isDraftDir(service.dataDir, card.draftDir);
  if (action === "accept" || action === "change") {
    const change = action === "change" && typeof body.text === "string" ? body.text.trim().slice(0, 2000) : "";
    if (action === "change" && !change) return fail(400, "Say what should be different.");
    if (state.busy) return fail(409, state.busy === "scan" ? "Faraday is looking around right now. Try again in a few minutes." : "Faraday is already making a draft. Try again when it is done.");
    const claimed = store.claim(card.id, action === "accept" ? ["proposed", "failed"] : ["ready"]);
    if (!claimed) return fail(409, "This suggestion has already moved on. Refresh the page.");
    void runDraft(service, state, claimed, true, change).catch(() => undefined);
    return { status: 202, body: { ok: true, suggestion: claimed } };
  }
  if (card.status === "drafting") return fail(409, "A draft is being made. Wait for it to finish.");
  if (!WAITING.has(card.status)) return fail(409, "This suggestion has already been answered.");
  if (action === "later") return ok({ suggestion: store.update(card.id, { status: "snoozed", snoozedUntil: at + SNOOZE_MS, updatedAt: at }) });
  if (action === "use") {
    if (card.status !== "ready" || !hasDraft) return fail(409, "There is no finished draft to use.");
    const note = await applyDraft(card, card.draftDir as string, outFolder(state));
    return ok({ suggestion: store.update(card.id, { status: "used", note, updatedAt: at }), message: note });
  }
  if (action === "discard" || action === "never") {
    if (hasDraft) rmSync(card.draftDir as string, { recursive: true, force: true });
    return ok({ suggestion: store.update(card.id, { status: action === "never" ? "never" : "discarded", draftDir: null, updatedAt: at }) });
  }
  return null;
}

/** Answers the suggestion routes. `parts` is the path split on "/" with "api" first. Null for a path it does not own. */
export async function routeSuggestions(service: FaradayService, method: string | undefined, parts: string[], body: Record<string, unknown>): Promise<SuggestionRouteResult | null> {
  if (parts[0] !== "api" || parts[1] !== "suggestions" || parts.length > 4) return null;
  const state = stateFor(service);
  const [, , id, action] = parts;
  try {
    if (method === "GET") {
      if (id === undefined) return listBody(service, state);
      if (action !== "draft") return null;
      const card = state.store.get(id);
      if (!card || !isDraftDir(service.dataDir, card.draftDir)) return fail(404, "There is no draft to show.");
      return ok({ files: showDraft(card.draftDir) });
    }
    if (method !== "POST" || id === undefined) return null;
    if (action === undefined) {
      if (id === "facts") return saveFacts(service, state, body);
      if (id === "sources") return setSource(state, body);
      if (id === "auto-drafts") return setAutoDraft(state, body);
      if (id !== "scan") return null;
      if (state.busy) return fail(409, "Faraday is already busy with this.");
      if (service.autonomyState().stopped) return fail(409, "The STOP switch is on. Turn it off first.");
      void runScan(service, state).catch(() => undefined);
      return { status: 202, body: { ok: true } };
    }
    const card = state.store.get(id);
    if (!card) return fail(404, "That suggestion was not found.");
    return await answer(service, state, card, action, body);
  } catch (error) {
    return fail(400, error instanceof Error ? error.message : String(error));
  }
}
