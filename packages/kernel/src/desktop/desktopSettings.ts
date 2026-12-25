// The owner's opt-in switch for the virtual desktop, kept in config/desktop.json next to the other
// config files. Off unless the owner turns it on. A missing, unreadable or hand-edited file means off.
// Written like the MCP server list: a temp file with mode 0600, then a rename.

import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export type DesktopSettings = { desktopControl: { enabled: boolean } };

export const DESKTOP_SETTINGS_FILE = "desktop.json";

export const EXPERIMENTAL_WARNING =
  "Experimental: this lets Faraday start a separate virtual desktop on this computer and look at it. " +
  "It never touches your own screen. It runs only while a time limit is active, and Stop ends it at once. " +
  "Leave it off unless you want to try it.";

function settingsPath(configDir: string): string {
  return join(configDir, DESKTOP_SETTINGS_FILE);
}

export function readDesktopSettings(configDir: string): DesktopSettings {
  const file = settingsPath(configDir);
  if (!existsSync(file)) return { desktopControl: { enabled: false } };
  try {
    const raw = JSON.parse(readFileSync(file, "utf8")) as { desktopControl?: { enabled?: unknown } };
    return { desktopControl: { enabled: raw?.desktopControl?.enabled === true } };
  } catch {
    return { desktopControl: { enabled: false } };
  }
}

export function writeDesktopSettings(configDir: string, enabled: boolean): DesktopSettings {
  mkdirSync(configDir, { recursive: true });
  const file = settingsPath(configDir);
  const data: DesktopSettings = { desktopControl: { enabled } };
  const tmp = `${file}.tmp`;
  writeFileSync(tmp, `${JSON.stringify(data, null, 2)}\n`, { mode: 0o600 });
  chmodSync(tmp, 0o600);
  renameSync(tmp, file);
  return data;
}
