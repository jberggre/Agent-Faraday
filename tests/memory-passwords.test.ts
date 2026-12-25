// A password asked to be remembered is refused however it is put.
import test from "node:test";
import assert from "node:assert/strict";
import { makeService } from "./helpers.ts";

const WORDINGS = [
  "my wifi password is Tr0ub4dor&3",
  "my bank PIN is 4821",
  "the router passcode is 99812345",
  "pwd: hunter2hunter2",
  "my passwords are hunter2hunter2 and swordfish99",
  "the wifi pw is hunter2hunter2",
  `the maps key is AIza${"B".repeat(35)}`,
  "database postgres://bob:hunter2hunter2@db/app",
];

test("passwords are not kept, with privacy checks on or off", async () => {
  const made = await makeService();
  try {
    for (const checks of [true, false]) {
      made.service.config.updatePrivacy({ checks });
      for (const text of WORDINGS) assert.throws(() => made.service.memory.addFact({ text }), /not saved/, `checks ${checks}: ${text}`);
    }
    for (const text of ["I like my coffee black", "The office printer is on the second floor", "Pin the release notes to the top"]) made.service.memory.addFact({ text });
  } finally {
    made.cleanup();
  }
});
