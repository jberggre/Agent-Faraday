import test from "node:test";
import assert from "node:assert/strict";
import { NEBULA_RAMP, NEBULA_STAR_GLYPHS, Nebula, nebulaFrame, normalizeNebulaMood, renderNebula, renderNebulaLines } from "../packages/nebula/src/index.ts";

test("nebula frames have the requested shape, palette glyphs and deterministic output", () => {
  const a = nebulaFrame({ width: 20, height: 8, time: 1.25, mood: "thinking" });
  const b = nebulaFrame({ width: 20, height: 8, time: 1.25, mood: "thinking" });
  assert.equal(a.width, 20);
  assert.equal(a.height, 8);
  assert.equal(a.cells.length, 8);
  for (const row of a.cells) {
    assert.equal(row.length, 20);
    for (const cell of row) {
      assert.ok(NEBULA_RAMP.includes(cell.glyph) || (NEBULA_STAR_GLYPHS as readonly string[]).includes(cell.glyph), `unexpected glyph ${JSON.stringify(cell.glyph)}`);
      assert.equal(cell.rgb.length, 3);
      for (const channel of cell.rgb) assert.ok(channel >= 0 && channel <= 255);
    }
  }
  assert.deepEqual(a, b);
  const later = nebulaFrame({ width: 20, height: 8, time: 2.5, mood: "thinking" });
  assert.notDeepEqual(a.cells, later.cells);
});

test("nebula moods and reduced motion are deterministic still frames", () => {
  for (const mood of ["idle", "listening", "thinking", "coding", "speaking", "verifying", "sleeping", "alert"] as const) {
    const frame = nebulaFrame({ width: 16, height: 6, time: 4, mood, reducedMotion: true });
    const still = nebulaFrame({ width: 16, height: 6, time: 0, mood });
    assert.equal(frame.mood, mood);
    assert.deepEqual(frame.cells, still.cells);
  }
  assert.equal(normalizeNebulaMood("working"), "thinking");
  assert.equal(normalizeNebulaMood("waiting"), "listening");
  assert.equal(normalizeNebulaMood("unknown"), "idle");
  const nebula = new Nebula({ width: 12, height: 4, mood: "coding" });
  nebula.setMood("alert");
  assert.equal(nebula.frame().mood, "alert");
});

test("nebula renderer supports truecolor, 256, 16 and plain output", () => {
  const frame = nebulaFrame({ width: 16, height: 6, time: 0.5, mood: "idle" });
  const plain = renderNebulaLines(frame, { colorDepth: "plain" });
  assert.equal(plain.length, 6);
  assert.ok(plain.every((line) => !line.includes("\x1b[") && line.length === 16));
  const truecolor = renderNebulaLines(frame, { colorDepth: "truecolor" }).join("\n");
  assert.match(truecolor, /\x1b\[38;2;\d+;\d+;\d+m/);
  const ansi256 = renderNebulaLines(frame, { colorDepth: "256" }).join("\n");
  assert.match(ansi256, /\x1b\[38;5;\d+m/);
  const ansi16 = renderNebulaLines(frame, { colorDepth: "16" }).join("\n");
  assert.match(ansi16, /\x1b\[(3|9)\d m|\x1b\[(3|9)\d+m/);
  const text = renderNebula({ width: 12, height: 4, time: 1, mood: "idle", colorDepth: "plain" });
  assert.equal(text.split("\n").length, 4);
  const still = renderNebula({ width: 12, height: 4, time: 9, mood: "idle", colorDepth: "plain", reducedMotion: true });
  const zero = renderNebula({ width: 12, height: 4, time: 0, mood: "idle", colorDepth: "plain" });
  assert.equal(still, zero);
});
