import test from "node:test";
import assert from "node:assert/strict";
import { validatePlan } from "../packages/kernel/src/planner/validatePlan.ts";

const research = (id: string, dependsOn: string[] = []) => ({
  id,
  title: `Research ${id}`,
  kind: "research",
  dependsOn,
});

const guiStep = (id: string, hostnames: string[], dependsOn: string[] = []) => ({
  id,
  title: `Check the page ${id}`,
  kind: "gui",
  dependsOn,
  gui: { apps: ["browser"], hostnames, actions: ["read", "navigate"] },
});

function expectError(raw: unknown, pattern: RegExp): void {
  const result = validatePlan(raw);
  if (result.ok) throw new Error("expected a validation error");
  assert.match(result.error, pattern);
}

test("accepts a three-step plan with a gui step scoped to example.com", () => {
  const result = validatePlan({
    steps: [research("a"), guiStep("b", ["example.com"], ["a"]), research("c", ["b"])],
  });
  if (!result.ok) assert.fail(result.error);
  assert.equal(result.steps.length, 3);
  assert.deepEqual(result.steps[1].gui?.hostnames, ["example.com"]);
});

test("rejects an extra key on a step", () => {
  expectError({ steps: [{ ...research("a"), units: { requests: 9 } }] }, /extra key: units/);
});

test("rejects an unknown kind", () => {
  expectError({ steps: [{ ...research("a"), kind: "shopping" }] }, /unknown kind/);
});

test("rejects duplicate step ids", () => {
  expectError({ steps: [research("a"), research("a")] }, /duplicate step id: a/);
});

test("rejects a dependsOn that names a missing step", () => {
  expectError({ steps: [research("a", ["ghost"])] }, /depends on missing step ghost/);
});

test("rejects a dependency loop", () => {
  expectError({ steps: [research("a", ["b"]), research("b", ["a"])] }, /loop/);
});

test("rejects a step that depends on itself", () => {
  expectError({ steps: [research("a", ["a"])] }, /loop/);
});

test("rejects a plan with 13 steps", () => {
  const steps = Array.from({ length: 13 }, (_, i) => research(`s${i}`));
  expectError({ steps }, /more than 12 steps/);
});

test("rejects a title over 120 characters", () => {
  expectError({ steps: [{ ...research("a"), title: "x".repeat(121) }] }, /longer than 120/);
});

test("rejects a gui step with no gui scope", () => {
  const step = { id: "a", title: "Open site", kind: "gui", dependsOn: [] };
  expectError({ steps: [step] }, /gui step with no gui scope/);
});

test("rejects a hostname containing a wildcard", () => {
  expectError({ steps: [guiStep("a", ["*.evil.com"])] }, /not an exact hostname/);
});

test("rejects a hostname with a scheme", () => {
  expectError({ steps: [guiStep("a", ["https://example.com"])] }, /not an exact hostname/);
});

test("rejects a hostname with a path", () => {
  expectError({ steps: [guiStep("a", ["example.com/login"])] }, /not an exact hostname/);
});

test("rejects an empty actions list", () => {
  const step = guiStep("a", ["example.com"]);
  expectError({ steps: [{ ...step, gui: { ...step.gui, actions: [] } }] }, /needs actions/);
});

test("rejects a plan with no steps and a non-object plan", () => {
  expectError({ steps: [] }, /no steps/);
  expectError("not a plan", /must be an object/);
});
