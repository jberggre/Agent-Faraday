import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join, relative, sep } from "node:path";

export const SOURCE_EXTENSIONS = [".ts", ".tsx", ".mjs"];

const SKIP_DIRS = new Set(["node_modules", "dist"]);

// Every .ts, .tsx or .mjs file under dir, recursively, as absolute paths in sorted order.
export function listSourceFiles(dir: string): string[] {
  if (!existsSync(dir)) return [];
  const out: string[] = [];
  const entries = readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name));
  for (const entry of entries) {
    if (SKIP_DIRS.has(entry.name)) continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listSourceFiles(full));
    else if (SOURCE_EXTENSIONS.some((ext) => entry.name.endsWith(ext))) out.push(full);
  }
  return out;
}

// Repo-relative path with forward slashes, so baselines are the same on every platform.
export function repoRelative(repoRoot: string, file: string): string {
  return relative(repoRoot, file).split(sep).join("/");
}

// Source folders: packages/*/src and apps/*/src, plus tests/ when asked.
export function sourceRoots(repoRoot: string, includeTests: boolean): string[] {
  const roots: string[] = [];
  for (const group of ["packages", "apps"]) {
    const groupDir = join(repoRoot, group);
    if (!existsSync(groupDir)) continue;
    const names = readdirSync(groupDir, { withFileTypes: true })
      .filter((e) => e.isDirectory())
      .map((e) => e.name)
      .sort();
    for (const name of names) roots.push(join(groupDir, name, "src"));
  }
  if (includeTests) roots.push(join(repoRoot, "tests"));
  return roots;
}

export function collectSourceFiles(repoRoot: string, includeTests: boolean): string[] {
  return sourceRoots(repoRoot, includeTests).flatMap((root) => listSourceFiles(root));
}

export function readText(file: string): string {
  return readFileSync(file, "utf8");
}
