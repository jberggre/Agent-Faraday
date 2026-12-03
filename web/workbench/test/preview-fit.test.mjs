import test from "node:test";
import assert from "node:assert/strict";

import { PREVIEW_WIDTHS, fitPreviewFrames, previewScale } from "../preview-fit.js";

test("each size lays the page out at a real device width", () => {
  assert.deepEqual(PREVIEW_WIDTHS, { desktop: 1280, tablet: 768, mobile: 390 });
});

test("the page is scaled down to fit the drawer, never up", () => {
  assert.equal(previewScale(400, "desktop"), 400 / 1280);
  assert.equal(previewScale(400, "tablet"), 400 / 768);
  assert.equal(previewScale(400, "mobile"), 1);
  assert.equal(previewScale(400, "unknown"), 400 / 1280);
  assert.equal(previewScale(0, "tablet"), 1);
});

test("three sizes in a 400 px drawer give three different layouts", () => {
  const frames = ["desktop", "tablet", "mobile"].map((size) => {
    const style = new Map();
    return {
      clientWidth: 400,
      dataset: { viewport: size },
      style: { setProperty: (name, value) => style.set(name, value) },
      read: (name) => style.get(name),
    };
  });
  fitPreviewFrames({ querySelectorAll: () => frames });
  assert.deepEqual(frames.map((frame) => frame.read("--fa-preview-width")), ["1280px", "768px", "390px"]);
  assert.equal(new Set(frames.map((frame) => frame.read("--fa-preview-scale"))).size, 3);
});
