// A small model can send a whole page to fs_write and leave out the path, again and again. The first time it gets the
// usual argument error, the second time one short line, and after that Faraday may propose a new file's name.

import { lstatSync } from "node:fs";
import { join } from "node:path";

export interface MissingPath {
  /** fs_write calls in a row with content and no path. */
  streak: number;
  /** The owner said no to a name Faraday chose, so none is proposed again in this run. */
  declined: boolean;
  /** Calls that get no general repeat warning. */
  quiet: WeakSet<object>;
}

export const createMissingPath = (): MissingPath => ({ streak: 0, declined: false, quiet: new WeakSet() });

export const ASK_FOR_PATH = 'Your content is fine: send the same fs_write call again and add "path" with the file name.';

/** Counts the call. From the second one on it returns the content that lacks a path, otherwise null. */
export function observeMissingPath(state: MissingPath, call: { name: string; arguments: Record<string, unknown> }): string | null {
  const { path, content } = call.arguments;
  const nameless = path === undefined || path === null || (typeof path === "string" && path.trim() === "");
  if (call.name !== "fs_write" || !nameless || typeof content !== "string" || content.trim() === "") {
    state.streak = 0;
    return null;
  }
  state.streak++;
  if (state.streak < 2) return null;
  state.quiet.add(call);
  return content;
}

/** Anything at the name counts, a folder or a link that leads nowhere included. */
function taken(path: string): boolean {
  try {
    lstatSync(path);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== "ENOENT";
  }
}

/** A plain name that nothing in the folder has yet, or null. */
export function freeName(folder: string, content: string): string | null {
  const page = /^\s*(<!--[\s\S]*?-->\s*)*<(!doctype html|html[\s>])/i.test(content);
  const [base, ext] = page ? ["index", "html"] : /^\s*#{1,6} /.test(content) ? ["notes", "md"] : ["file", "txt"];
  for (let n = 1; n <= 50; n++) {
    const name = n === 1 ? `${base}.${ext}` : `${base}-${n}.${ext}`;
    if (!taken(join(folder, name))) return name;
  }
  return null;
}
