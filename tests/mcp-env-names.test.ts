// MCP env names that could change how a program runs are refused, so no owner setting can smuggle them in.
import test from "node:test";
import assert from "node:assert/strict";
import { checkSpec } from "../packages/kernel/src/mcpPolicy.ts";

function spec(command: string, args: string[] = [], envNames: string[] = []) {
  return { command, args, envNames };
}

function refused(verdict: ReturnType<typeof checkSpec>): string {
  assert.equal(verdict.ok, false, "the spec should be refused");
  return verdict.ok ? "" : verdict.reason;
}

test("env names that change how a process runs are refused", () => {
  for (const name of ["PATH", "HOME", "NODE_OPTIONS", "BASH_ENV", "ENV", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONSTARTUP", "RUBYOPT", "PERL5OPT"]) {
    refused(checkSpec(spec("fake-mcp-server", [], [name]), 0));
  }
  assert.equal(checkSpec(spec("fake-mcp-server", [], ["MY_API_REGION"]), 0).ok, true);
});

