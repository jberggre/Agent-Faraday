import test from "node:test";
import assert from "node:assert/strict";
import type { ModelBenchRecord, SetupState } from "../packages/protocol/src/index.ts";
import { scoreSetup } from "../packages/kernel/src/setup/score.ts";

test("results carry why each scored task failed, under the task's title", () => {
  const row = (taskId: string, passed: boolean, detail: string, status: "ok" | "error" = "ok"): ModelBenchRecord => ({
    digest: "d1", model: "alpha", mode: "quick", taskId, category: "bugs", run: 1, passed, seconds: 1, detail, at: 1, status,
  });
  const scored = scoreSetup({ installed: [{ name: "alpha", digest: "d1" }], results: [row("offbyone", false, "Stopped after 5 identical calls."), row("intervals", true, "Check passed."), row("x", false, "not scored", "error")] });
  assert.deepEqual(scored.models[0]!.failures, [{ title: "Off-by-one in a sum", category: "bugs", run: 1, detail: "Stopped after 5 identical calls." }]);
});

test("a model that cannot use tools is not ticked for a test unless nothing else is installed", async () => {
  // The web module reads window when it loads.
  Object.assign(globalThis, { window: { location: { search: "" } } });
  const { benchedByDefault } = await import("../apps/web/src/setup/useSetup.ts");
  const model = (name: string, extra: object = {}) => ({ name, fit: "should_run", capabilities: ["completion", "tools"], ...extra });
  const state = (...models: object[]) => ({ models }) as unknown as SetupState;
  const noCapability = model("deepseek-r1", { capabilities: ["completion", "thinking"] });
  assert.deepEqual(benchedByDefault(state(model("gemma"), noCapability, model("probed", { fit: "no_tools" }), model("old", { capabilities: [] }))), ["gemma", "old"]);
  assert.deepEqual(benchedByDefault(state(noCapability)), ["deepseek-r1"]);
});
