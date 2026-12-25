// Plan card view model: plain-word lines, gui scope, the untrusted banner, the dropped-verify note,
// buttons by plan state, last-run words and the "plans are off" note. Pure: no React, no fetch.
import test from "node:test";
import assert from "node:assert/strict";
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import {
  buttonsFor,
  droppedVerifyNote,
  lastRunText,
  plainEstimate,
  plansOffNote,
  planCardView,
  providerOptions,
  shouldPollPlan,
  stateLabel,
  stepLines,
  untrustedBanner,
} from "../apps/web/src/planCardModel.ts";

const UNIT = { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 };

function step(id: number, overrides: Partial<RoutedStep> = {}): RoutedStep {
  return {
    id: `s${id}`,
    title: `Step ${id} title`,
    kind: "research",
    dependsOn: [],
    provider: "openrouter",
    model: "qwen-small",
    reason: `Reason for step ${id}`,
    estimate: "1 requests, about 600s",
    reservedUnits: { ...UNIT },
    ...overrides,
  };
}

function plan(overrides: Partial<RoutedPlan> = {}, steps?: RoutedStep[]): RoutedPlan {
  return {
    id: "plan-1",
    task: "Five steps for a small job",
    private: false,
    origin: "owner",
    state: "proposed",
    steps: steps ?? [step(1), step(2), step(3), step(4), step(5)],
    ...overrides,
  };
}

test("every step line carries its title, provider and model, its reason and an estimate", () => {
  const lines = stepLines(plan());
  assert.equal(lines.length, 5);
  for (const [index, line] of lines.entries()) {
    assert.equal(line.number, index + 1);
    assert.equal(line.title, `Step ${index + 1} title`);
    assert.equal(line.providerModel, "openrouter, qwen-small");
    assert.equal(line.reason, `Reason for step ${index + 1}`);
    assert.equal(line.estimate, "1 request, about 10 minutes");
  }
});

test("a wildcard model displays as default model instead of raw *", () => {
  const lines = stepLines(plan({}, [step(1, { provider: "agy", model: "*" })]));
  assert.equal(lines[0].providerModel, "agy, default model");
  assert.ok(!lines[0].providerModel.includes("*"), "raw wildcard must not be shown");
});

test("the rendered text of a five-step plan contains each step's reason", () => {
  const text = planCardView(plan()).lines.map((line) => `${line.title} ${line.reason}`).join("\n");
  for (let index = 1; index <= 5; index += 1) {
    assert.ok(text.includes(`Reason for step ${index}`), `missing reason ${index}`);
  }
});

test("a gui step shows its allowed apps, exact hostnames and plain action words", () => {
  const gui = step(2, {
    kind: "gui",
    gui: { apps: ["browser"], hostnames: ["shop.example.com", "docs.example.org"], actions: ["read", "navigate", "type", "click"] },
  });
  const [, line] = stepLines(plan({}, [step(1), gui]));
  assert.ok(line.gui, "gui lines present");
  const text = line.gui!.join("\n");
  assert.ok(text.includes("browser"));
  assert.ok(text.includes("shop.example.com"));
  assert.ok(text.includes("docs.example.org"));
  assert.ok(text.includes("read"));
  assert.ok(text.includes("open pages"));
  assert.ok(text.includes("type text"));
  assert.ok(text.includes("click buttons"));
  assert.ok(!text.includes("navigate"), "action names are shown in plain words");
});

test("a step that is not gui has no gui details", () => {
  assert.equal(stepLines(plan()).every((line) => line.gui === null), true);
});

test("the untrusted banner appears only when the origin is untrusted", () => {
  const text = "This task came from outside text; check the allowed sites";
  assert.equal(untrustedBanner("untrusted"), text);
  assert.equal(untrustedBanner("owner"), null);
  assert.equal(planCardView(plan({ origin: "untrusted" })).banner, text);
  assert.equal(planCardView(plan({ origin: "owner" })).banner, null);
});

test("the dropped-verify note appears only when the plan records one", () => {
  const note = droppedVerifyNote(plan({ droppedVerify: "s2: no other provider above the fit floor could review it" }));
  assert.ok(note?.includes("no other provider above the fit floor"));
  assert.equal(droppedVerifyNote(plan()), null);
  assert.equal(planCardView(plan({ droppedVerify: "s3: no review" })).droppedVerify, "Not checked by a second model: s3: no review");
  assert.equal(planCardView(plan()).droppedVerify, null);
});

test("buttons: edit, remove and approve only while proposed; cancel stays available while approved or running", () => {
  assert.deepEqual(buttonsFor("proposed"), { edit: true, remove: true, approve: true, reject: true });
  for (const state of ["approved", "running"] as const) {
    assert.deepEqual(buttonsFor(state), { edit: false, remove: false, approve: false, reject: true }, state);
  }
  for (const state of ["rejected", "done", "failed"] as const) {
    assert.deepEqual(buttonsFor(state), { edit: false, remove: false, approve: false, reject: false }, state);
  }
});

test("shouldPollPlan is true only while approved or running", () => {
  assert.equal(shouldPollPlan("approved"), true);
  assert.equal(shouldPollPlan("running"), true);
  for (const state of ["proposed", "rejected", "done", "failed"] as const) {
    assert.equal(shouldPollPlan(state), false, state);
  }
});

test("planCardView passes through LocalOffer when present on lastRun", () => {
  const offer = {
    title: "openrouter is out of usage. Run locally?",
    body: "Usage resets in about 5 minutes. You can run it on this computer instead, wait, or cancel.",
    actions: ["Run locally", "Wait", "Cancel"],
  };
  assert.deepEqual(planCardView(plan(), { status: "stopped", reason: "limit hit", offer }).offer, offer);
  assert.equal(planCardView(plan(), { status: "ran" }).offer, null);
  assert.equal(planCardView(plan()).offer, null);
});

test("state words are plain", () => {
  assert.equal(stateLabel("proposed"), "Waiting for your approval");
  assert.equal(stateLabel("approved"), "Approved, starting");
  assert.equal(stateLabel("running"), "Running");
  assert.equal(stateLabel("done"), "Done");
  assert.equal(stateLabel("failed"), "Failed");
  assert.equal(stateLabel("rejected"), "Cancelled");
});

test("the last run is said in plain words", () => {
  assert.equal(lastRunText(undefined), null);
  assert.equal(lastRunText({ status: "ran" }), "All steps ran.");
  assert.equal(lastRunText({ status: "needs-reapproval", reason: "a provider is now used up" }), "Needs your approval again: a provider is now used up");
  assert.equal(lastRunText({ status: "stopped", reason: "the run broke: timeout" }), "Stopped: the run broke: timeout");
});

test("the plans-off answer gives a plain note and nothing else", () => {
  assert.equal(plansOffNote("plans are off"), "Plans are turned off");
  assert.equal(plansOffNote("no plan plan-1"), null);
  assert.equal(plansOffNote("a task is required"), null);
});

test("the estimate is plain words, and a text it cannot read is not shown raw", () => {
  assert.equal(plainEstimate("1 requests, about 600s"), "1 request, about 10 minutes");
  assert.equal(plainEstimate("3 requests, about 45s"), "3 requests, about 45 seconds");
  assert.equal(plainEstimate("garbage"), "time not known");
});

test("a five-step card reads without jargon words", () => {
  const view = planCardView(plan({ origin: "untrusted", droppedVerify: "s1: no review" }), { status: "ran" });
  const everything = [view.stateLabel, view.banner, view.droppedVerify, view.lastRun, ...view.lines.map((l) => `${l.title} ${l.providerModel} ${l.reason} ${l.estimate}`)].join("\n");
  for (const word of ["proposed", "reservedUnits", "dispatch", "usd", "tokensIn", "gui"]) {
    assert.ok(!everything.includes(word), `jargon word ${word}`);
  }
});

test("providerOptions includes local as This computer (local) and preserves unknown current values", () => {
  const known = providerOptions("openrouter");
  assert.deepEqual(known[0], { value: "local", label: "This computer (local)" });
  assert.ok(known.some((option) => option.value === "gemini" && option.label === "Gemini CLI"));
  assert.ok(known.some((option) => option.value === "agy" && option.label === "Antigravity (agy)"));
  for (const id of ["claude", "codex", "groq", "cohere", "cloudflare"]) {
    assert.ok(known.some((option) => option.value === id), `missing provider ${id}`);
  }
  assert.equal(known.filter((option) => option.value === "openrouter").length, 1);

  const custom = providerOptions("custom-provider");
  assert.deepEqual(custom[0], { value: "custom-provider", label: "custom-provider" });
  assert.equal(custom.length, known.length + 1);
  assert.ok(custom.some((option) => option.value === "local" && option.label === "This computer (local)"));
});
