import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { readCss } from "./_css.mjs";
import { renderModelPickerPopover } from "../components/model-picker.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
const models = [
  { id: "ollama", label: "Ollama", hosted: false, available: true, models: [{ id: "gemma4:12b", label: "Gemma 4 12B" }] },
];

test("the routing pill is a real menu: closed it lists nothing, open it lists the four real routes", () => {
  const closed = renderModelPickerPopover({ models, routingMode: "auto" });
  assert.match(closed, /data-action="composer-route-mode"[^>]*aria-haspopup="listbox"[^>]*aria-expanded="false"/);
  assert.doesNotMatch(closed, /role="listbox"/);

  const open = renderModelPickerPopover({ models, routingMode: "deep", routeMenuOpen: true });
  assert.match(open, /data-action="composer-route-mode"[^>]*aria-expanded="true"/);
  assert.match(open, /role="listbox"/);
  const routes = [...open.matchAll(/data-action="pick-route" data-route="([a-z]+)"/g)].map((m) => m[1]);
  assert.deepEqual(routes, ["auto", "deep", "fast", "private"]);
  assert.match(open, /data-action="pick-route" data-route="deep" aria-selected="true"/);
  assert.match(open, /data-action="pick-route" data-route="auto" aria-selected="false"/);
  assert.match(open, /Deep think/);
});

test("the pill label names the chosen route, not a route the server does not know", () => {
  const html = renderModelPickerPopover({ models, routingMode: "fast" });
  assert.match(html, /<span>Fast<\/span>/);
  assert.doesNotMatch(html, /Delegate|Cloud/);
});

test("a private project shows the pill as fixed, because it cannot be changed", () => {
  const html = renderModelPickerPopover({ models, routingMode: "private", routeLocked: true });
  assert.match(html, /data-action="composer-route-mode"[^>]*disabled/);
});

test("the model trigger announces a popup and its open state", () => {
  const html = renderModelPickerPopover({ models, open: true });
  assert.match(html, /data-action="model-box"[^>]*aria-haspopup="dialog"[^>]*aria-expanded="true"/);
});

test("opening one composer menu and clicking outside are handled in app-main.js", () => {
  const main = read("app-main.js");
  assert.match(main, /dataset\.action === "pick-route"/);
  assert.match(main, /dataset\.action === "composer-route-mode"[\s\S]{0,400}routeMenuOpen/);
  // The old outside-click handler looked for a class that no longer exists, so every click closed the menu at once.
  assert.doesNotMatch(main, /closest\?\.\("\.fa-app-models"\)/);
  assert.match(main, /from "\.\/components\/menu-state\.js"/);
});

test("a chosen route is one the server accepts", () => {
  const main = read("app-main.js");
  const pick = main.match(/dataset\.action === "pick-route"[\s\S]{0,700}/)?.[0] || "";
  assert.match(pick, /"auto"[\s\S]*"deep"[\s\S]*"fast"[\s\S]*"private"/);
  assert.match(pick, /saveRouteChoice/);
});

test("the route chosen on the landing page (no project yet) is the one that is used", () => {
  const main = read("app-main.js");
  const fn = main.match(/function selectedRoute[\s\S]*?\n\}/)[0];
  assert.doesNotMatch(fn, /if \(!path\) return "auto"/);
  assert.match(fn, /routeChoicesByProject\[""\]/);
});

test("the model and route picked on the landing page move to the project the first message creates", () => {
  const main = read("app-main.js");
  const send = main.match(/async function sendBuildMessage[\s\S]*?setDraft\(rawDraft, path\);/)[0];
  assert.match(send, /state\.modelByProject\[path\] = state\.modelByProject\[""\]/);
  assert.match(send, /state\.routeChoicesByProject\[path\] = state\.routeChoicesByProject\[""\]/);
});

test("the landing page (no project) opens the route menu too", async () => {
  const { renderShell } = await import("../app-shell.js");
  const open = renderShell({ route: { tab: "build", project: "" }, projects: [], routeMenuOpen: true });
  assert.match(open, /role="listbox"[^>]*aria-label="How Faraday should answer"/);
  const closed = renderShell({ route: { tab: "build", project: "" }, projects: [] });
  assert.doesNotMatch(closed, /role="listbox"/);
});

import { closeComposerMenusOnOutsideClick } from "../components/menu-state.js";

const inside = (selector) => ({ closest: (s) => (s === selector ? {} : null) });
const plain = { closest: () => null };

test("a click outside both menus closes them and says the page must be drawn again", () => {
  const state = { modelBoxOpen: true, routeMenuOpen: true };
  assert.equal(closeComposerMenusOnOutsideClick(state, [plain, plain]), true);
  assert.deepEqual(state, { modelBoxOpen: false, routeMenuOpen: false });
});

test("a click inside one menu keeps that menu and closes the other", () => {
  const state = { modelBoxOpen: true, routeMenuOpen: true };
  assert.equal(closeComposerMenusOnOutsideClick(state, [inside(".fa-route-anchor")]), true);
  assert.deepEqual(state, { modelBoxOpen: false, routeMenuOpen: true });
  const other = { modelBoxOpen: true, routeMenuOpen: true };
  closeComposerMenusOnOutsideClick(other, [inside(".fa-mp-anchor")]);
  assert.deepEqual(other, { modelBoxOpen: true, routeMenuOpen: false });
});

test("with no menu open, an outside click changes nothing and asks for no redraw", () => {
  const state = { modelBoxOpen: false, routeMenuOpen: false };
  assert.equal(closeComposerMenusOnOutsideClick(state, [plain]), false);
});

test("app-main uses that function for the outside click", () => {
  assert.match(read("app-main.js"), /closeComposerMenusOnOutsideClick\(state, event\.composedPath\(\)\)/);
});

test("choosing Auto in the model list clears the model, also on the landing page, and closes the menu", () => {
  const main = read("app-main.js");
  const block = main.match(/dataset\?\.action === "pick-model"[\s\S]{0,400}/)[0];
  assert.doesNotMatch(block, /if \(path\) \{/);
  assert.match(block, /state\.modelBoxOpen = false/);
});

test("the route pill follows the experience level: hidden for someone who has never coded", async () => {
  const { renderComposerBox } = await import("../app-chat.js");
  const base = { project: { path: "/p", name: "P" }, turns: [] };
  assert.match(renderComposerBox({ ...base, experienceLevel: "know_a_little" }), /data-action="composer-route-mode"/);
  assert.doesNotMatch(renderComposerBox({ ...base, experienceLevel: "never_coded" }), /data-action="composer-route-mode"/);
  assert.match(renderComposerBox({ ...base, experienceLevel: "never_coded" }), /data-action="model-box"/);
});

test("there is one list of routes: app-chat.js reads it from the model picker", () => {
  const chat = read("app-chat.js");
  assert.doesNotMatch(chat, /const ROUTE_OPTIONS = \[/);
  assert.doesNotMatch(chat, /routeOptions/);
  assert.match(chat, /import \{[^}]*ROUTE_OPTIONS[^}]*\} from "\.\/components\/model-picker\.js"/);
});

test("the mascot tip is placed by script in free space, not pinned to a corner over the buttons", async () => {
  const css = readCss("app.css");
  const rule = css.match(/\.fa-tutor\s*\{[^}]*\}/)?.[0] || "";
  // The old rule pinned the tip bottom-right, where it covered Send; the tip now takes left/top from the placement code.
  assert.match(rule, /position:\s*fixed/);
  assert.doesNotMatch(rule, /\b(right|bottom)\s*:/);
  assert.doesNotMatch(css, /\.fa-app-shell:is\(\[data-tab="connections"\], \[data-tab="dashboard"\]\) \.fa-tutor/);
  const tutor = read("components/mascot-tutor.js");
  assert.match(tutor, /freeBoxFor/);
});

test("on a phone the composer menus stay inside the screen", () => {
  const css = readCss("app.css");
  assert.match(css, /@media \(max-width: 720px\)\s*\{[\s\S]*?\.fa-mp-popover\s*\{[^}]*position:\s*fixed[^}]*left:\s*8px[^}]*right:\s*8px/);
});
