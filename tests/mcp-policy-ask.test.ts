// MCP tool calls ask the owner in every access mode except full access, and read-only modes deny them.
// run_command keeps its auto-mode behaviour: a proven sandbox runs it without asking.
import test from "node:test";
import assert from "node:assert/strict";
import { evaluateAction, type PolicyContext } from "../packages/kernel/src/policy.ts";
import type { Action, AccessMode, RunMode } from "@faraday/protocol";

const MCP_TOOL = "mcp__abc123def456__echo";

function ctx(access: AccessMode, sandboxProven: boolean, mode: RunMode = "build"): PolicyContext {
  return {
    workspace: { id: "w1", path: "/tmp/faraday-policy-test" } as PolicyContext["workspace"],
    sessionId: "s1",
    runId: "r1",
    mode,
    access,
    privateMode: false,
    sandboxProven,
    autonomous: false,
    grants: [],
  };
}

function action(tool: string): Action {
  return {
    kind: "execute",
    tool,
    summary: tool,
    preview: { kind: "none", body: "" },
    effects: {},
    dataClasses: [],
    reversible: false,
    risk: "medium",
    ownerAct: false,
  };
}

test("an MCP tool asks the owner in auto access, even with a proven sandbox", () => {
  const verdict = evaluateAction(action(MCP_TOOL), ctx("auto", true));
  assert.equal(verdict.verdict, "ask");
  assert.equal(verdict.code, "approval_required");
});

test("an MCP tool asks in ask access and in auto access without a proven sandbox", () => {
  assert.equal(evaluateAction(action(MCP_TOOL), ctx("ask", true)).verdict, "ask");
  assert.equal(evaluateAction(action(MCP_TOOL), ctx("auto", false)).verdict, "ask");
});

test("an MCP tool runs unasked only in full access", () => {
  const verdict = evaluateAction(action(MCP_TOOL), ctx("full", true));
  assert.equal(verdict.verdict, "allow");
  assert.equal(verdict.code, "full_access");
});

test("read-only modes deny an MCP tool", () => {
  const verdict = evaluateAction(action(MCP_TOOL), ctx("auto", true, "plan"));
  assert.equal(verdict.verdict, "deny");
  assert.equal(verdict.code, "read_only_mode");
});

test("run_command in auto access with a proven sandbox still runs without asking", () => {
  const verdict = evaluateAction(action("run_command"), ctx("auto", true));
  assert.equal(verdict.verdict, "allow");
  assert.equal(verdict.code, "auto_sandboxed_exec");
});
