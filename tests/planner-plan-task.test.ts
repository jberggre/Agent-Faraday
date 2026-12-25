import test from "node:test";
import assert from "node:assert/strict";
import { planTask } from "../packages/kernel/src/planner/planTask.ts";
import type { PlannerModel } from "../packages/kernel/src/planner/planTask.ts";

const input = { task: "Find the release notes and summarise them", chatPrivate: false, origin: "owner" as const };

const goodReply = JSON.stringify({
  steps: [
    { id: "s1", title: "Find the notes", kind: "research", dependsOn: [] },
    { id: "s2", title: "Summarise them", kind: "plan", dependsOn: ["s1"] },
  ],
});

// A fake model that returns the given replies in order and records every prompt it was sent.
function fakeModel(replies: Array<string | Error>): { model: PlannerModel; prompts: string[] } {
  const prompts: string[] = [];
  const model: PlannerModel = async (prompt: string) => {
    prompts.push(prompt);
    const next = replies[prompts.length - 1];
    if (next === undefined) throw new Error("no reply left");
    if (next instanceof Error) throw next;
    return next;
  };
  return { model, prompts };
}

test("valid JSON from the model gives that plan", async () => {
  const { model, prompts } = fakeModel([goodReply]);
  const plan = await planTask(input, model);
  assert.equal(prompts.length, 1);
  assert.equal(plan.task, input.task);
  assert.equal(plan.origin, "owner");
  assert.equal(plan.private, false);
  assert.deepEqual(
    plan.steps.map((s) => [s.id, s.kind, s.dependsOn]),
    [
      ["s1", "research", []],
      ["s2", "plan", ["s1"]],
    ],
  );
});

test("the prompt lists the allowed kinds and wraps the task as data", async () => {
  const { model, prompts } = fakeModel([goodReply]);
  await planTask(input, model);
  assert.match(prompts[0], /gui/);
  assert.match(prompts[0], /<task_data>\nFind the release notes and summarise them\n<\/task_data>/);
});

test("a malformed first reply is retried once and the second reply is used", async () => {
  const { model, prompts } = fakeModel(["here is my plan: not json", goodReply]);
  const plan = await planTask(input, model);
  assert.equal(prompts.length, 2);
  assert.equal(plan.steps.length, 2);
  assert.equal(plan.steps[0].kind, "research");
});

test("two bad replies give a single chat step carrying the original task", async () => {
  const { model, prompts } = fakeModel(["{", JSON.stringify({ steps: [{ id: "a", kind: "shopping" }] })]);
  const plan = await planTask(input, model);
  assert.equal(prompts.length, 2);
  assert.equal(plan.steps.length, 1);
  assert.equal(plan.steps[0].kind, "chat");
  assert.equal(plan.steps[0].title, input.task);
  assert.deepEqual(plan.steps[0].dependsOn, []);
  assert.equal(plan.task, input.task);
  assert.equal(plan.private, false);
});

test("a private chat stays private when the model claims false", async () => {
  const { model } = fakeModel([JSON.stringify({ private: false, steps: JSON.parse(goodReply).steps })]);
  const plan = await planTask({ ...input, chatPrivate: true }, model);
  assert.equal(plan.private, true);
  assert.equal(plan.steps.length, 2);
});

test("a model that throws falls back to a single chat step inheriting privacy", async () => {
  const { model, prompts } = fakeModel([new Error("ollama down"), new Error("ollama down")]);
  const plan = await planTask({ ...input, chatPrivate: true }, model);
  assert.equal(prompts.length, 2);
  assert.equal(plan.steps.length, 1);
  assert.equal(plan.steps[0].kind, "chat");
  assert.equal(plan.task, input.task);
  assert.equal(plan.private, true);
});

test("the origin passes through to the plan", async () => {
  const { model } = fakeModel([goodReply]);
  const plan = await planTask({ ...input, origin: "untrusted" }, model);
  assert.equal(plan.origin, "untrusted");
});

test("markdown fenced JSON from the model is stripped and parsed", async () => {
  const fenced = "```json\n" + goodReply + "\n```";
  const { model, prompts } = fakeModel([fenced]);
  const plan = await planTask(input, model);
  assert.equal(prompts.length, 1);
  assert.equal(plan.steps.length, 2);
  assert.equal(plan.steps[0].kind, "research");
  assert.equal(plan.steps[1].kind, "plan");
});

test("prose-wrapped JSON from the model is stripped and parsed", async () => {
  const wrapped = `Sure! Here is your plan:\n${goodReply}\nHope that helps.`;
  const { model, prompts } = fakeModel([wrapped]);
  const plan = await planTask(input, model);
  assert.equal(prompts.length, 1);
  assert.equal(plan.steps.length, 2);
  assert.equal(plan.steps[0].kind, "research");
  assert.equal(plan.steps[1].kind, "plan");
});
