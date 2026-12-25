// Finds connector binaries on disk. Looks at files only: never runs anything.

import { connectorCatalog } from "./catalog.ts";

export interface DetectDeps {
  pathDirs: string[];
  exists(path: string): boolean;
  isExecutable(path: string): boolean;
}

export interface DetectedConnector {
  id: string;
  found: boolean;
  path: string | null;
}

/**
 * One result per catalog entry that has a `binary`. Walks pathDirs in order.
 * Only exists() and isExecutable() may be called on deps. Freebuff (wrapped
 * window) is found by exists() alone.
 */
export function scanConnectors(deps: DetectDeps): DetectedConnector[] {
  const results: DetectedConnector[] = [];
  const catalog = connectorCatalog();

  for (const entry of catalog) {
    if (!entry.binary) continue;

    let found = false;
    let foundPath: string | null = null;

    for (const dir of deps.pathDirs) {
      const candidate = `${dir}/${entry.binary}`;
      if (deps.exists(candidate)) {
        if (entry.kind === "wrapped-window") {
          // Wrapped windows are detected by file presence alone
          found = true;
          foundPath = candidate;
          break;
        } else {
          if (deps.isExecutable(candidate)) {
            found = true;
            foundPath = candidate;
            break;
          }
        }
      }
    }

    results.push({
      id: entry.id,
      found,
      path: foundPath,
    });
  }

  return results;
}
