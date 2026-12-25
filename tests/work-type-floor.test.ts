// Text on the web app is at least 11 px and icons at least 14 px, so nothing on the Work page is hard to read.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const webSrc = fileURLToPath(new URL("../apps/web/src/", import.meta.url));

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? sourceFiles(path) : [path];
  });
}

test("no stylesheet sets text below 11 px", () => {
  for (const file of ["styles.css", "companion.css"]) {
    const css = readFileSync(join(webSrc, file), "utf8");
    const small = [...css.matchAll(/font-size:\s*(\d+(?:\.\d+)?)px/g)].map((m) => Number(m[1])).filter((px) => px < 11);
    assert.deepEqual(small, [], `${file} has font sizes under 11 px`);
  }
});

test("every Icon in the web app is at least 14 px", () => {
  const small: string[] = [];
  for (const file of sourceFiles(webSrc).filter((f) => f.endsWith(".tsx"))) {
    for (const match of readFileSync(file, "utf8").matchAll(/<Icon\b[^>]*?size=\{(\d+)\}/g)) {
      if (Number(match[1]) < 14) small.push(`${file}: ${match[0]}`);
    }
  }
  assert.deepEqual(small, []);
});
