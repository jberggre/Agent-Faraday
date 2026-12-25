import test from "node:test";
import assert from "node:assert/strict";
import { decidePrivate } from "../packages/kernel/src/planner/planPrivacy.ts";

test("a private chat stays private when the model says false", () => {
  assert.equal(decidePrivate({ chatPrivate: true, modelSaysPrivate: false }), true);
});

test("a private chat stays private when the model says true", () => {
  assert.equal(decidePrivate({ chatPrivate: true, modelSaysPrivate: true }), true);
});

test("a private chat stays private when the model says nothing", () => {
  assert.equal(decidePrivate({ chatPrivate: true, modelSaysPrivate: undefined }), true);
});

test("a normal chat becomes private when the model asks for it", () => {
  assert.equal(decidePrivate({ chatPrivate: false, modelSaysPrivate: true }), true);
});

test("a normal chat stays normal when the model says false", () => {
  assert.equal(decidePrivate({ chatPrivate: false, modelSaysPrivate: false }), false);
});

test("a normal chat stays normal when the model says nothing", () => {
  assert.equal(decidePrivate({ chatPrivate: false, modelSaysPrivate: undefined }), false);
});
