// A deleted memory leaves no copy of its words in the records.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService } from "./helpers.ts";

test("deleting a memory also takes its words out of the records", async () => {
  const made = await makeService();
  try {
    const fact = made.service.memory.addFact({ text: "Dentist is Dr. Zebra-5521" });
    // Records written by an earlier version hold the words.
    made.service.store.appendAudit("memory.add", `Saved a personal fact: ${fact.text}`, { data: { factId: fact.id } });
    assert.equal(made.service.deleteFact(fact.id), true);
    const records = JSON.stringify(made.service.store.db.prepare("SELECT * FROM audit").all());
    assert.equal(records.includes("Zebra-5521"), false);
  } finally {
    made.cleanup();
  }
});
