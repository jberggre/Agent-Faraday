// Edits and undo read a file as UTF-8 text and write text back, which damages a file in any other encoding.

import { isUtf8 } from "node:buffer";
import { readFileSync } from "node:fs";

// True for an existing file whose bytes are not valid UTF-8. A file that is not there is not.
export function isNotUtf8(path: string): boolean {
  try {
    return !isUtf8(readFileSync(path));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
}

export function refuseNonUtf8(path: string, shown: string): void {
  if (isNotUtf8(path)) {
    throw new Error(`${shown} was left unchanged: it is not valid UTF-8 text (it may be Latin-1, UTF-16 or binary), and rewriting it here could damage it.`);
  }
}
