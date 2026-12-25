// Strict validation of a model-proposed plan. Pure: no I/O, no model calls.
// Anything unexpected is refused, never repaired. The caller decides on retry.
import { STEP_KINDS } from "@faraday/protocol";
import type { GuiScope, PlanStep, StepKind } from "@faraday/protocol";

export const MAX_PLAN_STEPS = 12;
export const MAX_TITLE_LENGTH = 120;

const PLAN_KEYS = ["steps", "private"];
const STEP_KEYS = ["id", "title", "kind", "dependsOn", "gui"];
const GUI_KEYS = ["apps", "hostnames", "actions"];
const GUI_ACTIONS: readonly string[] = ["read", "navigate", "type", "click"];
// Exact hostname only: lowercase labels separated by dots, at least one dot. No wildcard, scheme, port or path.
const HOSTNAME = /^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/;

export type ValidatePlanResult = { ok: true; steps: PlanStep[] } | { ok: false; error: string };

type Check<T> = { ok: true; value: T } | { ok: false; error: string };

function bad<T>(error: string): Check<T> {
  return { ok: false, error };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

function isStringList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(isNonEmptyString);
}

function extraKey(obj: Record<string, unknown>, allowed: string[]): string | undefined {
  return Object.keys(obj).find((key) => !allowed.includes(key));
}

function checkGui(raw: unknown, where: string): Check<GuiScope> {
  if (!isRecord(raw)) return bad(`${where} gui scope must be an object`);
  const extra = extraKey(raw, GUI_KEYS);
  if (extra) return bad(`${where} gui scope has extra key: ${extra}`);
  const { apps, hostnames, actions } = raw;
  if (!isStringList(apps) || apps.length === 0) return bad(`${where} gui scope needs apps`);
  if (!isStringList(hostnames) || hostnames.length === 0) return bad(`${where} gui scope needs hostnames`);
  for (const host of hostnames) {
    if (!HOSTNAME.test(host)) return bad(`${where} hostname "${host}" is not an exact hostname`);
  }
  if (!Array.isArray(actions) || actions.length === 0) return bad(`${where} gui scope needs actions`);
  for (const action of actions) {
    if (!GUI_ACTIONS.includes(action as string)) return bad(`${where} has unknown gui action "${String(action)}"`);
  }
  return { ok: true, value: { apps, hostnames, actions: actions as GuiScope["actions"] } };
}

function checkStep(raw: unknown, index: number): Check<PlanStep> {
  const where = `step ${index + 1}`;
  if (!isRecord(raw)) return bad(`${where} must be an object`);
  const extra = extraKey(raw, STEP_KEYS);
  if (extra) return bad(`${where} has extra key: ${extra}`);
  const { id, title, kind, dependsOn, gui } = raw;
  if (!isNonEmptyString(id)) return bad(`${where} needs a non-empty id`);
  if (!isNonEmptyString(title)) return bad(`${where} needs a title`);
  if (title.length > MAX_TITLE_LENGTH) return bad(`${where} title is longer than ${MAX_TITLE_LENGTH} characters`);
  if (typeof kind !== "string" || !(STEP_KINDS as readonly string[]).includes(kind)) {
    return bad(`${where} has unknown kind`);
  }
  if (!Array.isArray(dependsOn) || !dependsOn.every((dep) => typeof dep === "string")) {
    return bad(`${where} dependsOn must be a list of step ids`);
  }
  const stepKind = kind as StepKind;
  if (gui === undefined) {
    if (stepKind === "gui") return bad(`${where} is a gui step with no gui scope`);
    return { ok: true, value: { id, title, kind: stepKind, dependsOn: [...dependsOn] } };
  }
  if (stepKind !== "gui") return bad(`${where} has a gui scope but is not a gui step`);
  const scope = checkGui(gui, where);
  if (!scope.ok) return scope;
  return { ok: true, value: { id, title, kind: stepKind, dependsOn: [...dependsOn], gui: scope.value } };
}

// Kahn's algorithm: if some steps can never be ordered, they form a loop (or depend on one).
function hasLoop(steps: PlanStep[]): boolean {
  const pending = new Map(steps.map((step) => [step.id, step.dependsOn.length]));
  const dependents = new Map<string, string[]>();
  for (const step of steps) {
    for (const dep of step.dependsOn) {
      dependents.set(dep, [...(dependents.get(dep) ?? []), step.id]);
    }
  }
  const ready = steps.filter((step) => step.dependsOn.length === 0).map((step) => step.id);
  let ordered = 0;
  while (ready.length > 0) {
    const id = ready.pop() as string;
    ordered += 1;
    for (const next of dependents.get(id) ?? []) {
      const left = (pending.get(next) ?? 0) - 1;
      pending.set(next, left);
      if (left === 0) ready.push(next);
    }
  }
  return ordered !== steps.length;
}

export function validatePlan(raw: unknown): ValidatePlanResult {
  if (!isRecord(raw)) return { ok: false, error: "plan must be an object" };
  const extra = extraKey(raw, PLAN_KEYS);
  if (extra) return { ok: false, error: `plan has extra key: ${extra}` };
  if (raw.private !== undefined && typeof raw.private !== "boolean") {
    return { ok: false, error: "private must be true or false" };
  }
  const list = raw.steps;
  if (!Array.isArray(list)) return { ok: false, error: "steps must be a list" };
  if (list.length === 0) return { ok: false, error: "plan has no steps" };
  if (list.length > MAX_PLAN_STEPS) return { ok: false, error: `plan has more than ${MAX_PLAN_STEPS} steps` };

  const steps: PlanStep[] = [];
  for (const [index, item] of list.entries()) {
    const checked = checkStep(item, index);
    if (!checked.ok) return { ok: false, error: checked.error };
    steps.push(checked.value);
  }

  const ids = new Set<string>();
  for (const step of steps) {
    if (ids.has(step.id)) return { ok: false, error: `duplicate step id: ${step.id}` };
    ids.add(step.id);
  }
  for (const step of steps) {
    for (const dep of step.dependsOn) {
      if (!ids.has(dep)) return { ok: false, error: `step ${step.id} depends on missing step ${dep}` };
    }
  }
  if (hasLoop(steps)) return { ok: false, error: "steps depend on each other in a loop" };
  return { ok: true, steps };
}
