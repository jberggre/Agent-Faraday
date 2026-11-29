import test from "node:test";
import assert from "node:assert/strict";

import { renderChat } from "../views/chat.js";

function event(kind, data = {}, id = 1) {
  return { id, kind, run_id: "run-1", data };
}

function run(status, events, extra = {}) {
  return {
    run: {
      id: "run-1",
      status,
      prompt: "Answer this",
      budget: { minutes: 3, cap: 90, run_minutes: 2 },
      ...extra,
    },
    events,
  };
}

function chat(runData, transcript = []) {
  return renderChat({
    conversation: {
      session_id: "session-1",
      record: { title: "Test conversation", transcript },
    },
    run: runData,
    events: runData.events,
  });
}

test("a finished chat shows the transcript answer once and a compact run card", () => {
  const answer = "This is the answer.";
  const events = Array.from({ length: 16 }, (_, index) =>
    event("run.delta", { text: index === 0 ? answer : "" }, index + 1)
  );
  events.push(event("run.done", { status: "succeeded", text: answer }, 17));
  const html = chat(run("succeeded", events), [{ role: "assistant", content: answer }]);

  assert.equal((html.match(/This is the answer\./g) || []).length, 1);
  assert.doesNotMatch(html, /fw-event--run-delta/);
  assert.doesNotMatch(html, /<pre class="fw-code">/);
  assert.match(html, /Inspect run/);
});

test("an active run shows a single escaped live message", () => {
  const events = [
    event("run.delta", { text: "Hello " }, 1),
    event("run.delta", { text: "<img onerror=alert(1)>" }, 2),
    event("run.delta", { text: " world" }, 3),
  ];
  const html = chat(run("running", events));

  assert.equal((html.match(/class="[^"]*fw-live-message/g) || []).length, 1);
  assert.match(html, /Hello &lt;img onerror=alert\(1\)&gt; world/);
  assert.doesNotMatch(html, /<img onerror=/);
  assert.doesNotMatch(html, /fw-event--run-delta/);
});

test("a failed run without a transcript answer explains the failure", () => {
  const html = chat(
    run("failed", [event("run.failed", { reason: "model returned no text or tool call" })])
  );

  assert.match(html, /Faraday could not finish\. The model stopped without giving an answer\./);
});

test("a failed run displays escaped salvaged text when no transcript answer exists", () => {
  const html = chat(
    run("failed", [
      event("run.failed", {
        reason: "model returned no text or tool call",
        text: "<b>Salvaged answer</b>",
      }),
    ])
  );

  assert.match(html, /&lt;b&gt;Salvaged answer&lt;\/b&gt;/);
  assert.doesNotMatch(html, /<b>Salvaged answer<\/b>/);
});


test("the run card shows this run's minutes, never the day's running total", async () => {
  const { renderChat } = await import("../views/chat.js");
  const base = { run: { id: "r1", status: "succeeded", budget: { minutes: 11.73, cap: 90 } }, events: [], approvals: [] };
  const html = (budget) => renderChat({ record: { transcript: [{ role: "assistant", content: "hi" }] }, run: { ...base, run: { ...base.run, budget } }, events: [], approvals: [] });
  assert.doesNotMatch(html({ minutes: 11.73, cap: 90 }), /11\.73/);
  assert.match(html({ minutes: 11.73, cap: 90, run_minutes: 0.4 }), /0\.40 min/);
});
