import test from "node:test";
import assert from "node:assert/strict";
import {
  CANVAS_VIEWPORTS,
  MAX_CANVAS_FRAMES,
  buildCommentBatchPrompt,
  renderPreviewCanvas,
} from "../components/preview-canvas.js";

test("G5 Preview Canvas supports 1440, 834 tablet, 390 phone up to 6 frames and batched comments", () => {
  assert.equal(MAX_CANVAS_FRAMES, 6);
  assert.deepEqual(CANVAS_VIEWPORTS.map((v) => v.width), [1440, 834, 390]);

  const html = renderPreviewCanvas({
    frames: [
      { id: "f1", label: "Desktop", width: 1440, url: "http://127.0.0.1:8123/" },
      { id: "f2", label: "Tablet", width: 834, url: "http://127.0.0.1:8123/" },
      { id: "f3", label: "Phone", width: 390, url: "http://127.0.0.1:8123/" },
    ],
    comments: [
      { frameId: "f2", x: 120, y: 80, text: "Tighten header padding on tablet" },
      { frameId: "f3", x: 40, y: 200, text: "Wrap CTA button cleanly" },
    ],
    zoom: 0.75,
  });
  assert.match(html, /1440/);
  assert.match(html, /834/);
  assert.match(html, /390/);
  assert.match(html, /data-action="canvas-save-png"/);
  assert.match(html, /data-action="canvas-send-batch"/);
  assert.match(html, /Tighten header padding on tablet/);

  const prompt = buildCommentBatchPrompt([
    { frameId: "f2", viewport: "834px", x: 120, y: 80, text: "Tighten header padding" },
    { frameId: "f3", viewport: "390px", x: 40, y: 200, text: "Wrap CTA button" },
  ]);
  assert.match(prompt, /Tighten header padding/);
  assert.match(prompt, /Wrap CTA button/);
});
