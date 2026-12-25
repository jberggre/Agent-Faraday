// A private project that sits inside another project's folder stays private when the outer one is open.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { makeService, tempDir } from "./helpers.ts";
import { leakServer, turn } from "./helpers/leakRig.ts";

const MARK = "zebra-payroll-9915";

async function rig() {
  const online = await leakServer("unused");
  const made = await makeService();
  const outer = tempDir("faraday-private-sub-");
  mkdirSync(join(outer.dir, "clients", "acme"), { recursive: true });
  writeFileSync(join(outer.dir, "clients", "acme", "notes.txt"), `salary ${MARK}\n`);
  writeFileSync(join(outer.dir, "readme.txt"), "nothing here\n");
  process.env.FAKE_ONLINE_KEY = "made-up-key-000000";
  made.service.config.updateModels({
    ollamaUrl: "http://127.0.0.1:1",
    providers: [{ id: "online", label: "Online", kind: "openai", baseUrl: `http://127.0.0.1:${online.port}/v1`, model: "big-online", apiKeyEnv: "FAKE_ONLINE_KEY", private: false }],
  });
  const workspace = made.service.sessions.addWorkspace({ path: outer.dir });
  made.service.sessions.addWorkspace({ path: join(outer.dir, "clients", "acme"), private: true });
  const session = made.service.sessions.createSession(workspace.id);
  return { online, service: made.service, session, cleanup: () => { made.cleanup(); outer.cleanup(); online.close(); } };
}

for (const call of [
  { name: "fs_read", arguments: { path: "clients/acme/notes.txt" } },
  { name: "fs_search", arguments: { query: "salary" } },
]) {
  test(`${call.name} from the outer project does not send a private subfolder online`, async () => {
    const r = await rig();
    try {
      r.online.calls.push(call);
      await turn(r.service, r.session.id, "look around");
      assert.equal(r.online.sent.some((body) => body.includes(MARK)), false, "private project text was sent online");
    } finally {
      r.cleanup();
    }
  });
}
