import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  DEFAULT_CUSTOM, MIN_CONTRAST, applyCustomTheme, buildCustomVars, contrast, contrastReport, hexToHsv, hsvToHex,
  luminance, normalizeHex, normalizeTheme, readableOn,
} from "../components/theme-builder.js";
import { THEMES, renderSettingsModal } from "../components/settings-modal.js";

test("contrast follows the WCAG definition at its end points", () => {
  assert.equal(Math.round(contrast("#000000", "#ffffff")), 21);
  assert.equal(contrast("#336699", "#336699"), 1);
  assert.ok(luminance("#ffffff") > luminance("#777777"));
});

test("the 4.5:1 line sits between #767676 and #777777 on white", () => {
  assert.ok(contrast("#767676", "#ffffff") >= MIN_CONTRAST);
  assert.ok(contrast("#777777", "#ffffff") < MIN_CONTRAST);
});

test("hex input is cleaned and HSV round-trips", () => {
  assert.equal(normalizeHex("5CC8FF"), "#5cc8ff");
  assert.equal(normalizeHex("#abc"), "#aabbcc");
  assert.equal(normalizeHex("nope", "#000000"), "#000000");
  for (const hex of ["#5cc8ff", "#ff8c42", "#0b0e14", "#ffffff", "#808080"]) {
    assert.equal(hsvToHex(hexToHsv(hex)), hex);
  }
});

test("derived tokens always give readable body text and button labels", () => {
  for (const primary of ["#0b0e14", "#f8f9fb", "#7f7f7f", "#2a5d3a", "#ffd966"]) {
    for (const secondary of ["#5cc8ff", "#0369a1", "#808080"]) {
      const vars = buildCustomVars({ primary, secondary, tertiary: "#ff8c42" });
      assert.ok(contrast(vars["--fa-text"], vars["--fa-bg"]) >= MIN_CONTRAST, `text on ${primary}`);
      assert.ok(contrast(vars["--fa-text-secondary"], vars["--fa-bg"]) >= MIN_CONTRAST, `secondary text on ${primary}`);
      assert.ok(contrast(vars["--fa-accent-ink"], secondary) >= MIN_CONTRAST, `label on ${secondary}`);
    }
  }
  assert.equal(readableOn("#0b0e14"), "#f5f7fa");
  assert.equal(readableOn("#f8f9fb"), "#10141c");
});

test("a choice below 4.5:1 is reported with its ratio and a fix", () => {
  const report = contrastReport({ primary: "#0b0e14", secondary: "#10243a", tertiary: "#ff8c42" });
  const secondary = report.find((row) => row.id === "secondary");
  assert.equal(secondary.ok, false);
  assert.match(secondary.message, /below the 4\.5:1 minimum/);
  assert.match(secondary.message, /\d\.\d:1/);
  assert.equal(report.find((row) => row.id === "tertiary").ok, true);
  assert.ok(contrastReport({ primary: "#0b0e14", secondary: "#5cc8ff", tertiary: "#ff8c42" }).every((row) => row.ok));
});

test("a saved 'system' theme moves to Nebula Dark", () => {
  const valid = new Set(["nebula-dark", "custom"]);
  assert.equal(normalizeTheme("system", valid), "nebula-dark");
  assert.equal(normalizeTheme("custom", valid), "custom");
  assert.equal(normalizeTheme("gone", valid), "nebula-dark");
});

test("applyCustomTheme sets and clears the properties on an element", () => {
  const props = new Map();
  const element = { style: { setProperty: (k, v) => props.set(k, v), removeProperty: (k) => props.delete(k) } };
  applyCustomTheme(element, "custom", { primary: "#102030", secondary: "#88ccff", tertiary: "#ffaa55" });
  assert.equal(props.get("--fa-bg"), "#102030");
  assert.equal(props.get("--fa-accent"), "#88ccff");
  applyCustomTheme(element, "nebula-dark", {});
  assert.equal(props.size, 0);
});

test("Match System is replaced by a Custom theme in the list", () => {
  assert.ok(!THEMES.some((t) => /match system/i.test(t.label) || t.id === "system"));
  assert.ok(THEMES.some((t) => t.id === "custom" && /custom/i.test(t.label)));
});

test("Appearance shows the builder: three colours, a shade pool, a live preview and a save button", () => {
  const html = renderSettingsModal({
    activeModal: "settings", settingsTab: "appearance", theme: "custom",
    customTheme: { primary: "#0b0e14", secondary: "#10243a", tertiary: "#ff8c42" },
  });
  assert.doesNotMatch(html, /Match System/i);
  for (const slot of ["primary", "secondary", "tertiary"]) assert.match(html, new RegExp(`data-slot="${slot}"`));
  assert.match(html, /class="fa-cb-pool"/);
  assert.match(html, /class="fa-cb-preview"/);
  assert.match(html, /data-action="theme-builder-save"/);
  assert.match(html, /class="fa-cb-warning"[^>]*>[^<]*below the 4\.5:1/);
});

test("the shell passes the saved custom colours, draft and chosen slot to the builder", async () => {
  const { renderShell } = await import("../app-shell.js");
  const html = renderShell({
    route: { tab: "build", project: "" },
    activeModal: "settings",
    settingsTab: "appearance",
    theme: "custom",
    customTheme: { primary: "#102030", secondary: "#88ccff", tertiary: "#ffaa55" },
    customDraft: { primary: "#102030", secondary: "#99ddff", tertiary: "#ffaa55" },
    customSlot: "secondary",
  });
  assert.match(html, /fa-cb-slot is-active" data-slot="secondary"/);
  assert.match(html, /data-cb-hex value="#99ddff"/);
  assert.match(html, /data-cb-swatch="primary" style="background:#102030"/);
});

test("default Nebula Dark colors match the configured three-colour palette with accessible contrast", () => {
  assert.deepEqual(DEFAULT_CUSTOM, { primary: "#000c23", secondary: "#e97425", tertiary: "#f0d23b" });
  assert.ok(contrastReport(DEFAULT_CUSTOM).every((row) => row.ok));
  assert.deepEqual(THEMES.find((t) => t.id === "nebula-dark").swatches, ["#000c23", "#e97425", "#f0d23b"]);
  const appTokens = readFileSync(new URL("../app-tokens.css", import.meta.url), "utf8");
  assert.match(appTokens, /--fa-bg:\s*#000c23\b/);
  assert.match(appTokens, /--fa-accent:\s*#e97425\b/);
  assert.match(appTokens, /--fa-ember:\s*#f0d23b\b/);
});
