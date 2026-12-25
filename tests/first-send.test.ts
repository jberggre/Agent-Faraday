import test from "node:test";
import assert from "node:assert/strict";
import { sendFirstMessage } from "../apps/web/src/firstSend.ts";

test("a successful first send keeps the new session and never discards it", async () => {
  const discarded: string[] = [];
  const result = await sendFirstMessage({
    create: async () => ({ id: "ses_1" }),
    post: async () => ({ id: "run_1" }),
    discard: async (id) => {
      discarded.push(id);
    },
  });
  assert.deepEqual(result, { ok: true, id: "ses_1" });
  assert.deepEqual(discarded, []);
});

test("a failed post discards the session it just created and reports the original error", async () => {
  const discarded: string[] = [];
  const result = await sendFirstMessage({
    create: async () => ({ id: "ses_2" }),
    post: async () => {
      throw new Error("A model benchmark is running. Wait for it to finish.");
    },
    discard: async (id) => {
      discarded.push(id);
    },
  });
  assert.deepEqual(result, { ok: false, error: "A model benchmark is running. Wait for it to finish." });
  assert.deepEqual(discarded, ["ses_2"]);
});

test("a failed discard does not hide the original send error", async () => {
  const result = await sendFirstMessage({
    create: async () => ({ id: "ses_3" }),
    post: async () => {
      throw new Error("Type a request first.");
    },
    discard: async () => {
      throw new Error("Request failed (409)");
    },
  });
  assert.deepEqual(result, { ok: false, error: "Type a request first." });
});

test("a failed create reports the error and discards nothing", async () => {
  let posted = false;
  let discarded = false;
  const result = await sendFirstMessage({
    create: async () => {
      throw new Error("Workspace not found.");
    },
    post: async () => {
      posted = true;
    },
    discard: async () => {
      discarded = true;
    },
  });
  assert.deepEqual(result, { ok: false, error: "Workspace not found." });
  assert.equal(posted, false);
  assert.equal(discarded, false);
});
