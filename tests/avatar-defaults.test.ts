import test from "node:test";
import assert from "node:assert/strict";
import { defaultAvatarCharset } from "../apps/web/src/avatarDefaults.ts";

test("Sparky and Vesper default to braille in both the stage and the companion view", () => {
  assert.equal(defaultAvatarCharset("sparky"), "braille");
  assert.equal(defaultAvatarCharset("vesper"), "braille");
});

test("Nebula defaults to dense glyphs", () => {
  assert.equal(defaultAvatarCharset("nebula"), "dense");
});
