// A folder listed under "Private project paths" is private also when it was added before it was listed.
import test from "node:test";
import assert from "node:assert/strict";
import { basename, join } from "node:path";
import { mkdirSync } from "node:fs";
import { makeService, tempDir } from "./helpers.ts";

test("a private path rule covers projects already added, and a folder that holds one", async () => {
  const made = await makeService();
  const outer = tempDir("faraday-private-rule-");
  try {
    const inner = join(outer.dir, "clients", "acme");
    mkdirSync(inner, { recursive: true });
    const holder = made.service.sessions.addWorkspace({ path: outer.dir });
    const listed = made.service.sessions.addWorkspace({ path: inner });
    const read = (id: string) => made.service.store.getWorkspace(id)!.private;
    assert.equal(read(listed.id), false);
    made.service.updatePrivacy({ privateProjects: ["clients/acme"] });
    assert.equal(read(listed.id), true, "the listed project");
    assert.equal(read(holder.id), true, "the folder around it");
    made.service.updatePrivacy({ privateProjects: [basename(inner), ""] });
    assert.equal(read(listed.id), true, "listed by name");
    made.service.updatePrivacy({ privateProjects: [""] });
    assert.equal(read(listed.id), false, "an empty entry means nothing");
  } finally {
    made.cleanup();
    outer.cleanup();
  }
});
