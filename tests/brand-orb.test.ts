import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// The top-left brand mark is the Nebula wide eye whatever persona is selected. These checks read the
// source, since the mark is a React element: the sidebar passes no persona and the orb always renders Nebula.
const app = readFileSync(new URL("../apps/web/src/App.tsx", import.meta.url), "utf8");
const presence = readFileSync(new URL("../apps/web/src/pages/Presence.tsx", import.meta.url), "utf8");

test("the sidebar brand mark does not read the persona", () => {
  const brand = app.slice(app.indexOf("fa-brand-mark-button"), app.indexOf("fa-brand-text"));
  assert.match(brand, /<Orb /);
  assert.doesNotMatch(brand, /companion=/);
  assert.match(brand, /aria-label="Open the live presence window"/);
});

test("the brand orb always renders the Nebula wide eye on the avatar framing", () => {
  const orb = presence.slice(presence.indexOf("export function Orb("), presence.indexOf("export function PresenceModal("));
  assert.match(orb, /persona="nebula"/);
  assert.match(orb, /framing="avatar"/);
  assert.doesNotMatch(orb, /sparky|vesper/i);
});
