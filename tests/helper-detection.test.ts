import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { detectHelpers, PassportStore } from "../packages/kernel/src/passports.ts";

test("detecting helpers never runs freebuff, not even for its version", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-detect-"));
  const marker = join(dir, "ran");
  const fake = join(dir, "freebuff");
  writeFileSync(fake, `#!/bin/sh\n: > '${marker}'\necho 1.0\n`);
  chmodSync(fake, 0o755);
  const before = { path: process.env.PATH, home: process.env.FARADAY_HOME };
  process.env.PATH = dir;
  delete process.env.FARADAY_HOME;
  const meta = new Map<string, string>();
  const store = { getMeta: (k: string) => meta.get(k), setMeta: (k: string, v: string) => void meta.set(k, v) };
  try {
    for (const fresh of [false, true]) {
      const helper = detectHelpers(new PassportStore(store as never), fresh).find((h) => h.id === "freebuff");
      assert.equal(helper?.installed, true);
    }
    assert.equal(existsSync(marker), false);
  } finally {
    process.env.PATH = before.path;
    if (before.home !== undefined) process.env.FARADAY_HOME = before.home;
    rmSync(dir, { recursive: true, force: true });
  }
});
