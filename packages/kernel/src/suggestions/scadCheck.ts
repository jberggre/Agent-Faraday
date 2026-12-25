// Turns a model-written OpenSCAD design into printable parts and a preview, and says in plain words
// what is wrong with it when it cannot be printed. The design runs only inside the proven sandbox.
import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { probeSandbox, runExec } from "@faraday/sys";
import { drawPreview } from "./previewPng.ts";
import { SHAPE_NAMES, SHAPES_SOURCE } from "./shapes.ts";

export const MAX_SIZE_MM = 200;
export const MIN_SIZE_MM = 15;
const RENDER_TIMEOUT_MS = 120_000;
const MAX_SOURCE_CHARS = 20_000;

export interface PrintCheck {
  ok: boolean;
  /** Plain reasons the design cannot be printed as it is. Empty when ok. */
  problems: string[];
  size: [number, number, number] | null;
  files: string[];
}

export interface Bounds { min: [number, number, number]; max: [number, number, number]; triangles: number }

/** Reads the outer size of an ASCII STL, the only kind OpenSCAD 2021 writes. */
export function stlBounds(text: string): Bounds {
  const min: [number, number, number] = [Infinity, Infinity, Infinity];
  const max: [number, number, number] = [-Infinity, -Infinity, -Infinity];
  let points = 0;
  for (const match of text.matchAll(/vertex\s+(\S+)\s+(\S+)\s+(\S+)/g)) {
    points++;
    for (let axis = 0; axis < 3; axis++) {
      const value = Number(match[axis + 1]);
      if (value < min[axis]) min[axis] = value;
      if (value > max[axis]) max[axis] = value;
    }
  }
  return { min, max, triangles: points / 3 };
}

/** Problems that can be seen in the source before anything runs. */
export function sourceProblems(source: string, colors: number): string[] {
  const problems: string[] = [];
  if (source.length > MAX_SOURCE_CHARS) problems.push("The design is too long. Make it simpler.");
  // Text and comments are taken out together, so a comment mark inside quotes cannot hide a command.
  const code = source.replace(/"(?:\\[\s\S]|[^"\\])*"|\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, (part) => (part.startsWith('"') ? '""' : " "));
  if (/\b(include|use)\s*</.test(code) || /\b(import|surface)\s*\(/.test(code) || /\bfile\s*=/.test(code)) {
    problems.push("Do not use include, use, import, surface or file. Everything must be drawn in this file.");
  }
  for (const name of SHAPE_NAMES) {
    if (new RegExp(`\\bmodule\\s+${name}\\s*\\(`).test(code)) problems.push(`Module ${name} is already there. Use it as it is, or give yours another name.`);
  }
  for (let n = 1; n <= colors; n++) {
    if (!new RegExp(`\\bmodule\\s+color${n}\\s*\\(\\s*\\)`).test(code)) problems.push(`Module color${n}() is missing.`);
  }
  return problems;
}

/** Adds the ready-made shapes, and the switch that draws one color at a time. Where two colors overlap, the later color wins, so parts never share space. */
export function wrapSource(source: string, hexColors: string[]): string {
  const lines = [source.trimEnd(), "", SHAPES_SOURCE, "// Added by Faraday: draws one color at a time for the printer.", 'faraday_part = "all";'];
  hexColors.forEach((hex, index) => {
    const n = index + 1;
    const later = hexColors.slice(n).map((_, i) => `color${n + i + 1}();`).join(" ");
    const shape = later ? `difference() { color${n}(); union() { ${later} } }` : `color${n}();`;
    lines.push(`if (faraday_part == "all" || faraday_part == "${n}") color("${hex}") ${shape}`);
  });
  lines.push(`if (faraday_part == "solid") union() { ${hexColors.map((_, i) => `color${i + 1}();`).join(" ")} }`);
  return `${lines.join("\n")}\n`;
}

async function openscad(dir: string, args: string[], signal?: AbortSignal): Promise<{ ok: boolean; timedOut: boolean; log: string }> {
  const result = await runExec({
    file: "/usr/bin/openscad",
    args,
    cwd: dir,
    timeoutMs: RENDER_TIMEOUT_MS,
    env: { PATH: "/usr/bin:/bin", HOME: dir, LANG: "C.UTF-8" },
    sandbox: { workspaceDir: dir },
    signal,
  });
  return { ok: result.exitCode === 0, timedOut: result.timedOut, log: `${result.stdout}\n${result.stderr}` };
}

function firstErrors(log: string): string {
  const lines = log.split("\n").filter((line) => /error|warning|undefined|unknown/i.test(line));
  return lines.slice(0, 4).join(" ").slice(0, 500);
}

/** Checks and exports one design into `dir`. Never throws for a bad design, only when the tools are missing. */
export async function buildDesign(dir: string, source: string, hexColors: string[], signal?: AbortSignal): Promise<PrintCheck> {
  const failed = (problems: string[], size: PrintCheck["size"] = null): PrintCheck => ({ ok: false, problems, size, files: [] });
  const early = sourceProblems(source, hexColors.length);
  if (early.length > 0) return failed(early);
  if (!existsSync("/usr/bin/openscad")) throw new Error("OpenSCAD is not installed, so no design can be made.");
  const proof = await probeSandbox();
  if (!proof.proven) throw new Error("The safe sandbox is not working on this computer, so no design was run.");

  writeFileSync(join(dir, "design.scad"), wrapSource(source, hexColors), "utf8");
  const exportPart = async (part: string, file: string) => {
    rmSync(join(dir, file), { force: true });
    return openscad(dir, ["-o", file, "-D", `faraday_part="${part}"`, "design.scad"], signal);
  };

  // Nothing may be drawn outside the color modules, or every color would contain it.
  const loose = await exportPart("none", "check.stl");
  if (loose.timedOut) return failed(["The design took too long to calculate. Use fewer and simpler shapes, and $fn of 64 or less."]);
  if (/ERROR/.test(loose.log)) return failed([`OpenSCAD reported: ${firstErrors(loose.log)}`]);
  if (loose.ok && existsSync(join(dir, "check.stl"))) return failed(["Shapes are drawn outside the color modules. Only define modules and variables; do not call them."]);

  const solid = await exportPart("solid", "check.stl");
  if (solid.timedOut) return failed(["The design took too long to calculate. Use fewer and simpler shapes, and $fn of 64 or less."]);
  if (!solid.ok) return failed([`OpenSCAD reported: ${firstErrors(solid.log) || "the design is empty."}`]);
  const bounds = stlBounds(readFileSync(join(dir, "check.stl"), "utf8"));
  rmSync(join(dir, "check.stl"), { force: true });
  const size = [0, 1, 2].map((axis) => Math.round((bounds.max[axis] - bounds.min[axis]) * 10) / 10) as [number, number, number];

  const problems: string[] = [];
  if (/WARNING/.test(solid.log)) problems.push(`OpenSCAD warned: ${firstErrors(solid.log)}`);
  if (/Simple:\s+no/.test(solid.log)) problems.push("The solid is not clean. Make shapes overlap slightly instead of only touching along an edge.");
  if (Math.abs(bounds.min[2]) > 0.05) problems.push(`The lowest point is at z = ${bounds.min[2].toFixed(1)}. The design must sit flat on z = 0.`);
  if (Math.max(...size) > MAX_SIZE_MM) problems.push(`It is ${size.join(" x ")} mm. Keep every side under ${MAX_SIZE_MM} mm.`);
  if (Math.max(...size) < MIN_SIZE_MM) problems.push(`It is only ${size.join(" x ")} mm. Units are millimeters; make it at least ${MIN_SIZE_MM} mm.`);
  const volumes = Number(/Volumes:\s+(\d+)/.exec(solid.log)?.[1] ?? 2);
  if (volumes > 2) problems.push(`It comes out as ${volumes - 1} separate pieces. Every shape must overlap the main body by at least 0.4 mm.`);
  if (problems.length > 0) return failed(problems, size);

  const files: string[] = [];
  for (let n = 1; n <= hexColors.length; n++) {
    const file = hexColors.length === 1 ? "print.stl" : `print-color-${n}.stl`;
    const part = await exportPart(String(n), file);
    if (!part.ok || !existsSync(join(dir, file))) return failed([`Color ${n} is empty or fully covered by a later color.`], size);
    files.push(file);
  }
  return { ok: true, problems: [], size, files };
}

/** Draws preview.png from the exported parts. A missing preview does not spoil a printable design, so this only reports success. */
export function savePreview(dir: string, files: string[], hexColors: string[]): boolean {
  try {
    const png = drawPreview(files.map((file, i) => ({ stl: readFileSync(join(dir, file), "utf8"), hex: hexColors[i] })));
    if (!png) return false;
    writeFileSync(join(dir, "preview.png"), png);
    return true;
  } catch {
    return false;
  }
}
