import test from "node:test";
import assert from "node:assert/strict";
import { HELPER_ADAPTERS } from "../packages/kernel/src/helperRegistry.ts";
import { connectorCatalog, getConnector } from "../packages/kernel/src/connect/catalog.ts";
import { buildConnections } from "../packages/kernel/src/connect/view.ts";

const WEB_ONLY = new Set(["gemini-web", "copilot-web"]);

test("catalog ids are unique", () => {
  const ids = connectorCatalog().map((entry) => entry.id);
  assert.equal(new Set(ids).size, ids.length);
});

test("every non-web HELPER_ADAPTERS id is in the catalog, web-only ones are not", () => {
  const ids = new Set(connectorCatalog().map((entry) => entry.id));
  for (const adapter of HELPER_ADAPTERS) {
    if (WEB_ONLY.has(adapter.id)) {
      assert.equal(ids.has(adapter.id), false, `${adapter.id} must be excluded`);
    } else {
      assert.equal(ids.has(adapter.id), true, `${adapter.id} must be present`);
    }
  }
});

test("cli adapters keep their command as binary", () => {
  for (const adapter of HELPER_ADAPTERS.filter((a) => a.kind === "cli")) {
    assert.equal(getConnector(adapter.id)?.binary, adapter.command, adapter.id);
  }
});

test("freebuff and deepai-code are wrapped-window, userOperatedOnly, with no proofCommand", () => {
  for (const id of ["freebuff", "deepai-code"]) {
    const entry = getConnector(id);
    assert.ok(entry, `${id} must exist`);
    assert.equal(entry.kind, "wrapped-window");
    assert.equal(entry.userOperatedOnly, true);
    assert.equal(entry.proofCommand, undefined);
  }
});

test("freebuff and deepai-code have no run hints: no install or login command starts with the binary", () => {
  for (const id of ["freebuff", "deepai-code"]) {
    const entry = getConnector(id);
    assert.ok(entry);
    const binary = entry.binary ?? "";
    for (const recipe of entry.installRecipes) {
      assert.equal(recipe.command.trim().startsWith(binary), false, `${id} install: ${recipe.command}`);
    }
    for (const step of entry.loginSteps) {
      assert.equal(step.trim().startsWith(binary), false, `${id} login: ${step}`);
    }
  }
});

test("every agent-cli without blockedReason has an installRecipe (command or manual note) and a loginStep", () => {
  for (const entry of connectorCatalog().filter((e) => e.kind === "agent-cli" && !e.blockedReason)) {
    assert.ok(entry.installRecipes.length >= 1, `${entry.id} needs an installRecipe`);
    const recipe = entry.installRecipes[0];
    // An empty command is only allowed as a manual step, and then the note must say so.
    assert.ok(recipe.command.trim().length > 0 || recipe.note.includes("install page"), `${entry.id} install has no command or manual note`);
    assert.ok(entry.loginSteps.length >= 1, `${entry.id} needs a loginStep`);
  }
});

test("gemini is kept in the catalog as agent-cli with a blockedReason", () => {
  const gemini = getConnector("gemini");
  assert.ok(gemini);
  assert.equal(gemini.kind, "agent-cli");
  assert.ok(gemini.blockedReason && gemini.blockedReason.length > 0);
});

test("claude and agy have route best-results", () => {
  assert.equal(getConnector("claude")?.route, "best-results");
  assert.equal(getConnector("agy")?.route, "best-results");
});

test("every entry has a non-empty name and summary", () => {
  for (const entry of connectorCatalog()) {
    assert.ok(entry.name.trim().length > 0, entry.id);
    assert.ok(entry.summary.trim().length > 0, entry.id);
  }
});

test("getConnector returns the entry for a known id and undefined for an unknown one", () => {
  assert.equal(getConnector("claude")?.id, "claude");
  assert.equal(getConnector("no-such-tool"), undefined);
});

test("agy and hermes show guided setup: no command, a manual note pointing to the tool's own page", () => {
  for (const id of ["agy", "hermes"]) {
    const entry = getConnector(id);
    assert.ok(entry, `${id} must exist`);
    assert.equal(entry.installRecipes[0].command, "", `${id} must not carry a guessed command`);
    assert.ok(entry.installRecipes[0].note.includes("install page"), `${id} note must send the person to the tool's own page`);
  }
});

test("blocked agent tools are not listed in the marketplace view, but user-operated windows stay", () => {
  const catalog = connectorCatalog();
  const blocked = catalog.filter((e) => e.blockedReason && e.kind === "agent-cli");
  const view = buildConnections({ catalog, detected: [], proofFor: () => null });
  for (const entry of blocked) {
    assert.equal(view.find((v) => v.id === entry.id), undefined, `${entry.id} must be hidden`);
  }
});
