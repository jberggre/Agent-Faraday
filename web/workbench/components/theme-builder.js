/* The custom three-colour theme: Primary (the background), Secondary (the
 * accent) and Tertiary (the second highlight). Everything else is derived, and
 * the choices are checked against the 4.5:1 text contrast minimum (WCAG AA).
 *
 * Pure functions only: the page wiring lives in theme-builder-ui.js.
 */

export const MIN_CONTRAST = 4.5;
export const SLOTS = [
  { id: "primary", label: "Primary", hint: "Background and surfaces" },
  { id: "secondary", label: "Secondary", hint: "Buttons, links and highlights" },
  { id: "tertiary", label: "Tertiary", hint: "A second highlight" },
];
export const DEFAULT_CUSTOM = Object.freeze({ primary: "#000c23", secondary: "#e97425", tertiary: "#f0d23b" });

const HEX = /^#[0-9a-f]{6}$/i;

export function normalizeHex(value, fallback = "") {
  let text = String(value ?? "").trim().toLowerCase();
  if (/^[0-9a-f]{3}$/.test(text)) text = text.split("").map((c) => c + c).join("");
  if (/^[0-9a-f]{6}$/.test(text)) text = `#${text}`;
  if (/^#[0-9a-f]{3}$/.test(text)) text = `#${text.slice(1).split("").map((c) => c + c).join("")}`;
  return HEX.test(text) ? text : fallback;
}

export function hexToRgb(hex) {
  const value = normalizeHex(hex, "#000000");
  return [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16));
}

export function rgbToHex([r, g, b]) {
  return `#${[r, g, b].map((n) => Math.max(0, Math.min(255, Math.round(n))).toString(16).padStart(2, "0")).join("")}`;
}

/** h in degrees 0-360, s and v in 0-1. */
export function rgbToHsv([r, g, b]) {
  const [rn, gn, bn] = [r, g, b].map((n) => n / 255);
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const d = max - min;
  let h = 0;
  if (d) {
    if (max === rn) h = ((gn - bn) / d) % 6;
    else if (max === gn) h = (bn - rn) / d + 2;
    else h = (rn - gn) / d + 4;
    h *= 60;
    if (h < 0) h += 360;
  }
  return { h, s: max === 0 ? 0 : d / max, v: max };
}

export function hsvToRgb({ h, s, v }) {
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  const sector = Math.floor((((h % 360) + 360) % 360) / 60);
  const [r, g, b] = [[c, x, 0], [x, c, 0], [0, c, x], [0, x, c], [x, 0, c], [c, 0, x]][sector];
  return [(r + m) * 255, (g + m) * 255, (b + m) * 255];
}

export function hexToHsv(hex) {
  return rgbToHsv(hexToRgb(hex));
}

export function hsvToHex(hsv) {
  return rgbToHex(hsvToRgb(hsv));
}

/** WCAG relative luminance. */
export function luminance(hex) {
  const [r, g, b] = hexToRgb(hex).map((n) => {
    const c = n / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio, 1 to 21. */
export function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

export function mix(a, b, amount) {
  const [x, y] = [hexToRgb(a), hexToRgb(b)];
  return rgbToHex(x.map((n, i) => n + (y[i] - n) * amount));
}

function rgba(hex, alpha) {
  const [r, g, b] = hexToRgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

const NEAR_WHITE = "#f5f7fa";
const NEAR_BLACK = "#10141c";

/** Whichever of near-white and near-black reads better on this colour. */
export function readableOn(hex) {
  return contrast(NEAR_WHITE, hex) >= contrast(NEAR_BLACK, hex) ? NEAR_WHITE : NEAR_BLACK;
}

/** Whether a colour is light enough to prefer dark ink. */
export function isLight(hex) {
  return readableOn(hex) === NEAR_BLACK;
}

/** Move a colour toward `target` until it reaches `min` contrast on every background given. */
function reach(start, target, backgrounds, min = MIN_CONTRAST) {
  let color = start;
  for (let step = 0; step < 24; step += 1) {
    if (backgrounds.every((bg) => contrast(color, bg) >= min)) return color;
    color = mix(color, target, 0.12);
  }
  return target;
}

export function sanitizeCustom(value) {
  const source = value && typeof value === "object" ? value : {};
  return {
    primary: normalizeHex(source.primary, DEFAULT_CUSTOM.primary),
    secondary: normalizeHex(source.secondary, DEFAULT_CUSTOM.secondary),
    tertiary: normalizeHex(source.tertiary, DEFAULT_CUSTOM.tertiary),
  };
}

/** The CSS custom properties the App's tokens expect, derived from the three colours. */
export function buildCustomVars(input) {
  const { primary, secondary, tertiary } = sanitizeCustom(input);
  const light = isLight(primary);
  const dark = !light;
  const text = light ? NEAR_BLACK : NEAR_WHITE;
  const elevated = mix(primary, text, 0.035);
  const surface = mix(primary, text, 0.06);
  const hover = mix(primary, text, 0.11);
  const secondaryText = reach(mix(text, primary, 0.2), text, [primary, hover]);
  const muted = reach(mix(text, primary, 0.4), text, [primary, surface]);
  const statusBackgrounds = [primary, elevated, surface, hover];
  const ok = reach(light ? "#047857" : "#5be09d", text, statusBackgrounds);
  const warn = reach(light ? "#b45309" : "#f6c453", text, statusBackgrounds);
  const bad = reach(light ? "#dc2626" : "#ff7a8a", text, statusBackgrounds);
  return {
    "color-scheme": dark ? "dark" : "light",
    "--fa-bg": primary,
    "--fa-bg-elevated": elevated,
    "--fa-surface": surface,
    "--fa-surface-hover": hover,
    "--fa-surface-user": mix(primary, secondary, 0.1),
    "--fa-sidebar": dark ? mix(primary, "#000000", 0.25) : mix(primary, "#000000", 0.04),
    "--fa-scrim": rgba(mix(primary, "#000000", 0.5), 0.72),
    "--fa-border": rgba(text, 0.09),
    "--fa-border-strong": rgba(text, 0.16),
    "--fa-border-focus": rgba(secondary, 0.55),
    "--fa-text": text,
    "--fa-text-secondary": secondaryText,
    "--fa-muted": muted,
    "--fa-accent": secondary,
    "--fa-accent-hover": mix(secondary, text, 0.18),
    "--fa-accent-soft": rgba(secondary, 0.14),
    "--fa-accent-ink": readableOn(secondary),
    "--fa-ember": tertiary,
    "--fa-ember-soft": rgba(tertiary, 0.13),
    "--fa-ok": ok,
    "--fa-ok-soft": rgba(ok, dark ? 0.12 : 0.1),
    "--fa-warn": warn,
    "--fa-warn-soft": rgba(warn, dark ? 0.12 : 0.1),
    "--fa-bad": bad,
    "--fa-bad-soft": rgba(bad, dark ? 0.12 : 0.09),
  };
}

function worstContrast(fg, backgrounds) {
  let bg = backgrounds[0];
  let ratio = contrast(fg, bg);
  for (let i = 1; i < backgrounds.length; i += 1) {
    const next = contrast(fg, backgrounds[i]);
    if (next < ratio) {
      ratio = next;
      bg = backgrounds[i];
    }
  }
  return { bg, ratio };
}

/** Every pairing a choice affects, with its measured ratio. */
export function contrastReport(input) {
  const colors = sanitizeCustom(input);
  const vars = buildCustomVars(colors);
  const surfaceBackgrounds = [colors.primary, vars["--fa-bg-elevated"], vars["--fa-surface"]];
  const secondaryWorst = worstContrast(colors.secondary, surfaceBackgrounds);
  const tertiaryWorst = worstContrast(colors.tertiary, surfaceBackgrounds);
  const textWorst = worstContrast(vars["--fa-text"], surfaceBackgrounds);
  const rows = [
    {
      id: "secondary",
      label: secondaryWorst.bg === colors.primary ? "Secondary on Primary" : "Secondary on Surface",
      fg: colors.secondary,
      bg: secondaryWorst.bg,
      ratio: secondaryWorst.ratio,
      fix: "Pick a Secondary that is lighter or darker than Primary.",
    },
    {
      id: "tertiary",
      label: tertiaryWorst.bg === colors.primary ? "Tertiary on Primary" : "Tertiary on Surface",
      fg: colors.tertiary,
      bg: tertiaryWorst.bg,
      ratio: tertiaryWorst.ratio,
      fix: "Pick a Tertiary that is lighter or darker than Primary.",
    },
    {
      id: "text",
      label: textWorst.bg === colors.primary ? "Text on Primary" : "Text on Surface",
      fg: vars["--fa-text"],
      bg: textWorst.bg,
      ratio: textWorst.ratio,
      fix: "",
    },
    {
      id: "button",
      label: "Button label on Secondary",
      fg: vars["--fa-accent-ink"],
      bg: colors.secondary,
      ratio: contrast(vars["--fa-accent-ink"], colors.secondary),
      fix: "",
    },
  ];
  return rows.map((row) => {
    const ok = row.ratio >= MIN_CONTRAST;
    return {
      ...row,
      ok,
      message: ok ? "" : `${row.label} is ${row.ratio.toFixed(1)}:1, below the ${MIN_CONTRAST}:1 minimum for readable text. ${row.fix}`.trim(),
    };
  });
}

/** Saved themes from before the builder: "system" no longer exists. */
export function normalizeTheme(value, valid) {
  const text = String(value || "");
  if (text === "system") return "nebula-dark";
  return valid.has(text) ? text : "nebula-dark";
}

/** Write (or clear) the derived properties on an element. */
export function applyCustomTheme(element, themeId, custom) {
  const style = element?.style;
  if (!style) return;
  const names = Object.keys(buildCustomVars(DEFAULT_CUSTOM));
  for (const name of names) style.removeProperty(name);
  if (themeId !== "custom") return;
  for (const [name, value] of Object.entries(buildCustomVars(custom))) style.setProperty(name, value);
}
