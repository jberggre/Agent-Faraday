import { chmodSync, cpSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";

export function tempDir(prefix = "faraday-v2-test-"): { dir: string; cleanup: () => void } {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  return { dir, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
}

export function copyFixture(): { dir: string; cleanup: () => void } {
  const dir = mkdtempSync(join(tmpdir(), "faraday-v2-fixture-"));
  cpSync(join(process.cwd(), "fixtures", "calc-demo"), dir, { recursive: true });
  return { dir, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
}

export async function makeService(browser?: ConstructorParameters<typeof FaradayService>[0]["browser"]): Promise<{ service: FaradayService; dataDir: string; cleanup: () => void }> {
  const tmp = tempDir();
  const service = new FaradayService({ dataDir: join(tmp.dir, "data"), seedSample: false, startScheduler: false, browser });
  await service.init();
  return {
    service,
    dataDir: join(tmp.dir, "data"),
    cleanup: () => {
      service.close();
      tmp.cleanup();
    },
  };
}

/** A stand-in `claude` on PATH, for tests that need a helper to be installed. A GitHub runner has none. Call it
 *  before makeService, which looks once and remembers. */
export function standInClaude(): () => void {
  const bin = tempDir("faraday-claude-");
  writeFileSync(join(bin.dir, "claude"), '#!/bin/sh\necho "stand-in-claude 1.0.0"\n');
  chmodSync(join(bin.dir, "claude"), 0o755);
  const previous = process.env.PATH ?? "";
  process.env.PATH = `${bin.dir}:${previous}`;
  return () => {
    process.env.PATH = previous;
    bin.cleanup();
  };
}
