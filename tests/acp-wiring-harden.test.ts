import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { mkdtempSync, rmSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { ChildProcess } from "node:child_process";
import type { RoutedStep } from "@faraday/protocol";
import { realRunners } from "../apps/daemon/src/planWiring.ts";
import { createNodeAcpSpawner } from "../packages/kernel/src/acp/nodeSpawner.ts";
import { helperSandbox } from "../packages/kernel/src/orchestrator.ts";
import type { FaradayService } from "@faraday/kernel";

function fakeChild(): ChildProcess {
  const proc = new EventEmitter() as ChildProcess;
  proc.stdin = Object.assign(new EventEmitter(), { destroyed: false, writable: true, write: () => true }) as never;
  proc.stdout = new EventEmitter() as never;
  proc.stderr = new EventEmitter() as never;
  proc.kill = () => true;
  return proc;
}

describe("ACP wiring hardening", () => {
  it("blocks flagged/secret prompts with Cloud Fence before spawning", async () => {
    const fakeService = {
      dataDir: "/tmp/faraday-test-acp-fence",
      config: { config: { privacy: { checks: true, keywords: ["CONFIDENTIAL_TOKEN"] } } },
      store: {
        getSession: () => ({ id: "sess-1", workspaceId: "ws-1" }),
        getWorkspace: () => ({ id: "ws-1", path: "/tmp/ws", private: false }),
      },
    } as unknown as FaradayService;

    const runners = realRunners(fakeService);
    const step: RoutedStep = {
      id: "s1",
      title: "External ACP step",
      kind: "review",
      provider: "claude",
      model: "claude-sonnet",
      reason: "test",
      estimate: "small",
      reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
      dependsOn: [],
    };

    const result = await runners.acp!(step, {
      prompt: "Please inspect this secret: CONFIDENTIAL_TOKEN",
      sessionId: "sess-1",
      runId: "run-1",
    } as never);

    assert.equal(result.ok, false);
    assert.equal(result.kind, "error");
    assert.match(result.detail ?? "", /outbound blocked by Cloud Fence/i);
  });

  it("wraps ACP spawn args with bwrap and dataDir deny masks when sandboxProven is true", () => {
    const dir = mkdtempSync(join(tmpdir(), "faraday-acp-sandbox-"));
    const dataDir = join(dir, "data");
    const wsDir = join(dir, "ws");
    mkdirSync(dataDir, { recursive: true });
    for (const file of ["secrets.json", "control.token", "faraday.db", "ledger.db"]) {
      writeFileSync(join(dataDir, file), "x");
    }
    try {
      const sandbox = helperSandbox(wsDir, "claude", dataDir);
      assert.ok(sandbox, "helperSandbox should return a spec");

      let capturedCommand = "";
      let capturedArgs: string[] = [];
      const spawnFn = ((cmd: string, args: readonly string[]) => {
        capturedCommand = cmd;
        capturedArgs = [...args];
        return fakeChild();
      }) as never;

      const spawner = createNodeAcpSpawner([], {
        sandbox,
        sandboxProven: true,
        spawnFn,
      });

      spawner({ command: "claude", args: ["--acp"], cwd: wsDir });

      assert.equal(capturedCommand, "/usr/bin/bwrap");
      assert.ok(capturedArgs.includes("--die-with-parent"));
      assert.ok(capturedArgs.includes("--unshare-pid"));
      assert.ok(capturedArgs.includes("--chdir"));
      assert.ok(capturedArgs.includes(wsDir));
      const joined = capturedArgs.join(" ");
      assert.match(joined, /secrets\.json/);
      assert.match(joined, /control\.token/);
      assert.match(joined, /faraday\.db/);
      assert.match(joined, /ledger\.db/);
      assert.match(joined, /desktop/);
      assert.equal(capturedArgs.at(-2), "claude");
      assert.equal(capturedArgs.at(-1), "--acp");
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("does not wrap with bwrap when sandboxProven is false", () => {
    let capturedCommand = "";
    let capturedArgs: string[] = [];
    const spawnFn = ((cmd: string, args: readonly string[]) => {
      capturedCommand = cmd;
      capturedArgs = [...args];
      return fakeChild();
    }) as never;

    const spawner = createNodeAcpSpawner([], {
      sandbox: { workspaceDir: "/tmp/ws" },
      sandboxProven: false,
      spawnFn,
    });

    spawner({ command: "claude", args: ["--acp"], cwd: "/tmp/ws" });

    assert.equal(capturedCommand, "claude");
    assert.deepEqual(capturedArgs, ["--acp"]);
  });
});
