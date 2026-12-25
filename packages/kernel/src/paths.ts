// Stable local data folder for Faraday v2. Keep v1's ~/.faraday untouched.

import { homedir } from "node:os";
import { join, resolve } from "node:path";

export function defaultDataDir(): string {
  const explicit = process.env.FARADAY_HOME;
  if (explicit) return resolve(explicit);
  const xdg = process.env.XDG_DATA_HOME;
  return resolve(xdg ? join(xdg, "faraday", "v2") : join(homedir(), ".local", "share", "faraday", "v2"));
}
