import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { makeService } from "./helpers.ts";

test("adding a folder accepts ~ and creates a missing folder only when asked", async () => {
  const home = mkdtempSync(join(tmpdir(), "faraday-home-"));
  const before = process.env.HOME;
  process.env.HOME = home;
  const made = await makeService();
  try {
    assert.equal(homedir(), home);
    const sessions = made.service.sessions;
    assert.throws(() => sessions.addWorkspace({ path: "~/projects/tip" }), new RegExp(`^Error: Folder does not exist: ${join(home, "projects/tip")}$`));
    assert.equal(existsSync(join(home, "projects")), false, "nothing is created without a yes");
    const added = sessions.addWorkspace({ path: "~/projects/tip", create: true });
    assert.equal(added.path, join(home, "projects/tip"));
    assert.equal(existsSync(added.path), true);
    assert.equal(sessions.addWorkspace({ path: "~" }).path, home);
    writeFileSync(join(home, "notes.txt"), "x");
    assert.throws(() => sessions.addWorkspace({ path: "~/notes.txt", create: true }), /is a file, not a folder/);
  } finally {
    process.env.HOME = before;
    await made.cleanup();
  }
});
