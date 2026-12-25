// Pins the trim counts of the context-trim golden scenario with a fixed prompt size. The golden scenario's events
// hold only the normalised trim notes, so the exact counts live here: they must not move when a tool description or
// the system prompt changes. Sizes are those the scenario had: a 3256-character system prompt, a 632-token tool
// spec reserve, five 400-line reads (5956 characters each) and an 8192-token window (budget 75 percent of it).
import test from "node:test";
import assert from "node:assert/strict";
import { trimToBudget } from "../packages/kernel/src/context.ts";
import type { ModelMessage } from "../packages/kernel/src/models.ts";

const WINDOW = 8192;
const BUDGET = Math.floor(WINDOW * 0.75);
const RESERVED_TOKENS = 632;
const SYSTEM_PROMPT = "s".repeat(3256);
const READ_OUTPUT = "x".repeat(5956);

// Same id shape as the Ollama tool-call ids, so the JSON of the call has the same length.
function readExchange(index: number): ModelMessage[] {
  const id = `ollama_call_${index}_1797655518558`;
  return [
    { role: "assistant", content: "", toolCalls: [{ id, name: "fs_read", arguments: { path: `big${index}.txt` } }] },
    { role: "tool", content: READ_OUTPUT, toolCallId: id, toolName: "fs_read" },
  ];
}

test("with a fixed prompt size the trim counts are 1 then 3, as in the context-trim scenario", () => {
  let messages: ModelMessage[] = [
    { role: "system", content: SYSTEM_PROMPT },
    { role: "user", content: "Read the big files." },
  ];
  const counts: number[] = [];
  // Six model calls: five reads, then the final answer. Each call trims first, as the run loop does.
  for (let call = 0; call < 6; call++) {
    const trimmed = trimToBudget(messages, BUDGET, RESERVED_TOKENS, { anchorIndex: 1 });
    messages = trimmed.messages;
    if (trimmed.stubbed > 0 || trimmed.noted) counts.push(trimmed.stubbed + trimmed.droppedToolResults);
    if (call < 5) messages.push(...readExchange(call));
  }
  assert.deepEqual(counts, [1, 3]);
});
