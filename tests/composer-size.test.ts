import test from "node:test";
import assert from "node:assert/strict";
import {
  COMPOSER_MIN_HEIGHT,
  COMPOSER_STORAGE_KEY,
  clampComposerHeight,
  composerMaxHeight,
  dragComposerHeight,
  parseComposerHeight,
  readStoredComposerHeight,
  stepComposerHeight,
  writeStoredComposerHeight,
  type ComposerStorage,
} from "../apps/web/src/composerSize.ts";

function memoryStorage(seed: Record<string, string> = {}): ComposerStorage & { data: Map<string, string> } {
  const data = new Map(Object.entries(seed));
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => void data.set(key, value),
    removeItem: (key) => void data.delete(key),
  };
}

test("the max is 60 percent of the window, capped at 520, and never below the minimum", () => {
  assert.equal(composerMaxHeight(1200), 520); // 720 by share, capped at 520
  assert.equal(composerMaxHeight(900), 380); // 540 by share, 380 by the transcript reserve
  assert.equal(composerMaxHeight(700), 180); // 420 by share, 180 by the transcript reserve
  assert.equal(composerMaxHeight(600), COMPOSER_MIN_HEIGHT + 16); // 360 by share, 80 by the reserve
  assert.equal(composerMaxHeight(400), COMPOSER_MIN_HEIGHT); // reserve leaves nothing, minimum wins
  assert.equal(composerMaxHeight(Number.NaN), COMPOSER_MIN_HEIGHT);
});

test("clamp keeps the height between the minimum and the viewport maximum", () => {
  assert.equal(clampComposerHeight(10, 900), COMPOSER_MIN_HEIGHT);
  assert.equal(clampComposerHeight(900, 900), 380);
  assert.equal(clampComposerHeight(200.4, 900), 200);
  assert.equal(clampComposerHeight(Number.NaN, 900), COMPOSER_MIN_HEIGHT);
});

test("dragging up grows the box and dragging down shrinks it", () => {
  assert.equal(dragComposerHeight(120, 500, 440, 900), 180); // 60 px up
  assert.equal(dragComposerHeight(200, 500, 560, 900), 140); // 60 px down
  assert.equal(dragComposerHeight(120, 500, -2000, 900), 380); // outside the window still clamps
  assert.equal(dragComposerHeight(70, 500, 900, 900), COMPOSER_MIN_HEIGHT);
});

test("arrow steps are 16 px, or 64 px with Shift, and respect the clamp", () => {
  assert.equal(stepComposerHeight(120, "taller", false, 900), 136);
  assert.equal(stepComposerHeight(120, "shorter", false, 900), 104);
  assert.equal(stepComposerHeight(120, "taller", true, 900), 184);
  assert.equal(stepComposerHeight(120, "shorter", true, 900), 64);
  assert.equal(stepComposerHeight(500, "taller", true, 900), 380);
  assert.equal(stepComposerHeight(64, "shorter", false, 900), COMPOSER_MIN_HEIGHT);
});

test("stored values are parsed, clamped, and rejected when not numeric", () => {
  assert.equal(parseComposerHeight("200", 900), 200);
  assert.equal(parseComposerHeight("9000", 900), 380);
  assert.equal(parseComposerHeight("abc", 900), null);
  assert.equal(parseComposerHeight("", 900), null);
  assert.equal(parseComposerHeight(null, 900), null);
});

test("the height round-trips through storage under faraday.composerHeight", () => {
  const storage = memoryStorage();
  writeStoredComposerHeight(storage, 240);
  assert.equal(storage.data.get("faraday.composerHeight"), "240");
  assert.equal(COMPOSER_STORAGE_KEY, "faraday.composerHeight");
  assert.equal(readStoredComposerHeight(storage, 900), 240);
  writeStoredComposerHeight(storage, null);
  assert.equal(readStoredComposerHeight(storage, 900), null);
});

test("missing or throwing storage degrades to the default height", () => {
  assert.equal(readStoredComposerHeight(null, 900), null);
  writeStoredComposerHeight(null, 200);
  const broken: ComposerStorage = {
    getItem: () => {
      throw new Error("blocked");
    },
    setItem: () => {
      throw new Error("blocked");
    },
    removeItem: () => {
      throw new Error("blocked");
    },
  };
  assert.equal(readStoredComposerHeight(broken, 900), null);
  assert.doesNotThrow(() => writeStoredComposerHeight(broken, 200));
});

test("a stored height taller than the current window allows is clamped on load", () => {
  const storage = memoryStorage({ "faraday.composerHeight": "500" });
  assert.equal(readStoredComposerHeight(storage, 600), 80);
});

test("the handle is a focusable separator with pointer capture and touch support", async () => {
  const { readFileSync } = await import("node:fs");
  const { fileURLToPath } = await import("node:url");
  const root = fileURLToPath(new URL("..", import.meta.url));
  const handle = readFileSync(`${root}apps/web/src/ComposerResizeHandle.tsx`, "utf8");
  assert.match(handle, /role="separator"/);
  assert.match(handle, /aria-orientation="horizontal"/);
  assert.match(handle, /aria-label="Resize message box"/);
  assert.match(handle, /tabIndex=\{0\}/);
  assert.match(handle, /setPointerCapture/);
  assert.match(handle, /ArrowUp/);
  const styles = readFileSync(`${root}apps/web/src/styles.css`, "utf8");
  assert.match(styles, /\.fa-composer-handle \{[^}]*cursor: ns-resize/);
  assert.match(styles, /\.fa-composer-handle \{[^}]*touch-action: none/);
  assert.match(styles, /\.fa-composer textarea \{[^}]*resize: none/);
});
