// A new owner's default place to work: a folder of their own, never Faraday's program folder or its records.

import { accessSync, constants, cpSync, mkdirSync, readFileSync, readdirSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { dataDirs } from "@faraday/sys";

/** Faraday's own program folder. */
const INSTALL_DIR = resolve(fileURLToPath(new URL("../../../", import.meta.url)));

/** ~/Faraday, or the folder the owner named in FARADAY_WORK_DIR. */
export function defaultWorkDir(env: NodeJS.ProcessEnv = process.env): string {
  return env.FARADAY_WORK_DIR ? resolve(env.FARADAY_WORK_DIR) : join(homedir(), "Faraday");
}

/** Where a path really leads, also when its end does not exist yet. */
function realOf(path: string): string {
  try {
    return realpathSync(path);
  } catch {
    const up = dirname(path);
    return up === path ? path : join(realOf(up), basename(path));
  }
}

function sameFolder(a: string, b: string): boolean {
  try {
    const one = statSync(a);
    const two = statSync(b);
    return one.dev === two.dev && one.ino === two.ino;
  } catch {
    return false;
  }
}

/** True when `inner` is `outer` or sits inside it, by any link and on disks that ignore capital letters. */
function within(inner: string, outer: string): boolean {
  let current = realOf(inner);
  const top = realOf(outer);
  if (current === top || current.startsWith(top.endsWith(sep) ? top : top + sep)) return true;
  for (;;) {
    if (sameFolder(current, outer)) return true;
    const up = dirname(current);
    if (up === current) return false;
    current = up;
  }
}

/** Another copy of Faraday, such as one downloaded into the home folder. */
function isFaradayCopy(dir: string): boolean {
  try {
    return (JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as { name?: string }).name === "faraday";
  } catch {
    return false;
  }
}

export interface WorkFolder {
  path: string;
  /** The sample project, only when it was put into a folder that was empty. */
  samplePath?: string;
}

/**
 * Makes or picks the folder a new owner works in: the wanted one, else the same name with "-work".
 * A folder that already has things in it is used as it is: nothing in it is written, moved or replaced.
 * Returns null when neither can be used.
 */
export function prepareWorkFolder(wanted: string, sample: string, installDir: string = INSTALL_DIR): WorkFolder | null {
  for (const path of [resolve(wanted), `${resolve(wanted)}-work`]) {
    const off = [installDir, ...dataDirs()];
    if (off.some((dir) => within(path, dir) || within(dir, path))) continue;
    let empty: boolean;
    try {
      mkdirSync(path, { recursive: true });
      accessSync(path, constants.W_OK);
      empty = readdirSync(path).length === 0;
    } catch {
      continue;
    }
    if (isFaradayCopy(path)) continue;
    if (!empty) return { path };
    const samplePath = join(path, "calc-demo");
    try {
      cpSync(sample, samplePath, { recursive: true, errorOnExist: true, force: false });
    } catch {
      return { path };
    }
    return { path, samplePath };
  }
  return null;
}
