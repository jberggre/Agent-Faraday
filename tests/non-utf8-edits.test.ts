// A file that is not UTF-8 would be damaged by reading it as text and writing it back,
// so the edit tools and undo leave it alone.

import assert from "node:assert/strict";
import test from "node:test";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createTools } from "../packages/kernel/src/tools.ts";
import type { ToolContext } from "../packages/kernel/src/tools.ts";
import { revertRun } from "../packages/kernel/src/runControl.ts";
import { revertLane } from "../packages/kernel/src/registry.ts";
import { tempDir } from "./helpers.ts";

const SAMPLES: Array<[string, Buffer]> = [
  ["latin1.txt", Buffer.from("caf\xe9 price\nsecond line\n", "latin1")],
  ["utf16.txt", Buffer.from("\ufeffcaf\xe9 price\nsecond line\n", "utf16le")],
  // Binary with no NUL byte and no known extension, so the binary check does not catch it.
  ["blob.dat", Buffer.concat([Buffer.from([0xff, 0xfe, 0x80, 0x81]), Buffer.from(" price\nsecond line\n")])],
];

function run(root: string, name: string, args: Record<string, unknown>) {
  const tool = createTools().find((candidate) => candidate.name === name);
  assert.ok(tool);
  const ctx: ToolContext = {
    workspace: { id: "w", name: "w", path: root, isGit: false, private: false, createdAt: 0 },
    sessionId: "s",
    runId: "r",
    privateMode: false,
    callbacks: {} as ToolContext["callbacks"],
  };
  return tool.run(args, ctx);
}

const EDITS: Array<[string, Record<string, unknown>]> = [
  ["fs_write", { content: "replaced\n" }],
  ["fs_patch", { oldString: "second", newString: "2nd" }],
  ["fs_edit_lines", { startLine: 2, endLine: 2, replacement: "2nd line" }],
];

for (const [tool, args] of EDITS) {
  for (const [file, bytes] of SAMPLES) {
    test(`${tool} leaves ${file} unchanged`, async (t) => {
      const tmp = tempDir();
      t.after(tmp.cleanup);
      writeFileSync(join(tmp.dir, file), bytes);
      // UTF-16 holds NUL bytes, so fs_edit_lines already refuses it as binary.
      await assert.rejects(run(tmp.dir, tool, { path: file, ...args }), /not valid UTF-8|binary file/);
      assert.deepEqual(readFileSync(join(tmp.dir, file)), bytes);
    });
  }
}

test("a UTF-8 file with a BOM and CRLF endings is edited and keeps its other bytes", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const full = join(tmp.dir, "bom.txt");
  const text = () => readFileSync(full);
  writeFileSync(full, "\ufeffcaf\u00e9\r\ntwo\r\nthree\r\n");
  await run(tmp.dir, "fs_patch", { path: "bom.txt", oldString: "two", newString: "2" });
  assert.deepEqual(text(), Buffer.from("\ufeffcaf\u00e9\r\n2\r\nthree\r\n"));
  await run(tmp.dir, "fs_edit_lines", { path: "bom.txt", startLine: 2, endLine: 2, replacement: "II" });
  assert.deepEqual(text(), Buffer.from("\ufeffcaf\u00e9\r\nII\r\nthree\r\n"));
  await run(tmp.dir, "fs_edit_lines", { path: "bom.txt", startLine: 1, endLine: 1, replacement: "one" });
  assert.deepEqual(text(), Buffer.from("\ufeffone\r\nII\r\nthree\r\n"));
  await run(tmp.dir, "fs_edit_lines", { path: "bom.txt", startLine: 1, endLine: 0, replacement: "zero" });
  assert.deepEqual(text(), Buffer.from("\ufeffzero\r\none\r\nII\r\nthree\r\n"));
  await run(tmp.dir, "fs_write", { path: "bom.txt", content: "\ufeffnew\r\n" });
  assert.deepEqual(text(), Buffer.from("\ufeffnew\r\n"));
});

// Undo with only the parts of the context it uses.
function undo(root: string, kind: "run" | "lane", existed: boolean, force: boolean) {
  const checkpoint = { id: "c", path: "f.txt", existed, before: existed ? "old\n" : null, after: "new\n" };
  const ctx = {
    store: {
      getRun: () => ({ sessionId: "s", workspaceId: "w" }),
      getLane: () => ({ id: "r", workspaceId: "w" }),
      getWorkspace: () => ({ id: "w", path: root }),
      listRunCheckpoints: () => [checkpoint],
      markCheckpointReverted() {},
    },
    emitEvent() {},
    audit() {},
  } as never;
  return kind === "run" ? revertRun(ctx, "r", { force }) : revertLane(ctx, "r", { force });
}

for (const kind of ["run", "lane"] as const) {
  for (const existed of [true, false]) {
    test(`forced ${kind} undo of a ${existed ? "changed" : "created"} file leaves non-UTF-8 content alone`, (t) => {
      const tmp = tempDir();
      t.after(tmp.cleanup);
      const full = join(tmp.dir, "f.txt");
      writeFileSync(full, SAMPLES[0][1]);
      const result = undo(tmp.dir, kind, existed, true);
      assert.equal(result.restored, 0);
      assert.match(result.skipped.join(" "), /left unchanged.*not valid UTF-8/);
      assert.ok(existsSync(full));
      assert.deepEqual(readFileSync(full), SAMPLES[0][1]);
    });
  }
}
