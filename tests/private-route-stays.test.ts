// "This computer only" and private projects must not be answered by a model that runs somewhere else,
// whatever the "local" settings point at.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService, tempDir } from "./helpers.ts";
import { elsewhere, leakServer, turn } from "./helpers/leakRig.ts";

const MARK = "zebra-merger-7731";

async function rig(options: { url?: (port: number) => string; model?: string; tag?: Record<string, unknown>; private?: boolean }) {
  const model = options.model ?? "gemma4:12b";
  const server = await leakServer(model, options.tag);
  const made = await makeService();
  const project = tempDir("faraday-private-route-");
  made.service.config.updateModels({ ollamaUrl: (options.url ?? ((port) => `http://127.0.0.1:${port}`))(server.port), localModel: model, providers: [] });
  const workspace = made.service.sessions.addWorkspace({ path: project.dir, private: options.private });
  const session = made.service.sessions.createSession(workspace.id);
  return { server, service: made.service, session, cleanup: () => { made.cleanup(); project.cleanup(); server.close(); } };
}

const cases = {
  "an Ollama address on another machine": { url: elsewhere },
  "an Ollama cloud model": { model: "gpt-oss:120b-cloud" },
  "a cloud model under another name": { model: "work-helper:latest", tag: { remote_model: "gpt-oss:120b", remote_host: "https://ollama.com:443" } },
};

for (const [name, setup] of Object.entries(cases)) {
  for (const how of ["the This computer only route", "a private project"]) {
    test(`${how} sends nothing to ${name}`, async () => {
      const r = await rig({ ...setup, private: how === "a private project" });
      try {
        const run = await turn(r.service, r.session.id, `summarise ${MARK}`, how === "a private project" ? {} : { route: "private" });
        assert.equal(r.server.sent.some((body) => body.includes(MARK)), false, "the request left this computer");
        assert.equal(run.status, "failed");
      } finally {
        r.cleanup();
      }
    });
  }
}

test("a private keyword is still checked before it goes to an Ollama on another machine", async () => {
  const r = await rig({ url: elsewhere });
  try {
    const run = await turn(r.service, r.session.id, `the confidential ${MARK} note`);
    assert.equal(r.server.sent.length, 0);
    assert.match(run.error ?? "", /Privacy checks blocked/);
  } finally {
    r.cleanup();
  }
});

test("a model on this computer still answers on the private route", async () => {
  const r = await rig({});
  try {
    const run = await turn(r.service, r.session.id, `summarise ${MARK}`, { route: "private" });
    assert.equal(run.status, "done", run.error);
    assert.equal(r.server.sent.length, 1);
  } finally {
    r.cleanup();
  }
});
