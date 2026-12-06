import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { SETTINGS_TABS } from "../components/settings-modal.js";

test("the Settings tab label for the mascot tutor uses sentence case", () => {
  const tutorTab = SETTINGS_TABS.find(([id]) => id === "tutor");
  assert.ok(tutorTab, "tutor tab exists");
  assert.equal(tutorTab[1], "Mascot tutor", "tab label should be sentence case");
});

test("the settings modal aria-label for the tutor panel uses sentence case", () => {
  const source = readFileSync(new URL("../components/settings-modal.js", import.meta.url), "utf8");
  assert.ok(source.includes('aria-label="Mascot tutor"'), "aria-label should use sentence case");
});

test("the mascot-tutor tip body uses sentence case for the settings tab name", () => {
  const source = readFileSync(new URL("../components/mascot-tutor.js", import.meta.url), "utf8");
  assert.ok(source.includes("Settings -> Mascot tutor"), "tip body should use sentence case");
});

test("the app.css comment uses sentence case for Mascot tutor", () => {
  const source = readFileSync(new URL("../app.css", import.meta.url), "utf8");
  assert.ok(source.includes("Mascot tutor"), "css comment should use sentence case");
});