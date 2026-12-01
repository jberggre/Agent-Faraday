#!/usr/bin/env node
// Compile art/nebula/*.ts to plain modules with Node's own type stripper.
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { fileURLToPath } from "node:url";

const source = new URL("../art/nebula/", import.meta.url);
const target = new URL("../web/workbench/live/nebula/", import.meta.url);

export function compile(name) {
  const text = readFileSync(new URL(name, source), "utf8");
  const plain = stripTypeScriptTypes(text, { mode: "strip" })
    .replace(/(from\s+['"]\.\/[a-z]+)(['"])/g, "$1.js$2")
    .replace(/[ \t]+$/gm, "");
  return `// Generated from art/nebula/${name} by tools/build_nebula.mjs. Do not edit.\n${plain}`;
}

export function names() {
  return readdirSync(source).filter((name) => name.endsWith(".ts") && name !== "types.ts").sort();
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  for (const name of names()) writeFileSync(new URL(name.replace(/\.ts$/, ".js"), target), compile(name));
}
