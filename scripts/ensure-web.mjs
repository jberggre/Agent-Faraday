// Build the web UI when the dist bundle is missing. Run by `npm start` and the
// faraday launcher so a fresh checkout never serves an empty page.

import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const index = resolve(root, "apps/web/dist/index.html");

export function ensureWeb({ quiet = false } = {}) {
  if (existsSync(index)) return true;
  if (!quiet) console.log("Faraday UI is not built yet. Building the web UI...");
  const npm = process.platform === "win32" ? "npm.cmd" : "npm";
  const result = spawnSync(npm, ["run", "build:web"], { cwd: root, stdio: "inherit" });
  if (result.status === 0 && existsSync(index)) return true;
  console.error("Faraday could not build the web UI.");
  console.error(`Run this first, then try again:\n  cd ${root} && npm install && npm run build:web`);
  return false;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exit(ensureWeb() ? 0 : 1);
}
