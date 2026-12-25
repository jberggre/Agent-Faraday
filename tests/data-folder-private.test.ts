// Chats and settings are for the owner's account only, whatever the computer's default permissions are.
import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { tempDir } from "./helpers.ts";

for (const already of [false, true]) {
  test(`other accounts cannot enter ${already ? "an existing" : "a new"} data folder`, { skip: process.platform === "win32" }, async () => {
    const tmp = tempDir("faraday-modes-");
    const before = process.umask(0o022);
    const dataDir = join(tmp.dir, "data");
    if (already) {
      mkdirSync(dataDir);
      chmodSync(dataDir, 0o755);
    }
    const service = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
    try {
      await service.init();
      assert.equal(statSync(dataDir).mode & 0o077, 0, (statSync(dataDir).mode & 0o777).toString(8));
    } finally {
      service.close();
      process.umask(before);
      tmp.cleanup();
    }
  });
}
