import test from "node:test";
import assert from "node:assert/strict";

import { renderModelPickerPopover } from "../components/model-picker.js";

const models = [
  {
    id: "ollama", label: "Ollama", hosted: false, available: true,
    models: [{ id: "gemma4:12b", label: "gemma4:12b" }, { id: "gemma4:26b-a4b", label: "gemma4:26b-a4b" }],
  },
  {
    id: "claude", label: "Claude", hosted: true, available: false, reason: "Sign in to use it",
    models: [{ id: "claude-sonnet-4", label: "claude-sonnet-4" }],
  },
];

function open(extra = {}) {
  return renderModelPickerPopover({ models, open: true, ...extra });
}

test("the picker groups models: Auto first, then local, then each cloud provider", () => {
  const html = open();
  const headings = [...html.matchAll(/<h3 class="fa-mp-group-title">([^<]*)</g)].map((m) => m[1]);
  assert.deepEqual(headings, ["On this computer", "Claude"]);
  assert.ok(html.indexOf("Auto") < html.indexOf("On this computer"));
});

test("rows tell dense and MoE variants apart without opening anything", () => {
  const html = open();
  assert.match(html, /Gemma 4 · 12B dense/);
  assert.match(html, /Gemma 4 · 26B MoE \(4B active\)/);
});

test("favorites form their own group and are not repeated below", () => {
  const html = open({ favorites: ["gemma4:12b"] });
  const headings = [...html.matchAll(/<h3 class="fa-mp-group-title">([^<]*)</g)].map((m) => m[1]);
  assert.deepEqual(headings, ["Favorites", "On this computer", "Claude"]);
  assert.equal((html.match(/data-model="gemma4:12b"[^>]*data-provider/g) || []).length, 1);
});

test("the provider rail and the always-on provider checkboxes are gone", () => {
  const html = open();
  assert.doesNotMatch(html, /model-rail-pick/);
  assert.doesNotMatch(html, /fa-mp-rail/);
  // The provider switches stay, folded away until asked for.
  assert.match(html, /<details class="fa-mp-providers">/);
});

test("an unavailable provider's rows are disabled and say why, once per group", () => {
  const html = open();
  assert.match(html, /data-model="claude-sonnet-4"[^>]*disabled/);
  assert.equal((html.match(/Sign in to use it/g) || []).length, 1);
});

test("searching narrows rows across groups and keeps only groups that still match", () => {
  const html = open({ search: "26b" });
  assert.match(html, /MoE/);
  assert.doesNotMatch(html, /12B dense/);
  assert.doesNotMatch(html, /Claude<\/h3>/);
});

test("the trigger names the chosen model with its size", () => {
  const html = renderModelPickerPopover({ models, selectedModel: "gemma4:26b-a4b", selectedProvider: "ollama" });
  assert.match(html, /Gemma 4 · 26B MoE \(4B active\)/);
});
