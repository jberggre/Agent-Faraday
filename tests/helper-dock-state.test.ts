import test from "node:test";
import assert from "node:assert/strict";
import type { HelperInfo } from "@faraday/protocol";
import { helperDisplayState, isConnectedHelper } from "../apps/web/src/helperState.ts";

function helper(patch: Partial<HelperInfo>): HelperInfo {
  return {
    id: "h",
    name: "Helper",
    command: "h",
    installed: true,
    jobFit: [],
    canDelegate: true,
    reviewProof: { status: "proven" } as HelperInfo["reviewProof"],
    status: "available",
    note: "",
    ...patch,
  } as HelperInfo;
}

test("a proven, installed, unblocked helper is connected", () => {
  assert.equal(helperDisplayState(helper({})), "connected");
  assert.equal(isConnectedHelper(helper({})), true);
});

test("an installed helper that is blocked stays visible as Needs check", () => {
  assert.equal(helperDisplayState(helper({ canDelegate: false, blockedReason: "Sandbox refused" })), "needs-check");
});

test("an installed helper whose proof lapsed stays visible as Needs check", () => {
  assert.equal(helperDisplayState(helper({ canDelegate: false })), "needs-check");
});

test("only a helper that was never detected is hidden", () => {
  assert.equal(helperDisplayState(helper({ installed: false, canDelegate: false })), "hidden");
});
