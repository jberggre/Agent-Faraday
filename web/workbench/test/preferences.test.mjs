import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_PREFERENCES,
  currentName,
  SECTIONS,
  WIDGETS,
  moveItem,
  normalizePreferences,
  resetPreferences,
} from "../state.js";

test("defaults are wallpaper-off with every section and widget", () => {
  const prefs = normalizePreferences({});
  assert.equal(prefs.wallpaper, "off");
  assert.deepEqual(prefs.sidebar, [...SECTIONS]);
  assert.deepEqual(prefs.home_widgets, [...WIDGETS]);
  assert.deepEqual(prefs.collapsed, []);
  assert.equal(prefs.reduced_motion, false);
  assert.deepEqual(DEFAULT_PREFERENCES.sidebar, SECTIONS);
});

test("accepts an ordered subset without inventing entries", () => {
  const prefs = normalizePreferences({
    sidebar: ["settings", "home"],
    collapsed: ["website"],
    home_widgets: ["quick_actions", "control"],
    wallpaper: "sparky",
    reduced_motion: true,
  });
  assert.deepEqual(prefs.sidebar, ["settings", "home"]);
  assert.deepEqual(prefs.home_widgets, ["quick_actions", "control"]);
  assert.equal(prefs.wallpaper, "sparky");
});

test("rejects unknown keys, duplicates, unknown widgets, and bad wallpaper", () => {
  assert.throws(() => normalizePreferences({ arbitrary_html: "<b>x</b>" }), /unknown preference key/);
  assert.throws(() => normalizePreferences({ sidebar: ["home", "home"] }), /duplicates/);
  assert.throws(() => normalizePreferences({ home_widgets: ["control", "markdown"] }), /unknown entries/);
  assert.throws(() => normalizePreferences({ wallpaper: "video" }), /off, nebula, sparky, vesper or bare/);
  assert.throws(() => normalizePreferences({ reduced_motion: "yes" }), /boolean/);
});

test("reset returns a fresh stable order, not shared mutable arrays", () => {
  const first = resetPreferences();
  first.sidebar.reverse();
  const second = resetPreferences();
  assert.deepEqual(second.sidebar, [...SECTIONS]);
  assert.notEqual(first.sidebar, second.sidebar);
});

test("moveItem reorders and leaves invalid moves unchanged", () => {
  assert.deepEqual(moveItem(["a", "b", "c"], 0, 2), ["b", "c", "a"]);
  assert.deepEqual(moveItem(["a", "b"], 1, 1), ["a", "b"]);
  assert.deepEqual(moveItem(["a", "b"], 0, 9), ["a", "b"]);
});

test("a vesper or bare backdrop saved by the console is accepted, and the browser keeps it", async () => {
  const { normalizePreferences } = await import("../state.js");
  assert.equal(normalizePreferences({ wallpaper: "vesper" }).wallpaper, "vesper");
  assert.equal(normalizePreferences({ wallpaper: "bare" }).wallpaper, "bare");
});

test("the experience level the App saves is kept, and a made-up one is refused", () => {
  assert.equal(normalizePreferences({ experience_level: "never_coded" }).experience_level, "never_coded");
  assert.equal(normalizePreferences({}).experience_level, "know_a_little");
  assert.equal(resetPreferences().experience_level, "know_a_little");
  assert.throws(() => normalizePreferences({ experience_level: "wizard" }), /experience_level/);
});

const OLD = "buddy"; // LEGACY-ALIAS
test("a saved wallpaper that uses the earlier companion name selects Sparky", () => {
  assert.equal(normalizePreferences({ wallpaper: OLD }).wallpaper, "sparky");
  assert.equal(currentName(OLD), "sparky");
  assert.equal(currentName("vesper"), "vesper");
});
