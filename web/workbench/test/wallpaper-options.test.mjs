import test from "node:test";
import assert from "node:assert/strict";

import { Wallpaper, WALLPAPER_MODES, normalizeWallpaper } from "../components/wallpaper.js";
import { renderSettingsModal } from "../components/settings-modal.js";

test("the Buddy wallpaper is gone and the Nebula photo stays", () => {
  assert.deepEqual([...WALLPAPER_MODES], ["off", "nebula"]);
  assert.equal(typeof Wallpaper.prototype.drawBuddy, "undefined");
  assert.equal(typeof Wallpaper.prototype.drawVesper, "undefined");
  assert.equal(typeof Wallpaper.prototype.drawNebula, "function");
});

test("a saved Buddy (or any retired) wallpaper falls back to Off", () => {
  assert.equal(normalizeWallpaper("buddy"), "off");
  assert.equal(normalizeWallpaper("vesper"), "off");
  assert.equal(normalizeWallpaper("nebula"), "nebula");
  assert.equal(normalizeWallpaper(undefined), "off");
});

test("Appearance offers Off and Nebula only", () => {
  const html = renderSettingsModal({ settingsTab: "appearance", wallpaper: "nebula" });
  assert.match(html, /data-wallpaper="nebula"/);
  assert.match(html, /data-wallpaper="off"/);
  assert.doesNotMatch(html, /data-wallpaper="buddy"/);
  assert.doesNotMatch(html, /Subtle warm ambient glow/);
});
