// Local daemon contract: token auth, loopback server, UI token injection,
// Full-access gate and a full approval-driven turn over HTTP.

import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { request as httpRequest } from "node:http";
import { connect } from "node:net";
import { join } from "node:path";
import { FULL_ACCESS_PHRASE } from "@faraday/protocol";
import type { BootstrapState } from "@faraday/protocol";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import type { FaradayServer } from "../apps/daemon/src/server.ts";
import { copyFixture, tempDir } from "./helpers.ts";

async function waitFor<T>(label: string, fn: () => Promise<T | undefined | false>, timeoutMs = 15_000): Promise<T> {
  const start = Date.now();
  for (;;) {
    const value = await fn();
    if (value) return value;
    if (Date.now() - start > timeoutMs) throw new Error(`Timed out waiting for ${label}`);
    await new Promise((resolve) => setTimeout(resolve, 60));
  }
}

test("daemon API: auth, static token injection, Full gate and an approved M1 turn", async (t) => {
  const previous = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const tmp = tempDir();
  const fixture = copyFixture();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  writeFileSync(join(webDist, "index.html"), "<!doctype html><html><head><title>Faraday</title></head><body><div id=\"root\"></div></body></html>", "utf8");

  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: "test-token-123",
    webDist,
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    fixture.cleanup();
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previous;
  });

  assert.match(running.url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
  const base = running.url.replace(/\/$/, "");
  const auth = { authorization: "Bearer test-token-123", "content-type": "application/json" };

  // The static page carries no token, and the API rejects a missing one.
  const page = await fetch(`${base}/`);
  assert.equal(page.status, 200);
  const html = await page.text();
  assert.ok(!html.includes("test-token-123"));
  assert.equal((await fetch(`${base}/api/bootstrap`)).status, 401);
  assert.equal((await fetch(`${base}/api/bootstrap`, { headers: { authorization: "Bearer wrong" } })).status, 401);

  const boot = (await (await fetch(`${base}/api/bootstrap`, { headers: auth })).json()) as BootstrapState;
  assert.equal(boot.version, "2.0.0-beta.1");
  assert.equal(boot.preferences.access, "ask");
  assert.equal(boot.workspaces.length, 0);
  assert.ok(boot.server.sandbox.proven, "sandbox proof should pass on this machine");
  assert.ok(Array.isArray(boot.fenceReceipts));
  assert.equal(boot.autonomy.stopped, false);

  // Health and goals endpoints.
  const health = (await (await fetch(`${base}/api/health`, { headers: auth })).json()) as { checks: Array<{ id: string; ok: boolean }> };
  // The local model check needs a real Ollama, so it may fail on a build machine.
  assert.deepEqual(health.checks.filter((c) => !c.ok && c.id !== "local-model"), []);
  const goals = (await (await fetch(`${base}/api/goals`, { headers: auth })).json()) as { exists: boolean; path: string };
  assert.equal(typeof goals.path, "string");

  // STOP switch is owner-controlled through the API.
  const stopOn = await fetch(`${base}/api/autonomy/stop`, { method: "POST", headers: auth, body: JSON.stringify({ stopped: true }) });
  assert.equal(stopOn.status, 200);
  const stopped = (await stopOn.json()) as { stopped: boolean; stopFile: string };
  assert.equal(stopped.stopped, true);
  const bootStopped = (await (await fetch(`${base}/api/bootstrap`, { headers: auth })).json()) as BootstrapState;
  assert.equal(bootStopped.autonomy.stopped, true);
  assert.equal(bootStopped.brief.lines.find((line) => line.label === "Automations")?.text.includes("STOP is on"), true);
  const stopBad = await fetch(`${base}/api/autonomy/stop`, { method: "POST", headers: auth, body: JSON.stringify({ stopped: "yes" }) });
  assert.equal(stopBad.status, 400);
  const stopOff = await fetch(`${base}/api/autonomy/stop`, { method: "POST", headers: auth, body: JSON.stringify({ stopped: false }) });
  assert.equal(stopOff.status, 200);
  assert.equal(((await stopOff.json()) as { stopped: boolean }).stopped, false);

  // Full access always needs the typed phrase, even when it is already the saved preference.
  const noPhrase = await fetch(`${base}/api/preferences`, {
    method: "PUT",
    headers: auth,
    body: JSON.stringify({ patch: { access: "full" } }),
  });
  assert.equal(noPhrase.status, 400);
  const withPhrase = await fetch(`${base}/api/preferences`, {
    method: "PUT",
    headers: auth,
    body: JSON.stringify({ patch: { access: "full" }, confirmFull: FULL_ACCESS_PHRASE }),
  });
  assert.equal(withPhrase.status, 200);
  const wsRes = await fetch(`${base}/api/workspaces`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ path: fixture.dir, name: "calc-demo" }),
  });
  assert.equal(wsRes.status, 200);
  const workspace = (await wsRes.json()) as { id: string };
  const sessionRes = await fetch(`${base}/api/sessions`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ workspaceId: workspace.id }),
  });
  const session = (await sessionRes.json()) as { id: string };

  // A message with no phrase is refused while Full access is the saved preference.
  const fullMessage = await fetch(`${base}/api/sessions/${session.id}/messages`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ text: "Fix the failing test", mode: "build", route: "private" }),
  });
  assert.equal(fullMessage.status, 400);
  // Back to Ask, then start the real turn with no approval handler: the API owner decides each step.
  const backToAsk = await fetch(`${base}/api/preferences`, {
    method: "PUT",
    headers: auth,
    body: JSON.stringify({ patch: { access: "ask" } }),
  });
  assert.equal(backToAsk.status, 200);

  const startRes = await fetch(`${base}/api/sessions/${session.id}/messages`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ text: "Fix the failing test", mode: "build", access: "ask", route: "private" }),
  });
  assert.equal(startRes.status, 202);
  const { runId } = (await startRes.json()) as { runId: string };

  interface Detail {
    events: Array<{ type: string; data: Record<string, unknown> }>;
    runs: Array<{ id: string; status: string; error?: string }>;
    approvals: Array<{ id: string; status: string; action: { tool: string; summary: string } }>;
    artifacts: Array<{ kind: string; body: string }>;
    checks: Array<{ name: string; passed: boolean }>;
  }
  const detail = async (): Promise<Detail> => (await (await fetch(`${base}/api/sessions/${session.id}`, { headers: auth })).json()) as Detail;

  // First pending approval is the patch; approve once.
  const first = await waitFor("first approval", async () => (await detail()).approvals.find((a) => a.status === "pending"));
  assert.equal(first.action.tool, "fs_patch");
  const approve1 = await fetch(`${base}/api/approvals/${first.id}`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ decision: "once" }),
  });
  assert.equal(approve1.status, 200);
  // Second pending approval is the check command.
  const second = await waitFor("second approval", async () => (await detail()).approvals.find((a) => a.status === "pending" && a.id !== first.id));
  assert.equal(second.action.tool, "run_check");
  const approve2 = await fetch(`${base}/api/approvals/${second.id}`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ decision: "once" }),
  });
  assert.equal(approve2.status, 200);

  const finished = await waitFor("run to finish", async () => {
    const d = await detail();
    const run = d.runs.find((r) => r.id === runId);
    return run && ["done", "failed"].includes(run.status) ? d : undefined;
  });
  assert.equal(finished.runs.find((r) => r.id === runId)?.status, "done");
  assert.ok(finished.artifacts.some((a) => a.kind === "diff"));
  assert.ok(finished.checks.some((c) => c.name === "tests" && c.passed));
  assert.match(readFileSync(join(fixture.dir, "src", "calc.mjs"), "utf8"), /return a \+ b;/);
  assert.ok(finished.events.some((e) => e.type === "receipt.issued"));

  // SSE replays the session's recorded events for that session.
  const controller = new AbortController();
  const stream = await fetch(`${base}/api/events?sessionId=${session.id}`, { headers: auth, signal: controller.signal });
  assert.equal(stream.status, 200);
  assert.match(stream.headers.get("content-type") ?? "", /text\/event-stream/);
  const reader = stream.body?.getReader();
  assert.ok(reader);
  const chunk = await reader.read();
  const text = new TextDecoder().decode(chunk.value);
  assert.ok(text.includes("data: {"));
  assert.ok(text.includes("turn.started"));
  controller.abort();

  // Revert through the API restores the fixture and leaves a receipt in audit.
  const revert = await fetch(`${base}/api/runs/${runId}/revert`, { method: "POST", headers: auth, body: "{}" });
  assert.equal(revert.status, 200);
  assert.match(readFileSync(join(fixture.dir, "src", "calc.mjs"), "utf8"), /return a - b;/);
  const audit = (await (await fetch(`${base}/api/audit`, { headers: auth })).json()) as Array<{ kind: string }>;
  assert.ok(audit.some((entry) => entry.kind === "run.reverted"));

  // Library, Fleet, Automate and Connect actions round-trip and reach the audit trail.
  const post = (path: string, body: unknown = {}) => fetch(`${base}${path}`, { method: "POST", headers: auth, body: JSON.stringify(body) });
  const patch = (path: string, body: unknown) => fetch(`${base}${path}`, { method: "PATCH", headers: auth, body: JSON.stringify(body) });
  const del = (path: string) => fetch(`${base}${path}`, { method: "DELETE", headers: auth });

  const fact = (await (await post("/api/facts", { text: "Prefer small pull requests with tests.", scope: "procedural" })).json()) as { id: string };
  assert.equal((await post("/api/facts", { text: "key is sk-abcdefghijklmnopqrstuvwx" })).status, 400);
  assert.equal((await del(`/api/facts/${fact.id}`)).status, 200);
  const doc = (await (await post("/api/knowledge", { title: "Release checklist", body: "Run the test suite before a release." })).json()) as { id: string };
  assert.equal((await del(`/api/knowledge/${doc.id}`)).status, 200);
  const skill = (await (await post("/api/skills", { name: "Release Notes", description: "Summarize a diff", body: "# Release notes\n\nSummarize changes from the diff.\n" })).json()) as { id: string; status: string };
  assert.equal(skill.status, "draft");
  assert.equal((await (await post(`/api/skills/${skill.id}/test`)).json() as { status: string }).status, "tested");
  assert.equal((await (await post(`/api/skills/${skill.id}/activate`)).json() as { status: string }).status, "active");
  const exported = (await (await post("/api/memory/export")).json()) as { dir: string; facts: unknown[] };
  assert.equal(typeof exported.dir, "string");
  assert.ok(exported.facts.length >= 0);

  assert.equal((await post("/api/packs/web-helpers/toggle", { enabled: true })).status, 200);
  const unavailablePack = await post("/api/packs/desktop-control/toggle", { enabled: true });
  assert.equal(unavailablePack.status, 400);
  assert.match(((await unavailablePack.json()) as { error: string }).error, /not available/i);
  const addedConnector = await post("/api/connectors", { name: "Test MCP server", kind: "mcp" });
  assert.equal(addedConnector.status, 200);
  const refusedConnector = await post("/api/connectors/mcp-local/toggle", { enabled: true });
  assert.equal(refusedConnector.status, 400);
  assert.match(((await refusedConnector.json()) as { error: string }).error, /not available in this version/i);
  const pairing = (await (await post("/api/devices/pair", { name: "Test phone", kind: "phone" })).json()) as { device: { id: string }; token: string; note: string };
  assert.ok(pairing.token.length > 20);
  assert.match(pairing.note, /will not be shown again/);
  assert.equal((await post(`/api/devices/${pairing.device.id}/revoke`)).status, 200);

  const job = (await (await post("/api/jobs", { title: "Test plan job", prompt: "Explain this project", workspaceId: workspace.id, schedule: { kind: "hourly" }, mode: "plan", access: "ask", route: "private" })).json()) as { id: string };
  assert.equal((await patch(`/api/jobs/${job.id}`, { enabled: false })).status, 200);
  assert.equal((await del(`/api/jobs/${job.id}`)).status, 200);
  const draft = (await (await post("/api/outbox", { to: "owner@example.com", subject: "Hello", body: "Draft body" })).json()) as { id: string; status: string };
  assert.equal(draft.status, "draft");
  const sendAttempt = await post(`/api/outbox/${draft.id}/send`, { confirm: "SEND" });
  assert.equal(sendAttempt.status, 400);
  assert.match(((await sendAttempt.json()) as { error: string }).error, /not available yet/i);
  const afterSend = (await (await fetch(`${base}/api/bootstrap`, { headers: auth })).json()) as BootstrapState;
  assert.equal(afterSend.outbox.find((d) => d.id === draft.id)?.status, "draft");
  assert.equal((await del(`/api/outbox/${draft.id}`)).status, 200);

  const previousProbe = process.env.FARADAY_NO_HELPER_PROBE;
  process.env.FARADAY_NO_HELPER_PROBE = "1";
  const helperProof = await post("/api/helpers/claude/prove", {});
  if (previousProbe === undefined) delete process.env.FARADAY_NO_HELPER_PROBE;
  else process.env.FARADAY_NO_HELPER_PROBE = previousProbe;
  assert.equal(helperProof.status, 200);
  assert.equal(((await helperProof.json()) as { ok: boolean }).ok, false);
  // Connections: the marketplace view, the guarded check and the install plan. No real tool runs.
  const connections = (await (await fetch(`${base}/api/connections`, { headers: auth })).json()) as Array<{ id: string; state: string; canCheck: boolean; canInstall: boolean }>;
  assert.ok(connections.some((c) => c.id === "claude"));
  for (const id of ["freebuff", "deepai-code"]) {
    const entry = connections.find((c) => c.id === id);
    assert.ok(entry, id);
    assert.equal(entry.canCheck, false, id);
    assert.equal(entry.canInstall, false, id);
    const refusedCheck = await post("/api/connections/check", { id });
    assert.equal(refusedCheck.status, 400, id);
    const refusedInstall = await post("/api/connections/install", { id, platform: "linux" });
    assert.equal(refusedInstall.status, 400, id);
  }
  const claudeInstall = await post("/api/connections/install", { id: "claude", platform: "linux" });
  assert.equal(claudeInstall.status, 200);
  assert.equal(((await claudeInstall.json()) as { command: string }).command, "npm install -g @anthropic-ai/claude-code");
  assert.equal((await post("/api/connections/install", { id: "nope" })).status, 404);
  const previousProbeForCheck = process.env.FARADAY_NO_HELPER_PROBE;
  process.env.FARADAY_NO_HELPER_PROBE = "1";
  const claudeCheck = await post("/api/connections/check", { id: "claude" });
  if (previousProbeForCheck === undefined) delete process.env.FARADAY_NO_HELPER_PROBE;
  else process.env.FARADAY_NO_HELPER_PROBE = previousProbeForCheck;
  assert.equal(claudeCheck.status, 200);
  assert.equal(((await claudeCheck.json()) as { connection: { id: string } }).connection.id, "claude");

  const refreshed = await post("/api/passports/refresh", {});
  assert.equal(refreshed.status, 200);
  assert.ok(Array.isArray(await refreshed.json()));

  const finalAudit = (await (await fetch(`${base}/api/audit`, { headers: auth })).json()) as Array<{ kind: string }>;
  const kinds = new Set(finalAudit.map((entry) => entry.kind));
  for (const kind of [
    "memory.add",
    "memory.delete",
    "knowledge.add",
    "knowledge.delete",
    "skill.create",
    "skill.tested",
    "skill.activate",
    "memory.export",
    "pack.toggle",
    "connector.add",
    "connector.toggle_unavailable",
    "device.pair",
    "device.revoke",
    "job.create",
    "job.update",
    "job.delete",
    "outbox.draft",
    "outbox.send_unavailable",
    "outbox.delete",
    "helper.prove",
    "passports.refresh",
    "autonomy.stop",
    "autonomy.resume",
  ]) {
    assert.ok(kinds.has(kind), `missing audit kind ${kind}`);
  }
  assert.ok(!kinds.has("owner_act.send"));

  // Bad input fails cleanly.
  const badApproval = await fetch(`${base}/api/approvals/${first.id}`, { method: "POST", headers: auth, body: JSON.stringify({ decision: "maybe" }) });
  assert.equal(badApproval.status, 400);
  const missing = await fetch(`${base}/api/no-such-route`, { headers: auth });
  assert.equal(missing.status, 404);
});

// Sends a request with an explicit Host header, the way a DNS-rebinding page would.
function statusWithHost(port: number, path: string, host: string, token?: string): Promise<number> {
  return new Promise((resolvePromise, reject) => {
    const headers: Record<string, string> = { host };
    if (token) headers.authorization = `Bearer ${token}`;
    const req = httpRequest({ host: "127.0.0.1", port, path, method: "GET", headers }, (res) => {
      res.resume();
      res.on("end", () => resolvePromise(res.statusCode ?? 0));
    });
    req.on("error", reject);
    req.end();
  });
}

test("daemon rejects any Host header that is not localhost, 127.0.0.1 or [::1]", async (t) => {
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  mkdirSync(webDist, { recursive: true });
  writeFileSync(join(webDist, "index.html"), "<!doctype html><html><head></head><body></body></html>", "utf8");
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: "test-token-host",
    webDist,
  });
  t.after(() => running.close());
  const port = running.port;

  for (const host of [`evil.example:${port}`, `attacker.localhost.evil.example:${port}`, "evil.example", `127.0.0.1.nip.io:${port}`]) {
    assert.equal(await statusWithHost(port, "/", host), 403, `index page for ${host}`);
    assert.equal(await statusWithHost(port, "/api/health", host, "test-token-host"), 403, `api for ${host}`);
  }
  // HTTP/1.1 without any Host line, written by hand because Node adds one by itself.
  const rawStatus = await new Promise<number>((resolvePromise, reject) => {
    const socket = connect(port, "127.0.0.1", () => socket.write("GET /api/health HTTP/1.1\r\nAuthorization: Bearer test-token-host\r\nConnection: close\r\n\r\n"));
    let data = "";
    socket.on("data", (chunk) => (data += chunk.toString("utf8")));
    socket.on("end", () => resolvePromise(Number(/^HTTP\/1\.1 (\d{3})/.exec(data)?.[1] ?? 0)));
    socket.on("error", reject);
  });
  // Node's HTTP parser refuses a Host-less HTTP/1.1 request with 400 before our handler runs.
  assert.ok(rawStatus === 400 || rawStatus === 403, `no Host header is refused (got ${rawStatus})`);
  for (const host of [`localhost:${port}`, `127.0.0.1:${port}`, `[::1]:${port}`, "localhost", "127.0.0.1", "[::1]"]) {
    assert.equal(await statusWithHost(port, "/api/health", host, "test-token-host"), 200, `api for ${host}`);
    assert.equal(await statusWithHost(port, "/", host), 200, `index page for ${host}`);
  }
});
