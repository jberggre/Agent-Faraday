import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { join } from "node:path";
import { Store } from "../packages/kernel/src/store.ts";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { tempDir } from "./helpers.ts";
import { connectorCatalog, getConnector, type ConnectorEntry } from "../packages/kernel/src/connect/catalog.ts";
import { scanConnectors, type DetectDeps } from "../packages/kernel/src/connect/detect.ts";
import {
  buildConnections,
  checkRefusal,
  planInstall,
  proofFromPassport,
  runConnectionCheck,
} from "../packages/kernel/src/connect/view.ts";

// Fake filesystem: only the listed files exist, and only the listed ones are executable.
function fakeFs(files: string[], executable: string[]): DetectDeps {
  return {
    pathDirs: ["/fake/bin"],
    exists: (path) => files.includes(path),
    isExecutable: (path) => executable.includes(path),
  };
}

const userOnly = ["freebuff", "deepai-code"];

test("buildConnections: a binary on PATH with no proof is installed, not connected", () => {
  const catalog = connectorCatalog();
  const fs = fakeFs(["/fake/bin/claude"], ["/fake/bin/claude"]);
  const views = buildConnections({ catalog, detected: scanConnectors(fs), proofFor: () => null });
  const claude = views.find((v) => v.id === "claude");
  assert.ok(claude);
  assert.equal(claude.installed, true);
  assert.equal(claude.state, "installed");
  assert.equal(claude.canCheck, true);
  assert.equal(claude.route, "best-results");
});

test("buildConnections: a passed proof makes the entry connected", () => {
  const catalog = connectorCatalog();
  const fs = fakeFs(["/fake/bin/codex"], ["/fake/bin/codex"]);
  const views = buildConnections({
    catalog,
    detected: scanConnectors(fs),
    proofFor: (id) => (id === "codex" ? { passed: true, at: 1700000000 } : null),
  });
  const codex = views.find((v) => v.id === "codex");
  assert.equal(codex?.state, "connected");
  assert.equal(codex?.provedAt, 1700000000);
});

test("buildConnections: a failed proof on an installed binary needs login", () => {
  const catalog = connectorCatalog();
  const fs = fakeFs(["/fake/bin/codex"], ["/fake/bin/codex"]);
  const views = buildConnections({
    catalog,
    detected: scanConnectors(fs),
    proofFor: (id) => (id === "codex" ? { passed: false } : null),
  });
  assert.equal(views.find((v) => v.id === "codex")?.state, "needs_login");
});

test("buildConnections: freebuff and deepai-code are found by file presence and never checkable or installable", () => {
  const catalog = connectorCatalog();
  const fs = fakeFs(["/fake/bin/freebuff"], []);
  const views = buildConnections({ catalog, detected: scanConnectors(fs), proofFor: () => null });
  const freebuff = views.find((v) => v.id === "freebuff");
  assert.ok(freebuff);
  assert.equal(freebuff.installed, true);
  assert.equal(freebuff.userOperatedOnly, true);
  assert.equal(freebuff.canCheck, false);
  assert.equal(freebuff.canInstall, false);
  for (const id of userOnly) {
    const view = views.find((v) => v.id === id);
    assert.ok(view, id);
    assert.equal(view.canCheck, false, id);
  }
});

test("runConnectionCheck: refuses userOperatedOnly and never calls the prover", async () => {
  for (const id of userOnly) {
    let calls = 0;
    const result = await runConnectionCheck(getConnector(id), async () => {
      calls += 1;
      throw new Error("prover must not run");
    });
    assert.equal(result.ok, false, id);
    assert.equal(calls, 0, id);
  }
});

test("runConnectionCheck: refuses unknown and blocked entries before the prover", async () => {
  let calls = 0;
  const prover = async () => {
    calls += 1;
    return { ok: true, message: "" };
  };
  assert.equal((await runConnectionCheck(undefined, prover)).ok, false);
  const gemini = getConnector("gemini");
  assert.ok(gemini?.blockedReason);
  assert.equal((await runConnectionCheck(gemini, prover)).ok, false);
  assert.equal(calls, 0);
});

test("runConnectionCheck: an agent-cli runs the existing proof for its id", async () => {
  const seen: string[] = [];
  const result = await runConnectionCheck(getConnector("claude"), async (id) => {
    seen.push(id);
    return { ok: true, message: "passed" };
  });
  assert.deepEqual(seen, ["claude"]);
  assert.deepEqual(result, { ok: true, message: "passed" });
});

test("planInstall: returns the npm command for a verified package and never runs anything", () => {
  const result = planInstall(getConnector("claude"), "linux");
  assert.equal(result.ok, true);
  if (result.ok) {
    assert.equal(result.plan.command, "npm install -g @anthropic-ai/claude-code");
    assert.ok(result.plan.loginSteps.length >= 1);
  }
});

test("planInstall: an entry without a verified command returns an empty command with a manual note", () => {
  const result = planInstall(getConnector("agy"), "linux");
  assert.equal(result.ok, true);
  if (result.ok) {
    assert.equal(result.plan.command, "");
    assert.match(result.plan.note, /install page/);
  }
});

test("planInstall: refuses user-operated, blocked and unknown entries", () => {
  for (const id of userOnly) {
    const refused = planInstall(getConnector(id), "linux");
    assert.equal(refused.ok, false, id);
    if (!refused.ok) assert.equal(refused.status, 400);
  }
  const blocked = planInstall(getConnector("gemini"), "linux");
  assert.equal(blocked.ok, false);
  const unknown = planInstall(undefined, "linux");
  assert.equal(unknown.ok, false);
  if (!unknown.ok) assert.equal(unknown.status, 404);
});

test("planInstall: every agent-cli install plan is a command or a manual note, and no user-operated entry gets one", () => {
  for (const entry of connectorCatalog().filter((e) => e.kind === "agent-cli" && !e.blockedReason)) {
    const result = planInstall(entry, "linux");
    assert.equal(result.ok, true, entry.id);
    if (result.ok) assert.ok(result.plan.command.length > 0 || result.plan.note.length > 0, entry.id);
  }
});

test("checkRefusal: null only for checkable agent-cli entries", () => {
  assert.equal(checkRefusal(getConnector("claude")), null);
  assert.ok(checkRefusal(getConnector("freebuff")));
  assert.ok(checkRefusal(undefined));
});

test("proofFromPassport maps the version-aware helper passport", () => {
  const base = { subjectType: "helper" as const, subjectId: "claude", version: "1", environment: "e", proofCommand: "p" };
  assert.equal(proofFromPassport(undefined), null);
  assert.deepEqual(proofFromPassport({ ...base, status: "proven", provedAt: 5 }), { passed: true, at: 5 });
  assert.deepEqual(proofFromPassport({ ...base, status: "experimental", evidenceHash: "abc" }), { passed: false });
  assert.equal(proofFromPassport({ ...base, status: "experimental" }), null);
  assert.equal(proofFromPassport({ ...base, status: "lapsed" }), null);
  assert.equal(proofFromPassport({ ...base, status: "unavailable" }), null);
});

test("an unknown entry in the fake catalog is not a problem for buildConnections", () => {
  const extra: ConnectorEntry = { id: "x", name: "X", kind: "agent-cli", summary: "", installRecipes: [], loginSteps: [] };
  const views = buildConnections({ catalog: [extra], detected: [], proofFor: () => null });
  assert.equal(views[0].state, "not_installed");
  assert.equal(views[0].canInstall, false);
});

test("canInstall is false when the only install recipe has no command", () => {
  const noCommand: ConnectorEntry = {
    id: "nocmd",
    name: "No command",
    kind: "agent-cli",
    summary: "",
    installRecipes: [{ platform: "any", command: "", note: "Install it from the tool's page" }],
    loginSteps: [],
  };
  const withCommand: ConnectorEntry = { ...noCommand, id: "cmd", installRecipes: [{ platform: "any", command: "npm install -g x", note: "" }] };
  const [empty, real] = buildConnections({ catalog: [noCommand, withCommand], detected: [], proofFor: () => null });
  assert.equal(empty.canInstall, false);
  assert.equal(real.canInstall, true);
});

test("a failed check is still reported after the store is reopened", (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  // A database written by the unmodified store, before connection_checks existed.
  const dbPath = join(tmp.dir, "faraday.db");
  const before = new DatabaseSync(dbPath);
  before.exec(readFileSync(join(process.cwd(), "tests", "fixtures", "faraday-before-connection-checks.sql"), "utf8"));
  before.close();
  const store = new Store(dbPath);
  store.saveConnectionCheck("codex", { ok: false, at: 1700000100, note: "Login was not found." });
  store.saveConnectionCheck("claude", { ok: true, at: 1700000200, note: "passed" });
  store.saveConnectionCheck("codex", { ok: false, at: 1700000300, note: "Still not logged in." });
  store.close();
  const reopened = new Store(dbPath);
  assert.deepEqual(reopened.loadConnectionChecks(), {
    codex: { ok: false, at: 1700000300, note: "Still not logged in." },
    claude: { ok: true, at: 1700000200, note: "passed" },
  });
  assert.equal(reopened.listEvents("ses_fixture").length, 1, "existing data survives the migration");
  reopened.close();
});

test("GET /api/connections view carries the saved check after a service restart", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const dataDir = join(tmp.dir, "data");
  const first = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
  await first.init();
  first.store.saveConnectionCheck("claude", { ok: false, at: 1700000400, note: "Claude check failed." });
  first.close();
  const second = new FaradayService({ dataDir, seedSample: false, startScheduler: false });
  await second.init();
  t.after(() => second.close());
  const claude = second.connections.connections().find((c) => c.id === "claude");
  assert.deepEqual(claude?.lastCheck, { ok: false, at: 1700000400, note: "Claude check failed." });
});
