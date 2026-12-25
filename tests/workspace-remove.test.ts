// Taking a project off the list leaves its folder and chats alone.
import test from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { copyFixture, makeService } from "./helpers.ts";

async function setup(t: { after: (fn: () => void) => void }) {
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => { env.cleanup(); fixture.cleanup(); });
  const { service } = env;
  const workspace = service.sessions.addWorkspace({ path: fixture.dir, name: "Throwaway" });
  const listed = () => service.store.listWorkspaces().some((w) => w.id === workspace.id);
  return { service, workspace, listed };
}

test("a removed project leaves the list, its files and chats stay, and adding the folder brings it back", async (t) => {
  const { service, workspace, listed } = await setup(t);
  const chat = service.sessions.createSession(workspace.id);
  service.sessions.removeWorkspace(workspace.id);
  assert.equal(listed(), false);
  assert.ok(existsSync(join(workspace.path, "README.md")));
  assert.ok(service.store.getSession(chat.id));
  assert.equal(service.store.getWorkspace(workspace.id)?.name, "Throwaway", "an old chat still knows its project");
  assert.equal(service.sessions.addWorkspace({ path: workspace.path }).id, workspace.id);
  assert.equal(listed(), true);
});

test("a project that a task or a scheduled job is using is not removed", async (t) => {
  const { service, workspace, listed } = await setup(t);
  const chat = service.sessions.createSession(workspace.id);
  service.store.createRun({ id: "run_busy", sessionId: chat.id, workspaceId: workspace.id, status: "acting", mode: "build", access: "ask", route: "private", model: "m", prompt: "p", startedAt: Math.floor(Date.now() / 1000) });
  assert.throws(() => service.sessions.removeWorkspace(workspace.id), /still working in Throwaway/);
  service.store.updateRun("run_busy", { status: "done" });
  const job = service.scheduler.createJob({ title: "Nightly", prompt: "p", workspaceId: workspace.id, schedule: { kind: "interval", everyMinutes: 60 } });
  assert.throws(() => service.sessions.removeWorkspace(workspace.id), /"Nightly" uses Throwaway/);
  service.store.updateJob(job.id, { enabled: false });
  service.sessions.removeWorkspace(workspace.id);
  assert.equal(listed(), false);
  assert.throws(() => service.sessions.removeWorkspace("ws_nope"), /not found/);
});
