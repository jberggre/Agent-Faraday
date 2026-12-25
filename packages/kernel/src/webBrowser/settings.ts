// The owner's two switches for the browser. Both are off until the owner turns them on.

import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export interface BrowserSettings {
  enabled: boolean;
  /** May ask to open a project's own preview page on this computer. */
  preview: boolean;
}

export function readBrowserSettings(dataDir: string): BrowserSettings {
  try {
    const saved = JSON.parse(readFileSync(join(dataDir, "browser.json"), "utf8")) as Partial<BrowserSettings>;
    return { enabled: saved.enabled === true, preview: saved.preview === true };
  } catch {
    return { enabled: false, preview: false };
  }
}

export function writeBrowserSettings(dataDir: string, patch: Partial<BrowserSettings>): BrowserSettings {
  const now = readBrowserSettings(dataDir);
  const next = { enabled: typeof patch.enabled === "boolean" ? patch.enabled : now.enabled, preview: typeof patch.preview === "boolean" ? patch.preview : now.preview };
  writeFileSync(join(dataDir, "browser.json"), JSON.stringify(next), { mode: 0o600 });
  return next;
}
