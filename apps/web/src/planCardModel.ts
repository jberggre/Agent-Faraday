// View model for the plan card. Pure: no React, no fetch. Every line the card shows is built here, so the
// tests read the same words the owner reads. Types come from the protocol; the last run is described by shape only.
import type { GuiScope, RoutedPlan, RoutedStep, StepKind } from "@faraday/protocol";

export type PlanState = RoutedPlan["state"];

/** Matches LocalOffer in packages/kernel/src/localOffer.ts. */
export interface LocalOfferShape {
  title: string;
  body: string;
  actions: string[];
}

/** The shape of the daemon's last run record. */
export interface LastRunShape {
  status: string;
  reason?: string;
  offer?: LocalOfferShape;
}

export interface PlanStepLine {
  number: number;
  id: string;
  title: string;
  kindLabel: string;
  providerModel: string;
  reason: string;
  estimate: string;
  /** Plain lines for a gui step (apps, hostnames, actions); null for any other step. */
  gui: string[] | null;
}

export interface PlanButtons {
  edit: boolean;
  remove: boolean;
  approve: boolean;
  reject: boolean;
}

export interface PlanCardView {
  task: string;
  stateLabel: string;
  banner: string | null;
  droppedVerify: string | null;
  lines: PlanStepLine[];
  buttons: PlanButtons;
  lastRun: string | null;
  offer: LocalOfferShape | null;
}

export const UNTRUSTED_BANNER = "This task came from outside text; check the allowed sites";

const KIND_LABELS: Record<StepKind, string> = {
  research: "Research",
  plan: "Planning",
  build: "Building",
  review: "Review",
  vision: "Looking at images",
  art: "Design",
  web: "Web lookup",
  email: "Email",
  gui: "Using apps",
  chat: "Chat",
};

const ACTION_LABELS: Record<GuiScope["actions"][number], string> = {
  read: "read pages",
  navigate: "open pages",
  type: "type text",
  click: "click buttons",
};

const STATE_LABELS: Record<PlanState, string> = {
  proposed: "Waiting for your approval",
  approved: "Approved, starting",
  rejected: "Cancelled",
  running: "Running",
  done: "Done",
  failed: "Failed",
};

/** The plan's state in plain words. */
export function stateLabel(state: PlanState): string {
  return STATE_LABELS[state];
}

/** The kind of a step in plain words. */
export function kindLabel(kind: StepKind): string {
  return KIND_LABELS[kind];
}

/** Turns the route's estimate ("N requests, about Ns") into plain words. Text it cannot read is not shown raw. */
export function plainEstimate(raw: string): string {
  const match = /^(\d+) requests?, about (\d+)s$/.exec(raw.trim());
  if (!match) return "time not known";
  const requests = Number(match[1]);
  const seconds = Number(match[2]);
  const count = `${requests} ${requests === 1 ? "request" : "requests"}`;
  if (seconds >= 60) {
    const minutes = Math.round(seconds / 60);
    return `${count}, about ${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  }
  return `${count}, about ${seconds} ${seconds === 1 ? "second" : "seconds"}`;
}

/** Plain lines for a gui step: the apps, the exact hostnames and what the step may do. Null when not a gui step. */
export function guiDetails(step: RoutedStep): string[] | null {
  if (!step.gui) return null;
  const apps = step.gui.apps.length > 0 ? step.gui.apps.join(", ") : "no app named";
  const hosts = step.gui.hostnames.length > 0 ? step.gui.hostnames.join(", ") : "no site named";
  const actions = step.gui.actions.length > 0 ? step.gui.actions.map((a) => ACTION_LABELS[a]).join(", ") : "nothing allowed";
  return [`Apps: ${apps}`, `Sites: ${hosts}`, `Allowed: ${actions}`];
}

/** One line per step, in plan order. */
export function stepLines(plan: RoutedPlan): PlanStepLine[] {
  return plan.steps.map((step, index) => ({
    number: index + 1,
    id: step.id,
    title: step.title,
    kindLabel: kindLabel(step.kind),
    providerModel: `${step.provider}, ${step.model === "*" ? "default model" : step.model}`,
    reason: step.reason,
    estimate: plainEstimate(step.estimate),
    gui: guiDetails(step),
  }));
}

/** The banner for a plan whose task came from outside text. Null for the owner's own task. */
export function untrustedBanner(origin: RoutedPlan["origin"]): string | null {
  return origin === "untrusted" ? UNTRUSTED_BANNER : null;
}

/** The note for a verify step that could not be run by a second model. Null when the plan dropped none. */
export function droppedVerifyNote(plan: RoutedPlan): string | null {
  return plan.droppedVerify ? `Not checked by a second model: ${plan.droppedVerify}` : null;
}

/** Whether the UI should keep polling the daemon for this plan state. */
export function shouldPollPlan(state: PlanState): boolean {
  return state === "approved" || state === "running";
}

/** Edit, remove and approve are offered only while proposed; Cancel plan stays available while approved or running. */
export function buttonsFor(state: PlanState): PlanButtons {
  const proposed = state === "proposed";
  const cancellable = proposed || state === "approved" || state === "running";
  return { edit: proposed, remove: proposed, approve: proposed, reject: cancellable };
}

/** What the last run did, in plain words. Null when no run has happened. */
export function lastRunText(lastRun: LastRunShape | undefined): string | null {
  if (!lastRun) return null;
  if (lastRun.status === "ran") return "All steps ran.";
  if (lastRun.status === "needs-reapproval") {
    return `Needs your approval again${lastRun.reason ? `: ${lastRun.reason}` : "."}`;
  }
  if (lastRun.status === "stopped") return `Stopped${lastRun.reason ? `: ${lastRun.reason}` : "."}`;
  return "The last run ended without a clear result.";
}

/** The plain note shown when the daemon answers that plans are off. Null for any other error. */
export function plansOffNote(error: string): string | null {
  return error === "plans are off" ? "Plans are turned off" : null;
}

export interface ProviderOption {
  value: string;
  label: string;
}

const KNOWN_PROVIDERS: readonly ProviderOption[] = [
  { value: "local", label: "This computer (local)" },
  { value: "gemini", label: "Gemini CLI" },
  { value: "claude", label: "Claude" },
  { value: "codex", label: "Codex" },
  { value: "opencode", label: "OpenCode" },
  { value: "qwen", label: "Qwen" },
  { value: "copilot", label: "Copilot" },
  { value: "hermes", label: "Hermes" },
  { value: "agy", label: "Antigravity (agy)" },
  { value: "openrouter", label: "OpenRouter" },
  { value: "sambanova", label: "SambaNova" },
  { value: "groq", label: "Groq" },
  { value: "cohere", label: "Cohere" },
  { value: "cloudflare", label: "Cloudflare" },
];

/** Known provider choices for the step editor dropdown, preserving an unknown current value. */
export function providerOptions(current: string): ProviderOption[] {
  const trimmed = current.trim();
  if (!trimmed || KNOWN_PROVIDERS.some((option) => option.value === trimmed)) {
    return [...KNOWN_PROVIDERS];
  }
  return [{ value: trimmed, label: trimmed }, ...KNOWN_PROVIDERS];
}

/** Everything the card shows for one plan. */
export function planCardView(plan: RoutedPlan, lastRun?: LastRunShape): PlanCardView {
  return {
    task: plan.task,
    stateLabel: stateLabel(plan.state),
    banner: untrustedBanner(plan.origin),
    droppedVerify: droppedVerifyNote(plan),
    lines: stepLines(plan),
    buttons: buttonsFor(plan.state),
    lastRun: lastRunText(lastRun),
    offer: lastRun?.offer ?? null,
  };
}
