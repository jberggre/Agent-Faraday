import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// Secrets live in one file inside the Faraday data folder. The file is 0600 and
// is only ever read by this class; no route or log should return a stored value.
const FILE_NAME = "secrets.json";
const MAX_VALUE_BYTES = 4 * 1024;

type SecretMap = Record<string, string>;

// Trim whitespace, then drop one pair of matching surrounding quotes, then trim again.
// Handles keys pasted from a web page with a trailing newline or quote marks.
function normalizeValue(raw: string): string {
  let value = raw.trim();
  const first = value.charAt(0);
  const last = value.charAt(value.length - 1);
  if (value.length >= 2 && (first === '"' || first === "'") && first === last) {
    value = value.slice(1, -1).trim();
  }
  return value;
}

export class SecretStore {
  private readonly dir: string;
  private readonly file: string;

  constructor(dir: string) {
    this.dir = dir;
    this.file = join(dir, FILE_NAME);
  }

  set(id: string, value: string): void {
    const clean = normalizeValue(value);
    if (clean.length === 0) {
      throw new Error("Secret value is empty");
    }
    if (Buffer.byteLength(clean, "utf8") > MAX_VALUE_BYTES) {
      throw new Error("Secret value is over 4 KB");
    }
    const map = this.read();
    map[id] = clean;
    this.write(map);
  }

  get(id: string): string | null {
    const value = this.read()[id];
    return typeof value === "string" ? value : null;
  }

  has(id: string): boolean {
    return this.get(id) !== null;
  }

  delete(id: string): void {
    const map = this.read();
    if (!(id in map)) return;
    delete map[id];
    this.write(map);
  }

  ids(): string[] {
    return Object.keys(this.read());
  }

  private read(): SecretMap {
    if (!existsSync(this.file)) return {};
    let parsed: unknown;
    try {
      parsed = JSON.parse(readFileSync(this.file, "utf8"));
    } catch {
      return this.setAsideCorrupt();
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      return this.setAsideCorrupt();
    }
    const map: SecretMap = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (typeof value === "string") map[key] = value;
    }
    return map;
  }

  // A corrupt or empty file is treated as no secrets. It is renamed rather than
  // deleted so nothing the owner saved is lost.
  private setAsideCorrupt(): SecretMap {
    const stamp = Math.floor(Date.now() / 1000);
    let target = `${this.file}.corrupt-${stamp}`;
    for (let n = 1; existsSync(target); n += 1) {
      target = `${this.file}.corrupt-${stamp}-${n}`;
    }
    renameSync(this.file, target);
    return {};
  }

  // Write to a temp file with mode 0600, then rename over the real file so a
  // crash never leaves a half-written secrets file.
  private write(map: SecretMap): void {
    mkdirSync(this.dir, { recursive: true, mode: 0o700 });
    const temp = `${this.file}.tmp`;
    writeFileSync(temp, JSON.stringify(map, null, 2), { mode: 0o600 });
    chmodSync(temp, 0o600);
    renameSync(temp, this.file);
  }
}
