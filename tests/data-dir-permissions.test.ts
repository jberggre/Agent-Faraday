// The data folder holds control.token, the chat database, facts and the audit log. On a machine with
// more than one account, nothing in it may be reachable by anyone but the owner: the folder itself
// must refuse other accounts entry, whatever mode its files end up with.
import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/service.ts";
import { createFaradayServer } from "../apps/daemon/src/server.ts";

function mode(path: string): number {
  return statSync(path).mode & 0o777;
}

test("FaradayService closes its data folder to other accounts", async () => {
  const root = mkdtempSync(join(tmpdir(), "faraday-perm-"));
  try {
    const dataDir = join(root, "data");
    const service = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
    try {
      assert.equal(mode(dataDir), 0o700, "the data folder should be readable and listable by the owner only");
    } finally {
      service.close();
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("an upgrade from a looser, pre-existing data folder is tightened on start", async () => {
  const root = mkdtempSync(join(tmpdir(), "faraday-perm-"));
  try {
    const dataDir = join(root, "data");
    // An older Faraday, or a careless restore, could have left the folder world-readable.
    mkdirSync(dataDir, { recursive: true, mode: 0o755 });
    chmodSync(dataDir, 0o755);
    assert.equal(mode(dataDir), 0o755, "the test setup itself should start out loose");
    const service = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
    try {
      assert.equal(mode(dataDir), 0o700, "starting Faraday should re-tighten an inherited, looser folder");
    } finally {
      service.close();
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the daemon's own data-folder setup also closes it to other accounts, before control.token is written", async () => {
  const root = mkdtempSync(join(tmpdir(), "faraday-perm-"));
  try {
    const dataDir = join(root, "data");
    const webDist = join(root, "web");
    mkdirSync(webDist, { recursive: true });
    const running = await createFaradayServer({ dataDir, port: 0, seedSample: false, startScheduler: false, token: "t", webDist });
    try {
      assert.equal(mode(dataDir), 0o700);
      assert.equal(mode(join(dataDir, "control.token")), 0o600);
    } finally {
      await running.close();
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
