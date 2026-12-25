// End-to-end proof that a helper's non-zero exit output (stderr or stdout) reaches
// limit detection and produces a "Run locally?" offer, without leaking secrets, while
// normal non-limit errors stay plain errors with no offer.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { dispatchPlan } from "../packages/kernel/src/planner/dispatchPlan.ts";
import { makeRunStep } from "../packages/kernel/src/planner/planRunStep.ts";
import { PlanStore } from "../packages/kernel/src/planner/planStore.ts";
import { copyFixture, makeService, tempDir } from "./helpers.ts";

const NOW = "2026-12-20T12:00:00.000Z";

function installFakeHelper(binDir: string, name: string, script: string): void {
  mkdirSync(binDir, { recursive: true });
  const path = join(binDir, name);
  writeFileSync(path, script, "utf8");
  chmodSync(path, 0o755);
}

function withPath<T>(binDir: string, fn: () => Promise<T>): Promise<T> {
  const previous = process.env.PATH ?? "";
  process.env.PATH = `${binDir}:/usr/bin:/bin`;
  return fn().finally(() => {
    process.env.PATH = previous;
  });
}

function fakeClaudeScript(body: string): string {
  return `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
${body}
`;
}

function routedStep(kind: RoutedStep["kind"] = "review"): RoutedStep {
  return {
    id: "s1",
    title: "Run helper step",
    kind,
    dependsOn: [],
    provider: "claude",
    model: "*",
    reason: "r",
    estimate: "e",
    reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
  };
}

async function runThroughPlan(
  scriptBody: string,
  kind: RoutedStep["kind"] = "review",
) {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  try {
    installFakeHelper(join(tmp.dir, "bin"), "claude", fakeClaudeScript(scriptBody));
    return await withPath(join(tmp.dir, "bin"), async () => {
      const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
      const proof = await env.service.connections.proveHelperReview("claude");
      assert.equal(proof.ok, true, proof.message);
      const session = env.service.sessions.createSession(workspace.id);

      const step = routedStep(kind);
      const plan: RoutedPlan = {
        id: "p1",
        task: "Check the project",
        private: false,
        origin: "owner",
        steps: [step],
        state: "proposed",
      };
      const db = new DatabaseSync(":memory:");
      const store = new PlanStore(db);
      const ledger = new LedgerStore(db);
      store.save(plan);
      store.approve(plan.id, NOW);

      let helperError = "";
      const runStep = makeRunStep({
        plan,
        sessionId: session.id,
        runId: "run_1",
        ready: new Set(["claude"]),
        now: NOW,
        runners: {
          helper: async (helperId, mode, ctx) => {
            try {
              return await env.service.subagents.delegateToHelper(
                helperId,
                ctx.prompt,
                workspace,
                ctx.sessionId,
                ctx.runId,
                mode,
              );
            } catch (error) {
              helperError = error instanceof Error ? error.message : String(error);
              throw error;
            }
          },
          local: async () => "local",
          beginRun: () => "run_1",
          endRun: () => undefined,
          autonomyStopped: () => false,
        },
      });

      const outcome = await runStep(step);
      const dispatched = await dispatchPlan(
        plan.id,
        {
          store,
          ledger,
          recheck: () => "claude",
          runStep: async () => outcome,
        },
        NOW,
      );
      db.close();
      return { helperError, outcome, dispatched };
    });
  } finally {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  }
}

test("helper stderr usage limit produces a limit outcome with resetAt and a Run locally? offer", async () => {
  const { helperError, outcome, dispatched } = await runThroughPlan(
    `echo "Claude usage limit reached. Try again in 2h." >&2\nexit 1`,
    "review",
  );
  assert.match(helperError, /Claude usage limit reached\. Try again in 2h\./);
  assert.equal(outcome.kind, "limit");
  assert.equal(outcome.resetAt, "2026-12-20T14:00:00.000Z");
  assert.equal(dispatched.status, "stopped");
  assert.ok(dispatched.offer, "expected a Run locally? offer");
  assert.match(dispatched.offer.title, /Run locally\?/);
  assert.match(dispatched.offer.body, /about 2 hours/);
});

test("helper stdout quota error in build mode produces a limit outcome with resetAt and offer", async () => {
  const { helperError, outcome, dispatched } = await runThroughPlan(
    `echo "429 RESOURCE_EXHAUSTED: Gemini API quota exceeded. Retry in 45m."\nexit 1`,
    "build",
  );
  assert.match(helperError, /quota exceeded/i);
  assert.equal(outcome.kind, "limit");
  assert.equal(outcome.resetAt, "2026-12-20T12:45:00.000Z");
  assert.equal(dispatched.status, "stopped");
  assert.ok(dispatched.offer, "expected a Run locally? offer");
  assert.match(dispatched.offer.title, /Run locally\?/);
  assert.match(dispatched.offer.body, /about 45 minutes/);
});

test("verbose stdout does not push a stderr limit message out of the detail", async () => {
  const { outcome, dispatched } = await runThroughPlan(
    `printf '%0700d\\n' 0\necho "Claude usage limit reached. Try again in 2h." >&2\nexit 1`,
    "review",
  );
  assert.equal(outcome.kind, "limit");
  assert.equal(outcome.resetAt, "2026-12-20T14:00:00.000Z");
  assert.equal(dispatched.status, "stopped");
  assert.ok(dispatched.offer);
});

test("normal non-limit helper error stays a plain error with no Run locally? offer", async () => {
  const { helperError, outcome, dispatched } = await runThroughPlan(
    `echo "syntax error: unexpected token }" >&2\nexit 1`,
    "review",
  );
  assert.match(helperError, /syntax error: unexpected token \}/);
  assert.equal(outcome.kind, "error");
  assert.equal(outcome.resetAt, undefined);
  assert.equal(dispatched.status, "stopped");
  assert.equal(dispatched.offer, undefined);
});

test("secrets in helper stderr are scrubbed before reaching the thrown error", async () => {
  const fakeKey = "sk-abcdefghijklmnopqrstuvwx1234";
  const fakeBearer = "tok_super_secret_bearer_value";
  const fakeApiKey = "my_secret_api_key_999";
  const { helperError, outcome, dispatched } = await runThroughPlan(
    `echo "Usage limit reached. Try again in 2h. ${fakeKey} Bearer ${fakeBearer} API_KEY=${fakeApiKey}" >&2\nexit 1`,
    "review",
  );
  assert.ok(!helperError.includes(fakeKey), "sk- key must be scrubbed");
  assert.ok(!helperError.includes(fakeBearer), "Bearer token must be scrubbed");
  assert.ok(!helperError.includes(fakeApiKey), "API_KEY value must be scrubbed");
  assert.equal(outcome.kind, "limit");
  assert.equal(outcome.resetAt, "2026-12-20T14:00:00.000Z");
  assert.ok(dispatched.offer);
});
