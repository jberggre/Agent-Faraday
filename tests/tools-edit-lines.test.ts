import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { evaluateAction } from "../packages/kernel/src/policy.ts";
import type { PolicyContext } from "../packages/kernel/src/policy.ts";
import { createTools } from "../packages/kernel/src/tools.ts";
import type { ToolContext, ToolDefinition } from "../packages/kernel/src/tools.ts";
import { hashLines } from "../packages/kernel/src/lineRangeEdit.ts";
import { makeService, tempDir } from "./helpers.ts";

function toolNamed(name: string): ToolDefinition {
  const tool = createTools().find((candidate) => candidate.name === name);
  assert.ok(tool, `${name} exists`);
  return tool;
}

function contextFor(root: string): ToolContext {
  return {
    workspace: { id: "w", name: "w", path: root, isGit: false, private: false, createdAt: 0 },
    sessionId: "s",
    runId: "r",
    privateMode: false,
    callbacks: {} as ToolContext["callbacks"],
  };
}

const NOTES = "alpha\nbeta\ngamma\ndelta\n";

test("fs_edit_lines replaces a range and reports the counts, the new total and the new range hash", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), NOTES);
  const result = await toolNamed("fs_edit_lines").run(
    { path: "notes.txt", startLine: 2, endLine: 3, replacement: "one\ntwo\nthree\n" },
    contextFor(tmp.dir),
  );
  assert.equal(result.ok, true);
  assert.equal(readFileSync(join(tmp.dir, "notes.txt"), "utf8"), "alpha\none\ntwo\nthree\ndelta\n");
  assert.match(result.output, /^Edited notes\.txt: removed 2 lines, added 3 lines\. The file now has 5 lines\./m);
  const newHash = hashLines("alpha\none\ntwo\nthree\ndelta\n", 2, 4);
  assert.match(result.output, new RegExp(`New range hash \\(lines 2-4\\): ${newHash}`));
  assert.ok(result.checkpoint);
  assert.equal(result.checkpoint?.before, NOTES);
  assert.equal(result.checkpoint?.after, "alpha\none\ntwo\nthree\ndelta\n");
  assert.equal(result.artifact?.kind, "diff");
});

test("fs_edit_lines refuses a stale expectedHash and leaves the file unchanged", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), NOTES);
  await assert.rejects(
    toolNamed("fs_edit_lines").run(
      { path: "notes.txt", startLine: 2, endLine: 2, replacement: "BETA", expectedHash: "000000000000" },
      contextFor(tmp.dir),
    ),
    /The lines changed since you read them\. Read the file again before editing\./,
  );
  assert.equal(readFileSync(join(tmp.dir, "notes.txt"), "utf8"), NOTES);
});

test("fs_edit_lines refuses a bad range and leaves the file unchanged", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), NOTES);
  const tool = toolNamed("fs_edit_lines");
  const ctx = contextFor(tmp.dir);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 0, endLine: 1, replacement: "x" }, ctx), /Invalid range: startLine=0, endLine=1, lineCount=4/);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 2, endLine: 9, replacement: "x" }, ctx), /Invalid range: startLine=2, endLine=9, lineCount=4/);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 1.5, endLine: 2, replacement: "x" }, ctx), /startLine and endLine must be integers/);
  assert.equal(readFileSync(join(tmp.dir, "notes.txt"), "utf8"), NOTES);
});

test("fs_edit_lines refuses a missing file, a binary file and a file over 200 KB", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const tool = toolNamed("fs_edit_lines");
  const ctx = contextFor(tmp.dir);
  await assert.rejects(tool.run({ path: "gone.txt", startLine: 1, endLine: 1, replacement: "x" }, ctx), /File does not exist: gone\.txt/);
  writeFileSync(join(tmp.dir, "blob.dat"), Buffer.from("header\0more", "utf8"));
  await assert.rejects(tool.run({ path: "blob.dat", startLine: 1, endLine: 1, replacement: "x" }, ctx), /This is a binary file/);
  writeFileSync(join(tmp.dir, "big.txt"), Array.from({ length: 12_000 }, (_, i) => `row ${i} ${"q".repeat(20)}`).join("\n"));
  await assert.rejects(tool.run({ path: "big.txt", startLine: 1, endLine: 1, replacement: "x" }, ctx), /larger than 200 KB/);
});

test("fs_edit_lines refuses a protected path", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "secrets.json"), '{"token":"x"}\n');
  await assert.rejects(
    toolNamed("fs_edit_lines").run({ path: "secrets.json", startLine: 1, endLine: 1, replacement: "{}" }, contextFor(tmp.dir)),
    /Protected path: secrets\.json/,
  );
  assert.equal(readFileSync(join(tmp.dir, "secrets.json"), "utf8"), '{"token":"x"}\n');
});

test("fs_edit_lines runs node --check on a .mjs edit and reports the syntax error", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "calc.mjs"), "export const total = 1;\n");
  const result = await toolNamed("fs_edit_lines").run(
    { path: "calc.mjs", startLine: 1, endLine: 1, replacement: "export const total = ;" },
    contextFor(tmp.dir),
  );
  assert.equal(result.ok, true, "the edit itself still succeeds");
  assert.equal(readFileSync(join(tmp.dir, "calc.mjs"), "utf8"), "export const total = ;\n", "a failed check does not undo the edit");
  assert.match(result.output, /CHECK FAILED:/);
  assert.match(result.output, /SyntaxError/);
  assert.doesNotMatch(result.output, /Check passed\./);
});

test("fs_edit_lines reports Check passed for a fine .mjs edit", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "calc.mjs"), "export const total = 1;\n");
  const result = await toolNamed("fs_edit_lines").run(
    { path: "calc.mjs", startLine: 1, endLine: 1, replacement: "export const total = 2;" },
    contextFor(tmp.dir),
  );
  assert.equal(result.ok, true);
  assert.match(result.output, /Check passed\./);
  assert.doesNotMatch(result.output, /CHECK FAILED/);
});

test("fs_edit_lines says there is no checker for a .ts file when the workspace has no tsc", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "calc.ts"), "export const total: number = 1;\n");
  const result = await toolNamed("fs_edit_lines").run(
    { path: "calc.ts", startLine: 1, endLine: 1, replacement: "export const total: number = 2;" },
    contextFor(tmp.dir),
  );
  assert.equal(result.ok, true);
  assert.match(result.output, /no checker for this file type/);
});

test("fs_edit_lines says there is no checker for a text file", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), NOTES);
  const result = await toolNamed("fs_edit_lines").run(
    { path: "notes.txt", startLine: 1, endLine: 1, replacement: "ALPHA" },
    contextFor(tmp.dir),
  );
  assert.match(result.output, /no checker for this file type/);
});

test("fs_read_range ends with a Range hash line that fs_edit_lines accepts as expectedHash", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), NOTES);
  const ctx = contextFor(tmp.dir);
  const read = await toolNamed("fs_read_range").run({ path: "notes.txt", startLine: 2, endLine: 3 }, ctx);
  const lines = read.output.split("\n");
  const last = lines[lines.length - 1];
  const match = /^Range hash: ([0-9a-f]{12})$/.exec(last);
  assert.ok(match, `last line is the range hash, got: ${last}`);
  assert.equal(match?.[1], hashLines(NOTES, 2, 3));
  assert.match(lines[lines.length - 2], /^\[notes\.txt: lines 2-3 of \d+\]$/);
  const edited = await toolNamed("fs_edit_lines").run(
    { path: "notes.txt", startLine: 2, endLine: 3, replacement: "BETA\nGAMMA", expectedHash: match?.[1] },
    ctx,
  );
  assert.equal(edited.ok, true);
  assert.equal(readFileSync(join(tmp.dir, "notes.txt"), "utf8"), "alpha\nBETA\nGAMMA\ndelta\n");
});

test("fs_edit_lines has the same policy verdict as fs_patch in every access mode", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "calc.mjs"), "export const total = 1;\n");
  const ctx = contextFor(tmp.dir);
  const patchAction = toolNamed("fs_patch").action({ path: "calc.mjs", oldString: "total = 1", newString: "total = 2" }, ctx);
  const editAction = toolNamed("fs_edit_lines").action({ path: "calc.mjs", startLine: 1, endLine: 1, replacement: "export const total = 2;" }, ctx);
  assert.equal(editAction.kind, "write");
  assert.equal(editAction.reversible, true);
  assert.equal(editAction.risk, patchAction.risk);
  for (const access of ["ask", "auto", "full"] as const) {
    const policy: PolicyContext = {
      workspace: ctx.workspace,
      sessionId: "s",
      runId: "r",
      mode: "build",
      access,
      privateMode: false,
      sandboxProven: true,
      autonomous: false,
      grants: [],
    };
    assert.deepEqual(evaluateAction(editAction, policy).verdict, evaluateAction(patchAction, policy).verdict, `access ${access}`);
  }
  const askPolicy: PolicyContext = { workspace: ctx.workspace, sessionId: "s", runId: "r", mode: "build", access: "ask", privateMode: false, sandboxProven: true, autonomous: false, grants: [] };
  assert.equal(evaluateAction(editAction, askPolicy).verdict, "ask");
});

// Run-level tests use a scripted local model, the same way run-loop.test.ts does.
type ScriptedChunk = Record<string, unknown>;

function toolReply(calls: Array<{ name: string; arguments: Record<string, unknown> }>): ScriptedChunk[] {
  return [
    { message: { content: "", tool_calls: calls.map((call) => ({ function: call })) }, done: false },
    { done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 1 },
  ];
}

function textReply(text: string): ScriptedChunk[] {
  return [
    { message: { content: text }, done: false },
    { done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 1 },
  ];
}

// Each /api/chat request gets the next scripted reply; the last reply repeats.
function startScriptedOllama(replies: ScriptedChunk[][]): Promise<{ url: string; close: () => Promise<void> }> {
  let requests = 0;
  const server = createFakeServer(async (req, res) => {
    if (req.method === "GET" && req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    const parts: Buffer[] = [];
    for await (const chunk of req) parts.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    const body = JSON.parse(Buffer.concat(parts).toString("utf8")) as { stream?: boolean };
    const script = replies[Math.min(requests, replies.length - 1)];
    requests += 1;
    // One connection per reply, so no later request can reuse a socket the server is finished with.
    res.setHeader("connection", "close");
    if (body.stream === false) {
      // Non-streaming callers get one JSON object with the whole reply, as in run-loop.test.ts.
      const messages = script.map((chunk) => (chunk.message ?? {}) as { content?: string; tool_calls?: unknown[] });
      const message = {
        role: "assistant",
        content: messages.map((part) => part.content ?? "").join(""),
        tool_calls: messages.flatMap((part) => part.tool_calls ?? []),
      };
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ message, done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 1 }));
      return;
    }
    res.writeHead(200, { "content-type": "application/x-ndjson" });
    res.end(script.map((chunk) => `${JSON.stringify(chunk)}\n`).join(""));
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        close: () => {
          server.closeAllConnections?.();
          return new Promise<void>((done) => server.close(() => done()));
        },
      });
    });
  });
}

async function scriptedBuild(t: { after: (fn: () => unknown) => void }, replies: ScriptedChunk[][], content: string) {
  const fake = await startScriptedOllama(replies);
  const dir = tempDir();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    dir.cleanup();
    await fake.close();
  });
  writeFileSync(join(dir.dir, "calc.mjs"), content);
  await env.service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: fake.url, localContextWindow: 4096, localTimeoutMs: 30_000 });
  const workspace = env.service.sessions.addWorkspace({ path: dir.dir });
  const session = env.service.sessions.createSession(workspace.id);
  return { env, session, dir: dir.dir };
}

const EDIT = { name: "fs_edit_lines", arguments: { path: "calc.mjs", startLine: 1, endLine: 1, replacement: "export const total = 2;" } };

test("fs_edit_lines needs approval in ask mode and a denied edit leaves the file unchanged", async (t) => {
  const { env, session, dir } = await scriptedBuild(t, [toolReply([EDIT]), textReply("Done.")], "export const total = 1;\n");
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Change the total", mode: "build", access: "ask", route: "private" },
    { approve: async () => "deny" },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const events = env.service.store.listEvents(session.id);
  assert.ok(
    events.some((e) => e.type === "approval.requested" && (e.data.action as { tool?: string } | undefined)?.tool === "fs_edit_lines"),
    "fs_edit_lines asked for approval",
  );
  assert.ok(events.some((e) => e.type === "tool.finished" && e.data.name === "fs_edit_lines" && e.data.code === "not_approved"));
  assert.equal(readFileSync(join(dir, "calc.mjs"), "utf8"), "export const total = 1;\n");
});

test("an approved fs_edit_lines edit is checkpointed and the run can be reverted", async (t) => {
  const { env, session, dir } = await scriptedBuild(t, [toolReply([EDIT]), textReply("Done.")], "export const total = 1;\n");
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Change the total", mode: "build", access: "ask", route: "private" },
    { approve: async () => "once" },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(readFileSync(join(dir, "calc.mjs"), "utf8"), "export const total = 2;\n");
  const checkpoints = env.service.store.listRunCheckpoints(handle.runId);
  assert.equal(checkpoints.length, 1);
  assert.equal(checkpoints[0].path, "calc.mjs");
  const reverted = env.service.runControl.revertRun(handle.runId);
  assert.equal(reverted.restored, 1);
  assert.equal(readFileSync(join(dir, "calc.mjs"), "utf8"), "export const total = 1;\n");
});
