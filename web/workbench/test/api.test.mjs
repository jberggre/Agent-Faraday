import test from "node:test";
import assert from "node:assert/strict";

import { ApiError, WorkbenchApi, encodeQuery } from "../api.js";

function response(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

test("encodes query values without dropping zero or duplicates", () => {
  assert.equal(encodeQuery({ q: "hello world", limit: 0, tag: ["a", "b"] }), "q=hello+world&limit=0&tag=a&tag=b");
  const api = new WorkbenchApi({ fetchImpl: async () => response({ ok: true }) });
  assert.equal(api.url("/workbench/conversations", { q: "x y" }), "/admin/api/faraday/workbench/conversations?q=x+y");
});

test("maps an ok:false payload to a visible ApiError", async () => {
  const api = new WorkbenchApi({
    fetchImpl: async () => response({ ok: false, error: { code: "invalid_workspace", message: "workspace is required" } }, 400),
  });
  await assert.rejects(api.get("/workbench/bootstrap"), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 400);
    assert.equal(error.code, "invalid_workspace");
    assert.match(error.message, /workspace is required/);
    return true;
  });
});

test("aborts a request that exceeds its timeout", async () => {
  const api = new WorkbenchApi({
    timeoutMs: 20,
    fetchImpl: (_url, options) =>
      new Promise((_resolve, reject) => {
        options.signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      }),
  });
  await assert.rejects(api.get("/workbench/bootstrap"), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.code, "timeout");
    return true;
  });
});

test("does not retry a mutation automatically", async () => {
  let calls = 0;
  const api = new WorkbenchApi({
    fetchImpl: async () => {
      calls += 1;
      return response({ ok: false, error: "denied" }, 409);
    },
  });
  await assert.rejects(api.post("/workbench/runs", { prompt: "x" }));
  assert.equal(calls, 1);
});
