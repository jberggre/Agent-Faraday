import test from "node:test";
import assert from "node:assert/strict";
import { scanConnectors } from "../packages/kernel/src/connect/detect.ts";

// Fake filesystem: a set of paths that exist, and a set that are executable.
function fakeFs(existing: string[], executable: string[]) {
  const calls: string[] = [];
  return {
    calls,
    deps: {
      pathDirs: ["/first", "/second"],
      exists(path: string) {
        calls.push(`exists ${path}`);
        return existing.includes(path);
      },
      isExecutable(path: string) {
        calls.push(`isExecutable ${path}`);
        return executable.includes(path);
      },
    },
  };
}

test("finds a binary that lives only in the second PATH dir", () => {
  const fs = fakeFs(["/second/claude"], ["/second/claude"]);
  const found = scanConnectors(fs.deps).find((d) => d.id === "claude");
  assert.deepEqual(found, { id: "claude", found: true, path: "/second/claude" });
});

test("skips a file that exists but is not executable", () => {
  const fs = fakeFs(["/first/claude"], []);
  const found = scanConnectors(fs.deps).find((d) => d.id === "claude");
  assert.equal(found?.found, false);
  assert.equal(found?.path, null);
});

test("prefers the first PATH dir when both have an executable", () => {
  const fs = fakeFs(["/first/agy", "/second/agy"], ["/first/agy", "/second/agy"]);
  const found = scanConnectors(fs.deps).find((d) => d.id === "agy");
  assert.equal(found?.path, "/first/agy");
});

test("never calls anything except exists and isExecutable", () => {
  const fs = fakeFs(["/first/claude"], ["/first/claude"]);
  scanConnectors(fs.deps);
  for (const call of fs.calls) {
    assert.match(call, /^(exists|isExecutable) /);
  }
});

test("freebuff is detected by file presence alone, without isExecutable", () => {
  const fs = fakeFs(["/second/freebuff"], []);
  const found = scanConnectors(fs.deps).find((d) => d.id === "freebuff");
  assert.deepEqual(found, { id: "freebuff", found: true, path: "/second/freebuff" });
  assert.equal(
    fs.calls.some((c) => c.startsWith("isExecutable") && c.endsWith("freebuff")),
    false,
  );
});

test("a missing binary is reported as not found with path null", () => {
  const fs = fakeFs([], []);
  const found = scanConnectors(fs.deps).find((d) => d.id === "opencode");
  assert.deepEqual(found, { id: "opencode", found: false, path: null });
});

test("returns one result per catalog entry that has a binary, with no duplicate ids", () => {
  const fs = fakeFs([], []);
  const ids = scanConnectors(fs.deps).map((d) => d.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ids.includes("claude"));
  assert.ok(ids.includes("freebuff"));
});
