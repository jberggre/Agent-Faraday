import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { placeVerdict } from "../packages/kernel/src/reach.ts";
import { deletePrivateChat } from "../apps/daemon/src/chatDelete.ts";
import { COPIES_KEPT, copiesDir, forgetInCopies, makeDailyCopy } from "../apps/daemon/src/safetyCopy.ts";
import { makeService, tempDir } from "./helpers.ts";

const day = (n: number) => new Date(2026, 0, n, 12);

async function setup(t: test.TestContext) {
  const made = await makeService();
  const folder = tempDir();
  t.after(() => {
    made.cleanup();
    folder.cleanup();
  });
  const workspace = made.service.sessions.addWorkspace({ path: folder.dir, name: "w" });
  const session = made.service.sessions.createSession(workspace.id, "A very private title");
  return { ...made, session };
}

const titles = (path: string): string[] => {
  const db = new DatabaseSync(path, { readOnly: true });
  try {
    return db.prepare("SELECT title FROM sessions").all().map((row) => String(row.title));
  } finally {
    db.close();
  }
};

test("one copy a day of chats and settings, owner-only, without sign-in keys", async (t) => {
  const { service, dataDir } = await setup(t);
  writeFileSync(join(service.config.configDir, "secrets.json"), "{}");
  const made = makeDailyCopy(service, day(1));
  assert.ok(made);
  assert.equal(makeDailyCopy(service, day(1)), null);
  assert.deepEqual(titles(join(made, "faraday.db")), ["A very private title"]);
  assert.ok(existsSync(join(made, "config", "faraday.json")));
  assert.equal(existsSync(join(made, "config", "secrets.json")), false);
  for (const [path, mode] of [[copiesDir(dataDir), 0o700], [made, 0o700], [join(made, "faraday.db"), 0o600], [join(made, "config", "faraday.json"), 0o600]] as const) {
    assert.equal(statSync(path).mode & 0o777, mode, path);
  }
});

test("Faraday's file tools cannot read a copy, even when the data folder is inside the project", async (t) => {
  const { service, dataDir } = await setup(t);
  const made = makeDailyCopy(service, day(1));
  assert.ok(made && made.startsWith(dataDir + "/"));
  // Judged at a made-up place, because temporary folders are refused whatever they hold.
  const rules = { dataDir: "/srv/me/projects/faraday-data", home: "/srv/me" };
  for (const file of ["faraday.db", "config/faraday.json"]) {
    assert.equal(placeVerdict(`${rules.dataDir}${made.slice(dataDir.length)}/${file}`, rules), "secret");
  }
});

test("only the newest few days are kept, and the setting turns it off", async (t) => {
  const { service, dataDir } = await setup(t);
  for (let n = 1; n <= COPIES_KEPT + 3; n += 1) makeDailyCopy(service, day(n));
  assert.deepEqual(readdirSync(copiesDir(dataDir)).sort(), ["2026-01-04", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]);
  service.config.config.harness.safetyCopy = false;
  assert.equal(makeDailyCopy(service, day(20)), null);
});

test("a deleted chat leaves no trace in the copies", async (t) => {
  const { service, dataDir, session } = await setup(t);
  const made = makeDailyCopy(service, day(1));
  assert.ok(made);
  forgetInCopies(dataDir, session.id);
  const database = join(made, "faraday.db");
  assert.deepEqual(titles(database), []);
  assert.equal(readFileSync(database).includes("A very private title"), false);
  assert.deepEqual(readdirSync(made).sort(), ["config", "faraday.db"]);
});

test("deleting a private chat takes its words out of the audit log, the database files and every copy", async (t) => {
  const { service, dataDir } = await makeService();
  const folder = tempDir();
  t.after(() => {
    service.close();
    folder.cleanup();
  });
  const workspace = service.sessions.addWorkspace({ path: folder.dir, name: "w", private: true });
  const session = service.sessions.createSession(workspace.id, "Chat");
  const words = "lab result positive";
  service.emitEvent(session.id, undefined, "note", { text: `Plan: ${words}`.repeat(400) });
  service.audit("plan.updated", `Plan updated: ${words}`, { sessionId: session.id, data: { goal: words } });
  const daily = makeDailyCopy(service, day(1));
  assert.ok(daily);
  const manual = service.ops.opsBackup();

  assert.equal(deletePrivateChat(service, session.id, false), null);

  assert.equal(JSON.stringify(service.store.listAudit(1000)).includes(words), false);
  const database = join(dataDir, "faraday.db");
  for (const path of [database, `${database}-wal`, join(daily, "faraday.db"), manual.path]) {
    if (existsSync(path)) assert.equal(readFileSync(path).includes(words), false, path);
  }
});
