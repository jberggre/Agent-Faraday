// A lane's changes are written only inside the project, also when the project holds links that lead elsewhere.
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { LaneManager } from "../packages/kernel/src/lanes.ts";

test("merging a lane does not write through a link", () => {
  for (const [link, path] of [["out", "out/new.txt"], ["g", "g/config"]] as const) {
    const root = mkdtempSync(join(tmpdir(), "faraday-lane-link-"));
    const project = join(root, "p");
    const outside = join(root, "outside");
    mkdirSync(join(project, ".git"), { recursive: true });
    mkdirSync(outside);
    symlinkSync(link === "out" ? outside : ".git", join(project, link));
    const lane = { id: "l", mode: "build", status: "done", workspaceId: "w", changes: [{ path, existed: false, before: null, after: "x" }] };
    const store = { getLane: () => lane, getWorkspace: () => ({ id: "w", path: project }), addCheckpoint: () => {}, updateLane: () => {} };
    const lanes = new LaneManager({ store, audit: () => {}, emit: () => {} } as never);
    assert.throws(() => lanes.merge("l"), /link/);
    assert.equal(existsSync(join(outside, "new.txt")), false);
    assert.equal(existsSync(join(project, ".git", "config")), false);
  }
});
