import { readFileSync } from "node:fs";

export function readCss(name = "app.css") {
  const url = new URL(`../${name}`, import.meta.url);
  const text = readFileSync(url, "utf8");
  return text.replace(/@import\s+["']([^"']+)["']\s*;/g, (_, rel) =>
    readFileSync(new URL(rel, url), "utf8")
  );
}
