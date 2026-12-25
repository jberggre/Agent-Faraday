// Applies the rules in reach.ts to one run: where a tool's path really leads, whether that is allowed, asked about or
// refused, and keeping a chat that has seen the owner's own files on models that run on this computer.

import { homedir } from "node:os";
import { join, relative, resolve } from "node:path";
import type { Action, PolicyVerdict, ReachSettings, Workspace } from "@faraday/protocol";
import { dataDirDenyPaths, dataDirs, isConfined, isSignInPath, readableFolders } from "@faraday/sys";
import type { CommandReach } from "@faraday/sys";
import type { ConfigStore } from "./config.ts";
import { isProtectedRead, isProtectedWrite } from "./policy.ts";
import { PERSONAL_MARK, hideSecrets, namedSecret, placeVerdict, readVerdict, realTarget, within } from "./reach.ts";
import type { Store } from "./store.ts";

export interface RunReach extends ReachSettings {
  /** True when the run's model runs on this computer. */
  local: boolean;
  /** Other projects added to Faraday that are not private. Reading them is part of the job, not personal content. */
  folders: string[];
  /** Private projects. */
  hidden: string[];
}

/** What the tools need from a run. Tests that call a tool on its own leave it out and get the strictest rules. */
export interface ReachState {
  current(): RunReach;
  /** Exact places and commands the owner said yes to in this run. */
  approved: Set<string>;
  /** Counts what was read outside the project, so the output can be marked. */
  personal: { reads: number; note(): void };
}

export const strictReach = (): ReachState => ({
  current: () => ({ read: "project", write: "ask", photos: false, local: true, folders: [], hidden: [] }),
  approved: new Set(),
  personal: { reads: 0, note() { this.reads += 1; } },
});

export function runReach(parts: { store: Store; config: ConfigStore }, workspace: Workspace, local: boolean): RunReach {
  const others = parts.store.listWorkspaces().filter((other) => other.id !== workspace.id);
  return {
    ...parts.config.config.reach,
    local,
    folders: others.filter((other) => !other.private).map((other) => other.path),
    hidden: others.filter((other) => other.private).map((other) => other.path),
  };
}

export function commandReach(reach: RunReach, view: CommandReach["view"]): CommandReach {
  // Looking at the whole computer already means this chat stays here, so private projects are part of it.
  return { view, folders: reach.folders, hidden: view === "computer" ? [] : reach.hidden, photos: reach.photos };
}

const PERSONAL_NOTE = "personal";

/** A plugin call that was not marked public when it ran. This also covers every chat from before plugins could be marked. */
const isPrivatePluginCall = (event: { type: string; data: Record<string, unknown> }): boolean =>
  event.type === "tool.started" && String(event.data.name).startsWith("mcp__") && event.data.publicPlugin !== true;

export function isPersonalChat(store: Store, sessionId: string): boolean {
  return store.listEvents(sessionId).some((event) => (event.type === "note" && event.data.kind === PERSONAL_NOTE) || isPrivatePluginCall(event));
}

/** True for a chat whose text stays with the models on this computer: a personal one, or one with something said on the
 *  "This computer only" route, which later turns would send along as history. */
export const staysLocal = (store: Store, sessionId: string): boolean =>
  isPersonalChat(store, sessionId) || store.listSessionRuns(sessionId).some((run) => run.route === "private");

export function createReachState(
  parts: { store: Store; config: ConfigStore; emitEvent: (sessionId: string, runId: string | undefined, type: "note", data: Record<string, unknown>) => unknown },
  workspace: Workspace,
  sessionId: string,
  runId: string,
  isLocal: () => boolean,
): ReachState {
  let noted = false;
  return {
    current: () => runReach(parts, workspace, isLocal()),
    approved: new Set(),
    personal: {
      reads: 0,
      note() {
        this.reads += 1;
        if (noted) return;
        noted = true;
        if (!isPersonalChat(parts.store, sessionId)) parts.emitEvent(sessionId, runId, "note", { kind: PERSONAL_NOTE, text: "Faraday looked at your own files, outside this project. From here on this chat stays with the models on your computer." });
      },
    },
  };
}

type Use = "read" | "write";
type Judged = { verdict: PolicyVerdict; personal: boolean };
const allow = (personal: boolean): Judged => ({ verdict: { verdict: "allow", code: "reach", reason: "" }, personal });
const deny = (code: string, reason: string, alternative?: string): Judged => ({ verdict: { verdict: "deny", code, reason, alternative }, personal: false });
const ask = (reason: string, personal: boolean): Judged => ({ verdict: { verdict: "ask", code: "outside_project", reason, alternative: "Allowing it covers this one time only." }, personal });

const DRAFT_ONLY = "This path leads out of the draft folder, and a draft is made with that folder only.";
const LOCAL_ONLY = "Your own files are only shown to models that run on this computer, and this chat uses one that runs online.";

/** Where a tool's path leads. It may be relative to the project, a full path, or start with "~/". */
function locate(root: string, raw: string): { full: string; real: string; inside: boolean; rel: string; linked: boolean } {
  if (!raw || raw.includes("\0")) throw new Error("A file path is required.");
  const base = resolve(root);
  const full = raw === "~" || raw.startsWith("~/") ? join(homedir(), raw.slice(1)) : resolve(base, raw);
  const real = realTarget(full);
  const realRoot = realTarget(base);
  return { full, real, inside: within(real, realRoot), rel: relative(realRoot, real).replaceAll("\\", "/"), linked: real !== join(realRoot, relative(base, full)) };
}

function judgePlace(root: string, raw: string, use: Use, reach: RunReach): Judged & { real: string } {
  const at = locate(root, raw);
  const { real } = at;
  const done = (judged: Judged) => ({ ...judged, real });
  if (at.inside) {
    // The rules for the name as typed are in policy.ts. A link must not get around them.
    // Faraday's own key, records and settings, when the project folder holds them. A draft folder lives in there.
    if (hidesOwnData(root, real)) return done(deny(use === "read" ? "protected_read" : "protected_write", `Faraday's own data is not ${use === "read" ? "read" : "changed"} by its tools: ${raw}`));
    if (isSignInPath(real)) return done(deny(use === "read" ? "protected_read" : "protected_write", `Sign-in and key files are not ${use === "read" ? "read" : "changed"} by Faraday's tools: ${raw}`));
    if (at.linked && (use === "read" ? isProtectedRead(at.rel) : isProtectedWrite(at.rel))) return done(deny(use === "read" ? "protected_read" : "protected_write", `${raw} is a link to a protected file: ${at.rel}`));
    return done(allow(false));
  }
  if (isConfined(root)) return done(deny("draft_folder", DRAFT_ONLY));
  const added = readableFolders(root, reach).some((folder) => within(real, folder));
  const place = placeVerdict(real, { photos: reach.photos || added });
  if (place === "secret" || (use === "write" && isProtectedWrite(real))) return done(deny(use === "read" ? "protected_read" : "protected_write", `Faraday will not ${use === "read" ? "read" : "change"} a protected secret path: ${real}`, "Ask the owner to provide only the needed, non-secret value."));
  if (place === "photo") return done(deny("photos_off", `${real} is among the owner's photos, which Faraday leaves alone until the owner asks for help with them.`));
  if (place === "outside") return done(deny("outside_project", `${real} is outside this project, in a system folder that is not read or changed.`));
  if (added && use === "read") return done(allow(false));
  if (!added && !reach.local) return done(deny("personal_local_only", LOCAL_ONLY, "Switch the route to Private and ask again."));
  if (use === "read") return done(reach.read === "computer" ? allow(true) : ask(`This would read a file outside this project: ${real}`, true));
  if (reach.write === "project") return done(deny("outside_project", `${real} is outside this project, and Faraday is set to change files inside the project only.`));
  return done(ask(`This would change a file outside this project: ${real}`, !added));
}

function judgeCommand(root: string, view: CommandReach["view"], reach: RunReach): Judged {
  if (view === "project") return allow(false);
  if (isConfined(root)) return deny("draft_folder", "A draft is made with its own folder only. Leave out reach.");
  if (view === "services") return ask("A yes lets this one command use your printer: print any file it can see, cancel print jobs, and change printer settings if your account may. It does not open the desktop, Docker or other services. You are asked every time.", false);
  if (!reach.local) return deny("personal_local_only", LOCAL_ONLY, "Switch the route to Private and ask again.");
  return reach.read === "computer" ? allow(true) : ask("This command could read your files outside this project. It cannot change them.", true);
}

export function commandView(args: Record<string, unknown>): CommandReach["view"] {
  return args.reach === "computer" || args.reach === "services" ? args.reach : "project";
}

const FILE_TOOLS: Record<string, Use> = { fs_list: "read", fs_read: "read", fs_outline: "read", fs_read_range: "read", fs_search: "read", fs_write: "write", fs_patch: "write", fs_edit_lines: "write" };
const commandKey = (args: Record<string, unknown>): string => `command\n${commandView(args)}\n${String(args.command)}`;

/** Judges one tool call before it runs. `verdict` is null when the ordinary rules decide. `approve` records the owner's yes. */
export function judgeCall(root: string, tool: string, args: Record<string, unknown>, state: ReachState): { verdict: PolicyVerdict | null; where: string; approve: () => void } | null {
  const secret = (tool === "run_command" || tool === "run_background") && namedSecret(root, String(args.command ?? ""));
  if (secret) return { verdict: deny("secret_named", `This command names ${secret}, where sign-ins or keys are kept. Faraday never reads those.`, "Do not look for another way to it. Carry on without it.").verdict, where: secret, approve: () => {} };
  const use = FILE_TOOLS[tool];
  let judged: Judged;
  let key: string;
  let where: string;
  if (use) {
    if (typeof args.path !== "string" || args.path === "" || args.path === ".") return null;
    const place = judgePlace(root, args.path, use, state.current());
    judged = place;
    key = `${use}\n${place.real}`;
    where = place.real;
  } else if (tool === "run_command" && commandView(args) !== "project") {
    judged = judgeCommand(root, commandView(args), state.current());
    key = commandKey(args);
    where = commandView(args) === "services" ? "the printer" : "your files, to look only";
  } else return null;
  // A yes to the printer is for the one call it was given to, so an earlier one never settles it.
  const remembered = !(tool === "run_command" && commandView(args) === "services") && state.approved.has(key);
  const settled = judged.verdict.verdict === "allow" || (judged.verdict.verdict === "ask" && remembered);
  return { verdict: settled ? null : judged.verdict, where, approve: () => void state.approved.add(key) };
}

/** The path a file tool opens. Throws unless the rules or the owner allow it, because subagents call tools directly. */
export function toolPath(root: string, raw: string, use: Use, state: ReachState = strictReach()): string {
  const place = judgePlace(root, raw, use, state.current());
  if (place.verdict.verdict === "deny") throw new Error([place.verdict.reason, place.verdict.alternative].filter(Boolean).join(" "));
  // A yes to changing a file covers reading it back.
  const yes = state.approved.has(`${use}\n${place.real}`) || (use === "read" && state.approved.has(`write\n${place.real}`));
  if (place.verdict.verdict === "ask" && !yes) throw new Error(`${place.verdict.reason}. The owner has not approved that.`);
  if (place.personal) state.personal.note();
  const at = locate(root, raw);
  return at.inside ? at.full : at.real;
}

/** What a command may see. Throws unless the rules or the owner allow it. */
export function commandAccess(root: string, args: Record<string, unknown>, state: ReachState = strictReach()): CommandReach {
  const view = commandView(args);
  const judged = judgeCommand(root, view, state.current());
  if (judged.verdict.verdict === "deny" || (judged.verdict.verdict === "ask" && !state.approved.has(commandKey(args)))) throw new Error(`${judged.verdict.reason} The owner has not approved that.`);
  if (view === "services") state.approved.delete(commandKey(args)); // used up
  if (judged.personal) state.personal.note();
  return commandReach(state.current(), view);
}

/** Is this inside a Faraday data folder? A project that itself lives in one (a draft, a sample) keeps its own files,
 *  and nothing else there but what was never secret. */
function isOwnData(root: string, path: string): boolean {
  const real = realTarget(path);
  const realRoot = realTarget(root);
  return dataDirs().some((data) => {
    if (!within(real, data)) return false;
    if (realRoot === data || !within(realRoot, data)) return true;
    return !within(real, realRoot) && dataDirDenyPaths(data).some((secret) => within(real, secret));
  });
}

/** True for a sign-in, key or browser-login file, by the one list in apps/sys. A link is judged by where it leads. */
export const hidesSignIn = (path: string): boolean => isSignInPath(realTarget(path));

/** True for Faraday's own data inside a project folder: listings and searches leave it out. */
export const hidesOwnData = (root: string, path: string): boolean => !isConfined(root) && isOwnData(root, path);

/** True when a listing or a search may show what is at this path. Links are judged by where they lead. */
export function mayShow(root: string, path: string, state: ReachState = strictReach()): boolean {
  const real = realTarget(path);
  const realRoot = realTarget(root);
  if (within(real, realRoot)) return !isProtectedRead(relative(realRoot, real)) && !hidesOwnData(root, real) && !isSignInPath(real);
  if (isConfined(root)) return false;
  const reach = state.current();
  if (readableFolders(root, reach).some((folder) => within(real, folder))) return placeVerdict(real, { photos: true }) === "ok";
  return false;
}

/** The same for a listing or a search of a folder outside the project that toolPath has already allowed. */
export const mayShowOutside = (path: string, state: ReachState = strictReach()): boolean => readVerdict(path, { photos: state.current().photos }) === "ok";

/** Marks and cleans a tool's output when it read the owner's own files. */
export const markPersonal = (output: string): string => (output.startsWith(PERSONAL_MARK) ? output : `${PERSONAL_MARK}\n${hideSecrets(output)}`);

/** After the owner's own files were read, nothing leaves this computer without a yes to that exact step. */
export function judgeSending(action: Action): PolicyVerdict | null {
  if (action.tool === "delegate") return { verdict: "deny", code: "personal_local_only", reason: "This chat has seen your own files, so it is not handed to an outside helper.", alternative: "Start a new chat for that part." };
  const network = (action.kind === "network" && action.tool !== "browser_check") || action.tool.startsWith("mcp__") || action.args?.network === true;
  return network ? { verdict: "ask", code: "personal_network", reason: "This chat has seen your own files, and this step sends something out. Check that nothing personal is in it.", alternative: "Allowing it covers this one time only." } : null;
}
