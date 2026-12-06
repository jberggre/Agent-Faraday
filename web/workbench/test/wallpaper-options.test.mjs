import test from "node:test";
import assert from "node:assert/strict";

import { Wallpaper, WALLPAPER_MODES, normalizeWallpaper } from "../components/wallpaper.js";
import { renderSettingsModal } from "../components/settings-modal.js";

test("the Sparky wallpaper is gone and the Nebula photo stays", () => {
  assert.deepEqual([...WALLPAPER_MODES], ["off", "nebula"]);
  assert.equal(typeof Wallpaper.prototype.drawSparky, "undefined");
  assert.equal(typeof Wallpaper.prototype.drawVesper, "undefined");
  assert.equal(typeof Wallpaper.prototype.drawNebula, "function");
});

test("a saved Sparky (or any retired) wallpaper falls back to Off", () => {
  assert.equal(normalizeWallpaper("sparky"), "off");
  assert.equal(normalizeWallpaper("vesper"), "off");
  assert.equal(normalizeWallpaper("nebula"), "nebula");
  assert.equal(normalizeWallpaper(undefined), "off");
});

test("Appearance offers Off and Nebula only", () => {
  const html = renderSettingsModal({ settingsTab: "appearance", wallpaper: "nebula" });
  assert.match(html, /data-wallpaper="nebula"/);
  assert.match(html, /data-wallpaper="off"/);
  assert.doesNotMatch(html, /data-wallpaper="sparky"/);
  assert.doesNotMatch(html, /Subtle warm ambient glow/);
});
