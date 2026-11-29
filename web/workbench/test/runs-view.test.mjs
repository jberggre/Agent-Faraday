import test from "node:test";
import assert from "node:assert/strict";

import { renderRuns } from "../views/runs.js";

test("the run timeline merges streamed chunks and avoids repeating identical final text", () => {
  const answer = "The complete answer.";
  const events = Array.from({ length: 16 }, (_, index) => ({
    id: index + 1,
    kind: "run.delta",
    data: { text: index === 0 ? answer : "" },
  }));
  events.push({
    id: 17,
    kind: "run.done",
    data: { status: "succeeded", text: answer },
  });

  const html = renderRuns({
    run: { id: "run-1", status: "succeeded" },
    events,
  });

  assert.equal((html.match(/fw-event--run-delta/g) || []).length, 1);
  assert.equal((html.match(/The complete answer\./g) || []).length, 1);
  assert.doesNotMatch(html, /<pre class="fw-code">/);
});

