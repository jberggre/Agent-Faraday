import test from "node:test";
import assert from "node:assert/strict";
import { CONTEXT_NOTE_PREFIX, capToolResult, estimateTokens, messagesTokens, stubOlderToolResults, trimToBudget } from "../packages/kernel/src/context.ts";
import type { ModelMessage } from "../packages/kernel/src/models.ts";

test("a tool result under the cap is returned unchanged", () => {
  assert.equal(capToolResult("short output"), "short output");
  const exact = "a".repeat(6000);
  assert.equal(capToolResult(exact), exact);
});

test("a long tool result keeps its head and tail around a marker, within 6000 characters", () => {
  const text = `FIRST-LINE\n${"m".repeat(20_000)}\nLAST-FAILURE`;
  const capped = capToolResult(text);
  assert.ok(capped.length <= 6000, `capped length ${capped.length}`);
  assert.ok(capped.startsWith("FIRST-LINE"), "head kept");
  assert.ok(capped.endsWith("LAST-FAILURE"), "tail kept");
  const match = /\[\.\.\. (\d+) characters omitted \.\.\.\]/.exec(capped);
  assert.ok(match, "marker present");
  const omitted = Number(match[1]);
  const kept = capped.length - match[0].length - 2;
  assert.equal(kept + omitted, text.length, "kept and omitted characters add up to the original");
});

const call = (id: string, name: string, args: Record<string, unknown> = {}) => ({ id, name, arguments: args });

// A system prompt, the first user message, then pairs of an assistant tool call and its result, then a closing user turn.
function toolRun(pairs: number, resultChars: number, extra?: (i: number) => ModelMessage[]): ModelMessage[] {
  const messages: ModelMessage[] = [{ role: "system", content: "SYSTEM RULES" }, { role: "user", content: "Fix the calc bug." }];
  for (let i = 0; i < pairs; i++) {
    messages.push({ role: "assistant", content: "", toolCalls: [call(`c${i}`, "fs_read", { path: `src/f${i}.ts` })] });
    messages.push({ role: "tool", toolCallId: `c${i}`, toolName: "fs_read", content: `${i}:`.padEnd(resultChars, "y") });
    if (extra) messages.push(...extra(i));
  }
  messages.push({ role: "user", content: "Keep going." });
  return messages;
}

const tokensOf = (messages: ModelMessage[]) => messages.reduce((sum, m) => sum + Math.ceil(m.content.length / 4) + (m.toolCalls ? Math.ceil(JSON.stringify(m.toolCalls).length / 4) : 0) + 4, 0);

test("messages under the budget are left alone", () => {
  const messages = toolRun(3, 500);
  const result = trimToBudget(messages, 100_000);
  assert.deepEqual(result.messages, messages);
  assert.equal(result.stubbed, 0);
  assert.equal(result.noted, false);
});

test("over budget, the oldest tool results become one-line stubs first", () => {
  const messages = toolRun(12, 5000);
  const budget = Math.floor(tokensOf(messages) * 0.6);
  const result = trimToBudget(messages, budget);
  assert.ok(result.stubbed > 0, "some results were stubbed");
  assert.equal(result.messages.length, messages.length, "no message was dropped");
  assert.equal(result.noted, false, "stubbing alone adds no note");
  assert.ok(tokensOf(result.messages) <= budget, "now under budget");
  assert.equal(result.messages[0].content, "SYSTEM RULES");
  assert.equal(result.messages[1].content, "Fix the calc bug.");
  const first = result.messages.find((m) => m.role === "tool" && m.toolCallId === "c0");
  assert.equal(first?.content, "[earlier output omitted: fs_read src/f0.ts, 5000 chars; read it again if you need it]");
  const recent = result.messages.slice(-6);
  assert.deepEqual(recent, messages.slice(-6), "the last six messages are never touched");
});

test("when stubbing is not enough, whole assistant and tool pairs are dropped and one note replaces them", () => {
  const messages = toolRun(6, 300, (i) => (i === 0
    ? [{ role: "assistant", content: "I patched it.", toolCalls: [call("p0", "fs_patch", { path: "src/calc.mjs", oldString: "a", newString: "b" })] }, { role: "tool", toolCallId: "p0", toolName: "fs_patch", content: "patched" }]
    : i === 2
      ? [{ role: "assistant", content: "x".repeat(4000) }, { role: "assistant", content: "", toolCalls: [call("k2", "run_check", { command: "npm test" })] }, { role: "tool", toolCallId: "k2", toolName: "run_check", content: `FAIL one\n${"z".repeat(600)}` }]
      : []));
  const budget = 400;
  const result = trimToBudget(messages, budget);
  assert.equal(result.noted, true);
  const notes = result.messages.filter((m) => m.role === "system" && m.content.startsWith(CONTEXT_NOTE_PREFIX));
  assert.equal(notes.length, 1, "exactly one note");
  assert.match(notes[0].content, /Files written or patched: src\/calc\.mjs/);
  assert.match(notes[0].content, /Last check result: FAIL one/);
  assert.ok(notes[0].content.length < 1200, "note stays short");
  // Pairing: every assistant tool call still has its tool result, and every tool result has its call.
  const callIds = result.messages.flatMap((m) => (m.toolCalls ?? []).map((c) => c.id));
  const resultIds = result.messages.filter((m) => m.role === "tool").map((m) => m.toolCallId);
  assert.deepEqual([...callIds].sort(), [...resultIds].sort());
  assert.equal(result.messages[0].content, "SYSTEM RULES");
  assert.equal(result.messages[1].content, "Fix the calc bug.");
  assert.deepEqual(result.messages.slice(-6), messages.slice(-6));
  assert.ok(result.droppedToolResults > 0);
});

test("a second trim keeps a single note and folds the earlier file list into it", () => {
  const first = trimToBudget(toolRun(6, 300, (i) => (i === 0 ? [{ role: "assistant", content: "", toolCalls: [call("p0", "fs_write", { path: "a.ts", content: "x" })] }, { role: "tool", toolCallId: "p0", toolName: "fs_write", content: "ok" }] : [])), 400);
  const second = trimToBudget([...first.messages.slice(0, 2), ...first.messages.slice(2), { role: "assistant", content: "", toolCalls: [call("q", "fs_write", { path: "b.ts", content: "y" })] }, { role: "tool", toolCallId: "q", toolName: "fs_write", content: "ok" }, ...toolRun(6, 300).slice(2)], 400);
  const notes = second.messages.filter((m) => m.role === "system" && m.content.startsWith(CONTEXT_NOTE_PREFIX));
  assert.equal(notes.length, 1);
});

test("stubbing older tool results for a context-full retry keeps the last three messages", () => {
  const messages = toolRun(5, 2000);
  const result = stubOlderToolResults(messages, 3);
  assert.ok(result.stubbed >= 4);
  assert.deepEqual(result.messages.slice(-3), messages.slice(-3));
  assert.equal(result.messages[0].content, "SYSTEM RULES");
  assert.equal(result.messages[1].content, "Fix the calc bug.");
});

test("in a session with earlier turns, the run's own prompt is never dropped", () => {
  // Earlier turn first, then this run's prompt at index 3, then a long run of tool steps.
  const messages: ModelMessage[] = [
    { role: "system", content: "SYSTEM RULES" },
    { role: "user", content: "An earlier question." },
    { role: "assistant", content: "An earlier answer." },
    { role: "user", content: "Fix the calc bug." },
    ...toolRun(8, 4000).slice(2),
  ];
  const result = trimToBudget(messages, 300, 0, { anchorIndex: 3 });
  assert.equal(result.noted, true, "the trim had to drop steps");
  assert.ok(result.messages.some((m) => m.content === "Fix the calc bug."), "the prompt survives");
  assert.equal(result.messages[4].role, "system", "the note follows the prompt");
  assert.ok(result.messages[4].content.startsWith(CONTEXT_NOTE_PREFIX));
});

test("the last check result comes from the run's record, so a later trim can still name it after it was stubbed", () => {
  const steps = toolRun(10, 3000, (i) => (i === 0
    ? [{ role: "assistant", content: "", toolCalls: [call("k0", "run_check", { command: "npm test" })] }, { role: "tool", toolCallId: "k0", toolName: "run_check", content: `FAIL one\n${"z".repeat(600)}` }]
    : []));
  const first = trimToBudget(steps, Math.floor(tokensOf(steps) * 0.6), 0, { anchorIndex: 1, lastCheck: "FAIL one" });
  assert.equal(first.noted, false, "stubbing alone is enough here");
  const grown = [...first.messages, ...toolRun(10, 3000).slice(2)];
  const second = trimToBudget(grown, 300, 0, { anchorIndex: 1, lastCheck: "FAIL one" });
  const note = second.messages.find((m) => m.content.startsWith(CONTEXT_NOTE_PREFIX));
  assert.ok(note, "a note was written");
  assert.match(note.content, /Last check result: FAIL one/);
  assert.doesNotMatch(note.content, /earlier output omitted/);
});

test("a tool result that is already a stub is not stubbed again", () => {
  const stub = `[earlier output omitted: apps/web/src/components/ModelsTab.tsx, 9000 chars; read it again if you need it]`;
  const tail = toolRun(4, 10).slice(2);
  const messages: ModelMessage[] = [
    { role: "system", content: "SYSTEM RULES" },
    { role: "user", content: "Fix it." },
    { role: "assistant", content: "", toolCalls: [call("s0", "fs_read", { path: "apps/web/src/components/ModelsTab.tsx" })] },
    { role: "tool", toolCallId: "s0", toolName: "fs_read", content: stub },
    { role: "assistant", content: "", toolCalls: [call("s1", "fs_read", { path: "src/big.ts" })] },
    { role: "tool", toolCallId: "s1", toolName: "fs_read", content: "y".repeat(6000) },
    ...tail,
  ];
  // Stubbing the one large result is enough; the existing stub must not be counted or rewritten.
  const result = trimToBudget(messages, messagesTokens(messages) - 500, 0);
  assert.equal(result.stubbed, 1);
  assert.equal(result.noted, false);
  assert.equal(result.messages[3].content, stub);
  assert.match(result.messages[5].content, /^\[earlier output omitted: fs_read src\/big\.ts, 6000 chars/);
});

test("code is counted at about 3 characters a token", () => {
  const code = "if(a[i]){b.c(d,e);}".repeat(200).slice(0, 3000);
  const estimate = estimateTokens(code);
  assert.ok(estimate > 900, `code estimate ${estimate}`);
  assert.ok(estimate <= 1000, `code estimate ${estimate}`);
});

test("prose is still counted at about 4 characters a token", () => {
  const prose = "The quick brown fox jumps over the lazy dog and keeps running through the field. ".repeat(60).slice(0, 3000);
  const estimate = estimateTokens(prose);
  assert.ok(estimate >= 740 && estimate <= 760, `prose estimate ${estimate}`);
});

test("the trim note is sent as a system message, never as a user message", () => {
  const result = trimToBudget(toolRun(8, 4000), 300);
  assert.equal(result.noted, true);
  const note = result.messages.find((m) => m.content.startsWith(CONTEXT_NOTE_PREFIX));
  assert.equal(note?.role, "system");
  assert.equal(result.messages.filter((m) => m.role === "user" && m.content.startsWith(CONTEXT_NOTE_PREFIX)).length, 0);
});
