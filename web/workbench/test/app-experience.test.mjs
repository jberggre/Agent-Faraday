import test from "node:test";
import assert from "node:assert/strict";

import { renderShell } from "../app-shell.js";

test("setup renders the selected owner experience level in Settings and Wizard", () => {
  const settingsHtml = renderShell({
    activeModal: "settings",
    settingsTab: "general",
    setup: {
      experience_level: "developer",
      steps: [],
      needs: [],
    },
  });

  assert.match(settingsHtml, /Experience level/);
  assert.match(settingsHtml, /data-action="set-experience" data-level="never_coded"/);
  assert.match(settingsHtml, /data-action="set-experience" data-level="know_a_little"/);
  assert.match(settingsHtml, /role="radio" aria-checked="true"[^>]*data-action="set-experience" data-level="developer"/);

  const wizardHtml = renderShell({
    activeModal: "wizard",
    wizardStep: 1,
    setup: { experience_level: "never_coded", steps: [], needs: [] },
  });
  assert.match(wizardHtml, /Welcome to Faraday/);
  assert.match(wizardHtml, /role="radio" aria-checked="true"[^>]*data-action="set-experience" data-level="never_coded"/);
});

test("setup defaults the owner experience level when the server omits it", () => {
  const html = renderShell({
    activeModal: "settings",
    settingsTab: "general",
    setup: {
      steps: [],
      needs: [],
    },
  });

  assert.match(html, /role="radio" aria-checked="true"[^>]*data-action="set-experience" data-level="know_a_little"/);
});
