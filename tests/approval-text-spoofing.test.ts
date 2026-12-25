// The approval card shows action.summary and action.preview.body straight to the owner as the reason to say yes.
// A command (from the model, which can be steered by injected text in a file or a web page) can carry Unicode
// bidi-override characters that make the rendered text read differently from the bytes that actually run.
// Faraday already strips exactly these characters from text taken off a web page before showing it
// (packages/kernel/src/webBrowser/pageScript.ts, `plain`), but not from the text it shows for a tool call,
// which is the more consequential surface: this is what is approved.
import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { createGuard } from "../packages/kernel/src/loopGuard.ts";
import type { Action, ApprovalDecision, PolicyVerdict } from "@faraday/protocol";
import { copyFixture, tempDir } from "./helpers.ts";

// The same characters packages/kernel/src/webBrowser/pageScript.ts strips, because they can reorder or hide text.
const BIDI_OVERRIDE = /[\u200e\u200f\u202a-\u202e\u2066-\u2069]/;

async function setup(t: { after(fn: () => void): void }) {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const service = new FaradayService({ dataDir: join(tmp.dir, "data"), seedSample: false, startScheduler: false });
  t.after(() => service.close());
  const workspace = service.sessions.addWorkspace({ path: fixture.dir });
  const session = service.sessions.createSession(workspace.id);
  return { service, workspace, session };
}

test("a bidi-override character in a model-chosen command does not reach the approval card unneutralized", async (t) => {
  const env = await setup(t);
  const runId = "run_spoof_test";
  const policyArgs = {
    workspace: env.workspace,
    sessionId: env.session.id,
    runId,
    mode: "build" as const,
    access: "ask" as const,
    privateMode: false,
    sandboxProven: true,
    autonomous: false,
  };
  const toolCtx = env.service.toolCalls.toolContext(env.workspace, env.session.id, runId, false, () => {
    throw new Error("no model in this test");
  });
  const asked: Array<{ action: Action; verdict: PolicyVerdict }> = [];
  const state = {
    sessionId: env.session.id,
    runId,
    autonomous: false,
    halted: false,
    guard: createGuard(),
    approvalHandler: async (action: Action, verdict: PolicyVerdict): Promise<ApprovalDecision> => {
      asked.push({ action, verdict });
      return "deny"; // the command must never actually run in this test
    },
  };
  // A bidi-override marker lets the on-screen order of the rest of the text differ from the byte order that is
  // actually sent to the shell. No destructive command is used here; the point is only that the marker survives
  // into the text the owner reads on the approval card unneutralized.
  const payload = `echo one \u202Eowt oge`;
  const run = () =>
    env.service.toolCalls.handleToolCall(
      { id: "call_1", name: "run_command", arguments: { command: payload } },
      { policyCtx: { ...policyArgs, grants: [] }, policyArgs },
      toolCtx,
      new Set(["run_command"]),
      state,
    );
  const message = await run();
  assert.equal(asked.length, 1, "exactly one approval request");
  assert.match(message.content ?? "", /^NOT APPROVED/);
  const { summary, preview } = asked[0].action;
  assert.ok(!BIDI_OVERRIDE.test(summary), `action.summary shown on the approval card must not carry a bidi-override character: ${JSON.stringify(summary)}`);
  assert.ok(!BIDI_OVERRIDE.test(preview.body), `action.preview.body shown on the approval card must not carry a bidi-override character: ${JSON.stringify(preview.body)}`);
});
