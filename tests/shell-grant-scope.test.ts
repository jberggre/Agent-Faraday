// A shell command is free text, so a yes to one "for the project" must not cover commands in later chats.
import test from "node:test";
import assert from "node:assert/strict";
import { evaluateAction } from "../packages/kernel/src/policy.ts";
import type { PolicyContext } from "../packages/kernel/src/policy.ts";
import type { Action, Grant } from "@faraday/protocol";

const workspace = { id: "ws_test", name: "test", path: "/tmp/faraday-grant-test", isGit: false, private: false, createdAt: 1 };
const ctx = (grants: Grant[]): PolicyContext => ({
  workspace, sessionId: "ses_2", runId: "run_2", mode: "build", access: "ask",
  privateMode: false, sandboxProven: true, autonomous: false, grants,
});

for (const tool of ["run_command", "run_check", "run_background"]) {
  test(`${tool}: a project grant does not cover a new chat, a chat grant covers its own`, () => {
    const action = { tool, kind: "execute", summary: "x", effects: {}, risk: "medium", reversible: false, args: {}, preview: { kind: "command", body: "x" } } as unknown as Action;
    const project: Grant = { id: "g1", kind: "execute", tool, scope: "project", workspaceId: "ws_test", createdAt: 1 };
    const chat: Grant = { id: "g2", kind: "execute", tool, scope: "session", sessionId: "ses_2", createdAt: 1 };
    assert.notEqual(evaluateAction(action, ctx([project])).verdict, "allow");
    assert.equal(evaluateAction(action, ctx([chat])).verdict, "allow");
  });
}
