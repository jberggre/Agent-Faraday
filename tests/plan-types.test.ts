import test from "node:test";
import assert from "node:assert/strict";
import { STEP_KINDS } from "../packages/protocol/src/plan.ts";
import type { RoutedPlan, Units } from "../packages/protocol/src/plan.ts";

const units: Units = { requests: 1, tokensIn: 1200, tokensOut: 300, usd: 0 };

const plan: RoutedPlan = {
  id: "plan_1",
  task: "Summarise the release notes",
  private: false,
  origin: "owner",
  state: "proposed",
  steps: [
    {
      id: "s1",
      title: "Read the release notes",
      kind: "research",
      dependsOn: [],
      provider: "local",
      model: "qwen",
      reason: "best fit for research",
      estimate: "small",
      reservedUnits: units,
    },
    {
      id: "s2",
      title: "Open the changelog page",
      kind: "gui",
      dependsOn: ["s1"],
      gui: { apps: ["browser"], hostnames: ["example.com"], actions: ["read", "navigate"] },
      provider: "local",
      model: "qwen",
      reason: "private task stays local",
      estimate: "small",
      reservedUnits: units,
    },
  ],
};

test("STEP_KINDS lists the ten step kinds", () => {
  assert.equal(STEP_KINDS.length, 10);
  assert.ok(STEP_KINDS.includes("gui"));
  assert.ok(STEP_KINDS.includes("chat"));
});

test("a routed plan literal carries steps, scope and reserved units", () => {
  assert.equal(plan.steps.length, 2);
  assert.equal(plan.steps[1].gui?.hostnames[0], "example.com");
  assert.equal(plan.steps[0].reservedUnits.tokensIn, 1200);
  assert.equal(plan.state, "proposed");
});
