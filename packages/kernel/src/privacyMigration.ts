// Privacy checks are on unless the owner switches them off. An earlier build (Dec 20) made off the default and wrote
// checks = false into existing files without asking. This puts those back on, once, and leaves a note in the settings
// that stays until the owner saves the setting. A file it did not change is left alone.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export const PRIVACY_MIGRATION_VERSION = 2;
export const PRIVACY_MIGRATION_FILE = "privacy-migration.json";

export const PRIVACY_NOTE =
  "Privacy checks are on again. An earlier update switched them off without asking. With checks on, Faraday keeps files and text that match your private keywords and private folders on this computer. You can switch them off in Settings.";

const readJson = (path: string): Record<string, unknown> | null => {
  try {
    return JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;
  } catch {
    return null;
  }
};

export function runPrivacyMigration(configDir: string): void {
  const statePath = join(configDir, PRIVACY_MIGRATION_FILE);
  const state = existsSync(statePath) ? readJson(statePath) : null;
  if (Number(state?.version) >= PRIVACY_MIGRATION_VERSION) return;
  const faradayPath = join(configDir, "faraday.json");
  // The old update recorded a backup only for a file it changed.
  const switchedOff = Boolean(state?.backupPath) && state?.undone !== true;
  try {
    if (switchedOff && existsSync(faradayPath)) {
      const config = readJson(faradayPath);
      // An unreadable file is looked at again next time.
      if (!config) return;
      const privacy = (config.privacy ?? {}) as Record<string, unknown>;
      if (privacy.checks === false) {
        writeFileSync(faradayPath, JSON.stringify({ ...config, privacy: { ...privacy, checks: true, notice: PRIVACY_NOTE } }, null, 2));
      }
    }
    writeFileSync(statePath, JSON.stringify({ version: PRIVACY_MIGRATION_VERSION }));
  } catch {
    // A read-only config folder keeps its file as it is, and never blocks startup.
  }
}
