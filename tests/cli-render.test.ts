import test from "node:test";
import assert from "node:assert/strict";
import { renderConsole } from "../apps/cli/src/tui/render.ts";
import type { ConsoleRenderState } from "../apps/cli/src/tui/render.ts";
import { visibleWidth } from "../apps/cli/src/tui/theme.ts";
import { parseKeys } from "../apps/cli/src/tui/input.ts";

function baseState(overrides: Partial<ConsoleRenderState> = {}): ConsoleRenderState {
  return {
    width: 80,
    height: 24,
    depth: "plain",
    reducedMotion: true,
    time: 0,
    mood: "idle",
    sessionId: "sess_1234567890",
    sessionTitle: "New session",
    workspaceName: "calc-demo",
    mode: "build",
    access: "ask",
    route: "auto",
    model: "demo",
    busy: false,
    liveText: "",
    items: [],
    composer: "",
    overlay: null,
    ...overrides,
  };
}

test("console renderer fits 80x24 and shows the old chat layout", () => {
  const lines = renderConsole(baseState());
  assert.equal(lines.length, 24);
  for (const line of lines) assert.ok(visibleWidth(line) <= 80, `line too wide: ${visibleWidth(line)}`);
  const text = lines.join("\n");
  assert.match(text, /\/\/ CHAT\s+session 34567890/);
  assert.match(text, /\[BUILD\] \[ASK\] auto · demo/);
  assert.match(text, /Ask Faraday to build, plan or review\./);
  assert.match(text, /╭─+╮/);
  assert.match(text, /Ctrl\+B nav/);
  assert.ok(!text.includes("\x1b["), "plain depth must not emit ANSI colour");
});

test("console renderer hides the wordmark below 73 columns and keeps 80x24 usable", () => {
  const wide = renderConsole(baseState({ width: 80 })).join("\n");
  const narrow = renderConsole(baseState({ width: 72 })).join("\n");
  assert.ok(wide.includes("| __|") && wide.includes("/_\\"), "wide topbar should contain the four-line wordmark");
  assert.ok(!narrow.includes("| __|") && !narrow.includes("/_\\"), "narrow topbar should use the compact brand");
  assert.match(narrow, /FARADAY/);
  const tiny = renderConsole(baseState({ width: 40, height: 12 }));
  assert.equal(tiny.length, 12);
  for (const line of tiny) assert.ok(visibleWidth(line) <= 40);
});

test("console renderer shows transcript, tool cards, live text and overlays", () => {
  const state = baseState({
    items: [
      { id: "1", role: "you", text: "Fix the failing test" },
      { id: "2", role: "tool", name: "fs_write", text: "src/calc.mjs", meta: "write file", status: "ok" },
      { id: "3", role: "faraday", text: "The test passes now." },
    ],
    busy: true,
    liveText: "Checking the result",
  });
  const text = renderConsole(state).join("\n");
  assert.match(text, /YOU/);
  assert.match(text, /FARADAY/);
  assert.match(text, /\[tool\] fs_write · write file/);
  assert.match(text, /Checking the result/);
  const approval = renderConsole(
    baseState({
      overlay: {
        kind: "approval",
        title: "Approval needed",
        approval: {
          id: "appr_1",
          sessionId: "sess_1234567890",
          runId: "run_1",
          action: {
            tool: "fs_write",
            kind: "write",
            summary: "Write src/calc.mjs",
            preview: { kind: "diff", body: "- return a - b;\n+ return a + b;" },
            effects: { files: ["src/calc.mjs"] },
            dataClasses: ["workspace"],
            reversible: true,
            risk: "low",
            ownerAct: false,
          },
          status: "pending",
          createdAt: 1,
          expiresAt: 3601,
        },
        footer: "y once · s session · p project · n deny",
      },
    }),
  ).join("\n");
  assert.match(approval, /\[approval\] Write src\/calc\.mjs/);
  assert.match(approval, /\[y\] allow once/);
  const question = renderConsole(
    baseState({
      overlay: {
        kind: "question",
        title: "Question from Faraday",
        question: { id: "q_1", sessionId: "sess_1234567890", runId: "run_1", question: "Which file?", options: ["a", "b"], status: "pending", createdAt: 1 },
        input: "a",
      },
    }),
  ).join("\n");
  assert.match(question, /Which file\?/);
  assert.match(question, /Answer: a/);
});

test("key parser handles raw text, control keys and escape sequences", () => {
  assert.deepEqual(parseKeys("a"), [{ name: "text", text: "a" }]);
  assert.deepEqual(parseKeys("\x02"), [{ name: "ctrl+b" }]);
  assert.deepEqual(parseKeys("\x1b[A"), [{ name: "up" }]);
  assert.deepEqual(parseKeys("\x1b[Z"), [{ name: "shift+tab" }]);
  assert.deepEqual(parseKeys("\r"), [{ name: "enter" }]);
  assert.deepEqual(parseKeys("\x7f"), [{ name: "backspace" }]);
});


test("console renderer draws the chosen V1 face", () => {
  assert.ok(renderConsole(baseState()).join("\n").includes(".' (O) '."));
  assert.ok(renderConsole(baseState({ face: "sparky" })).join("\n").includes("(„• ֊ •„)੭"));
  assert.ok(renderConsole(baseState({ face: "vesper" })).join("\n").includes("(O,O)"));
});

test("faces animate, and hold still under reduced motion", () => {
  const at = (time: number, reducedMotion: boolean) => renderConsole(baseState({ time, reducedMotion })).join("\n");
  assert.ok(at(3.5, false).includes(".'(O)  '."));
  assert.ok(!at(3.5, true).includes(".'(O)  '."));
});
