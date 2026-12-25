// The one button that links Claude Code or Antigravity: install if the owner pressed an install button, sign in in the
// vendor's own window, then run the check, going on by itself. Only the owner's press reaches this; no model tool does.
// Faraday never sees what is typed into the sign-in window.

import type { LinkResult, LinkStatus, LinkStep } from "@faraday/protocol";
import { redactSignIn } from "./redact.ts";
import { RequestError } from "../setup/controller.ts";

export const LINKABLE = {
  claude: { name: "Claude Code", install: "curl -fsSL https://claude.ai/install.sh | bash", signIn: "claude auth login" },
  agy: { name: "Antigravity CLI", install: "curl -fsSL https://antigravity.google/cli/install.sh | bash", signIn: "agy" },
} as const;

export type LinkId = keyof typeof LINKABLE;
export const isLinkable = (id: string): id is LinkId => Object.hasOwn(LINKABLE, id);

export interface LinkCheck {
  ok: boolean;
  problem?: "needs_sign_in" | "broken" | "timed_out" | "cancelled" | "failed";
  detail: string;
  /** How a wait for sign-in ended without one: the window was closed, or its program ended. */
  end?: "closed" | "ended";
}

/** Everything that touches the computer. connect/linkHost.ts is the real one. */
export interface LinkHost {
  /** Why helpers cannot be run here at all, or null. */
  refusal(id: LinkId): Promise<string | null>;
  find(id: LinkId): string | null;
  install(id: LinkId, signal: AbortSignal): Promise<{ ok: boolean; output: string }>;
  /** The vendor's own quick answer, or null when there is none and only the check can tell. */
  signedIn(id: LinkId, signal: AbortSignal): Promise<boolean | null>;
  /** False when no window could be opened. */
  openSignIn(id: LinkId): Promise<boolean>;
  /** Ends what runs in that window, which closes it. False when that could not be done. */
  closeSignIn(id: LinkId): boolean;
  /** Whether that window is still there, and whether its program still runs. */
  signInWindow(id: LinkId): "open" | "finished" | "closed";
  /** When a sign-in was saved since the window opened, where that can be seen for nothing. 0 otherwise. */
  signInSaved(id: LinkId): number;
  /** Where the vendor's installer writes, and whether something is there now. */
  target(id: LinkId): { path: string; exists: boolean };
  check(id: LinkId, signal: AbortSignal): Promise<LinkCheck>;
  proven(id: LinkId): boolean;
  lastNote(id: LinkId): string | undefined;
  pause(ms: number, signal: AbortSignal): Promise<void>;
  now(): number;
}

const SIGN_IN_LIMIT_MS = 10 * 60_000;

interface Job {
  step: LinkStep;
  result?: LinkResult;
  message: string;
  details?: string;
  abort: AbortController;
  done: Promise<void>;
  windowOpened?: boolean;
  nudge?: () => void;
}

const WORDS: Record<LinkResult, (name: string) => string> = {
  ready: (name) => `${name} is connected.`,
  unchecked: () => "Installed. Not checked yet.",
  not_installed: (name) => `${name} is not installed on this computer.`,
  broken: (name) => `${name} is on this computer but does not start. Installing it again should fix that.`,
  needs_sign_in: (name) => `You are not signed in to ${name}.`,
  failed: (name) => `The check did not pass. Details shows what ${name} said.`,
  timed_out: () => "The check took too long and was stopped. Check your internet connection, then try again.",
  cancelled: () => "Cancelled.",
  unavailable: () => "This computer cannot run it safely.",
};

export class HelperLinker {
  private readonly host: LinkHost;
  private readonly jobs = new Map<LinkId, Job>();

  constructor(host: LinkHost) {
    this.host = host;
  }

  private known(id: string): LinkId {
    if (!isLinkable(id)) throw new RequestError(404, "Unknown connection.");
    return id;
  }

  status(raw: string): LinkStatus {
    const id = this.known(raw);
    const info = LINKABLE[id];
    const path = this.host.find(id);
    let job = this.jobs.get(id);
    // A finished result stops counting once the computer has changed under it.
    if (job && job.step === "idle" && ((job.result === "ready" && !this.host.proven(id)) || (job.result === "not_installed" && path))) job = undefined;
    let result = job?.result;
    let message = job?.message ?? "";
    let details = job?.details;
    if (!job) {
      const note = this.host.lastNote(id);
      result = !path ? "not_installed" : this.host.proven(id) ? "ready" : note ? "failed" : "unchecked";
      message = WORDS[result](info.name);
      if (result === "failed" && note) details = redactSignIn(note);
    }
    return {
      id,
      name: info.name,
      step: job?.step ?? "idle",
      result: result ?? "unchecked",
      message,
      details,
      installCommand: info.install,
      signInCommand: info.signIn,
      ...this.places(id, result, path),
      windowOpened: job?.step === "signing_in" ? job.windowOpened : undefined,
    };
  }

  private places(id: LinkId, result: LinkResult | undefined, found: string | null) {
    if (result !== "broken" && result !== "not_installed") return {};
    const target = this.host.target(id);
    return {
      installsTo: target.path,
      replaces: target.exists ? target.path : undefined,
      leaves: result === "broken" && found && found !== target.path ? found : undefined,
    };
  }

  /** `install` is set only by a button that showed the command. */
  start(raw: string, options: { install?: boolean }): LinkStatus {
    const id = this.known(raw);
    const running = this.jobs.get(id);
    if (running && running.step !== "idle") return this.status(id);
    const job: Job = { step: "checking", message: "Checking…", abort: new AbortController(), done: Promise.resolve() };
    this.jobs.set(id, job);
    job.done = this.run(id, job, options.install === true).catch((error: unknown) => {
      this.finish(job, "failed", `Something went wrong. Details has the message.`, error instanceof Error ? error.message : String(error));
    });
    return this.status(id);
  }

  cancel(raw: string): LinkStatus {
    const id = this.known(raw);
    const job = this.jobs.get(id);
    if (job && job.step !== "idle") {
      job.abort.abort();
      job.nudge?.();
      const closed = job.windowOpened ? this.host.closeSignIn(id) : undefined;
      this.say(job, id, "cancelled", undefined, closed === undefined ? undefined : closed ? "Cancelled. The sign-in window was closed." : "Cancelled. You can close the sign-in window.");
    }
    return this.status(id);
  }

  /** "I have signed in": look now instead of at the next turn. */
  nudge(raw: string): LinkStatus {
    const id = this.known(raw);
    this.jobs.get(id)?.nudge?.();
    return this.status(id);
  }

  settled(raw: string): Promise<void> {
    return this.jobs.get(this.known(raw))?.done ?? Promise.resolve();
  }

  close(): void {
    for (const id of this.jobs.keys()) this.cancel(id);
  }

  private finish(job: Job, result: LinkResult, message?: string, details?: string): void {
    // A cancelled job keeps saying so, whatever its stopped programs report afterwards.
    if (job.result === "cancelled") return;
    job.step = "idle";
    job.result = result;
    job.message = message ?? "";
    job.details = details ? redactSignIn(details).slice(0, 1500) : undefined;
  }

  private say(job: Job, id: LinkId, result: LinkResult, details?: string, message?: string): void {
    this.finish(job, result, message ?? WORDS[result](LINKABLE[id].name), details);
  }

  private enter(job: Job, step: LinkStep, message: string): void {
    job.step = step;
    job.message = message;
  }

  private async run(id: LinkId, job: Job, mayInstall: boolean): Promise<void> {
    const signal = job.abort.signal;
    const { name } = LINKABLE[id];
    const refused = await this.host.refusal(id);
    if (signal.aborted) return;
    if (refused) return this.say(job, id, "unavailable", undefined, refused);

    let installed = false;
    const install = async (): Promise<boolean> => {
      this.enter(job, "installing", `Installing ${name}. This can take a few minutes.`);
      const out = await this.host.install(id, signal);
      installed = true;
      if (signal.aborted) return false;
      if (out.ok && this.host.find(id)) return true;
      this.say(job, id, "failed", out.output, `${name} could not be installed. Details shows what the installer said.`);
      return false;
    };
    if (!this.host.find(id)) {
      if (!mayInstall) return this.say(job, id, "not_installed");
      if (!(await install())) return;
    }

    let waited = false;
    this.enter(job, "checking", "Checking…");
    let check = (await this.host.signedIn(id, signal)) === false && !signal.aborted ? undefined : await this.check(id, job);
    for (;;) {
      if (signal.aborted) return;
      if (!check) {
        waited = true;
        check = await this.signIn(id, job);
        continue;
      }
      if (check.ok) return this.say(job, id, "ready");
      if (check.problem === "broken") {
        if (!mayInstall || installed) return this.say(job, id, "broken", check.detail);
        if (!(await install())) return;
        this.enter(job, "checking", "Checking…");
        check = (await this.host.signedIn(id, signal)) === false ? undefined : await this.check(id, job);
        continue;
      }
      if (check.problem === "needs_sign_in") {
        if (!waited) {
          check = undefined;
          continue;
        }
        if (check.end) {
          return this.say(job, id, "needs_sign_in", check.detail, check.end === "closed"
            ? "The sign-in window was closed before sign-in finished."
            : "Sign-in was not finished. Press the button to try again.");
        }
        const unseen = (await this.host.signedIn(id, signal)) === true;
        return this.say(job, id, "needs_sign_in", check.detail, unseen
          ? `You are signed in, but Faraday runs ${name} shut in and it cannot see that sign-in there.`
          : check.detail === "" ? undefined : `Sign-in was not finished. Press the button to try again.`);
      }
      return this.say(job, id, check.problem === "timed_out" ? "timed_out" : "failed", check.detail);
    }
  }

  private check(id: LinkId, job: Job): Promise<LinkCheck> {
    return this.host.check(id, job.abort.signal);
  }

  /** Opens the window and waits. Returns the check that ended the wait, or a sign-in problem. Nothing here runs a
   *  check just because time passed: a check can use a little of the owner's plan. */
  private async signIn(id: LinkId, job: Job): Promise<LinkCheck> {
    const signal = job.abort.signal;
    const { name, signIn } = LINKABLE[id];
    job.windowOpened = await this.host.openSignIn(id);
    // Already "signed in" by the quick answer, yet the check asked: that answer cannot tell us when the new one is done.
    const trusted = (await this.host.signedIn(id, signal)) !== true;
    const where = job.windowOpened ? "the window that opened" : "that terminal";
    const open = job.windowOpened
      ? `A window opened. Sign in to ${name}${trusted ? "" : " again"} there.`
      : `Faraday could not open a window. Open a terminal, run  ${signIn}  and sign in${trusted ? "" : " again"}.`;
    const waiting = `${open} If the browser shows a code, paste it into ${where} and press Enter. Faraday goes on when you are done; if it does not, press Check now.`;
    this.enter(job, "signing_in", waiting);
    const end = this.host.now() + SIGN_IN_LIMIT_MS;
    let checked = 0;
    while (!signal.aborted && this.host.now() < end) {
      let pressed = false;
      const nudged = new Promise<void>((resolve) => (job.nudge = () => ((pressed = true), resolve())));
      await Promise.race([this.host.pause(3_000, signal), nudged]);
      if (signal.aborted) break;
      const window = job.windowOpened ? this.host.signInWindow(id) : "open";
      const over = window === "closed" ? "closed" : window === "finished" ? "ended" : undefined;
      const quick = trusted ? await this.host.signedIn(id, signal) : null;
      if (!pressed && !over && quick !== true && this.host.signInSaved(id) <= checked) continue;
      // The vendor says there is no sign-in, so a check could only say the same.
      if (quick === false) {
        if (over) return { ok: false, problem: "needs_sign_in", detail: "", end: over };
        if (pressed) job.message = `Not signed in yet. ${waiting}`;
        continue;
      }
      this.enter(job, "checking", "Checking…");
      const check = await this.check(id, job);
      if (check.problem !== "needs_sign_in" || quick === true) return check;
      if (over) return { ...check, end: over };
      // Read after the check, which may itself have rewritten the file.
      checked = this.host.signInSaved(id);
      this.enter(job, "signing_in", `Not signed in yet. ${waiting}`);
    }
    return { ok: false, problem: "needs_sign_in", detail: "" };
  }
}
