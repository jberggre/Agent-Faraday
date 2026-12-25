// Read-only cross-session search over sessions and events tables.
// Never modifies schema or PRAGMA user_version.

import type { DatabaseSync } from "node:sqlite";
import { scrubSecrets } from "./secretScrub.ts";

export interface SessionSearchOptions {
  limit?: number;
  snippetLength?: number;
  workspaceId?: string;
  extraSecrets?: string[];
}

export interface SessionSearchHit {
  sessionId: string;
  workspaceId: string;
  title: string;
  updatedAt: number;
  matchKind: "title" | "message";
  snippet: string;
  seq?: number;
}

const DEFAULT_LIMIT = 20;
const MAX_LIMIT = 100;
const DEFAULT_SNIPPET_LEN = 180;
const MIN_SNIPPET_LEN = 40;
const MAX_SNIPPET_LEN = 500;

function escapeLike(value: string): string {
  return value.replace(/[\\%_]/g, "\\$&");
}

function clamp(value: number | undefined, fallback: number, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.max(min, Math.min(max, Math.floor(value)));
}

function existingTables(db: DatabaseSync): Set<string> {
  const rows = db
    .prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('sessions', 'events')")
    .all() as Array<{ name: string }>;
  return new Set(rows.map((row) => String(row.name)));
}

function extractTextFromEventData(raw: string): string {
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (typeof parsed === "string") return parsed;
    if (parsed && typeof parsed === "object") {
      const obj = parsed as Record<string, unknown>;
      for (const key of ["text", "content", "message", "summary", "body", "prompt"]) {
        if (typeof obj[key] === "string" && obj[key].length > 0) return obj[key];
      }
      return "";
    }
  } catch {
    // Fall back to raw text if event data is not valid JSON.
  }
  return raw;
}

function buildSnippet(text: string, queryLower: string, maxLen: number, extraSecrets: string[]): string {
  const scrubbed = scrubSecrets(text.replace(/\s+/g, " ").trim(), extraSecrets);
  if (scrubbed.length <= maxLen) return scrubbed;
  const idx = scrubbed.toLowerCase().indexOf(queryLower);
  if (idx < 0) return `${scrubbed.slice(0, maxLen - 1)}…`;
  const half = Math.floor((maxLen - queryLower.length) / 2);
  const start = Math.max(0, idx - half);
  const end = Math.min(scrubbed.length, start + maxLen);
  const prefix = start > 0 ? "…" : "";
  const suffix = end < scrubbed.length ? "…" : "";
  return `${prefix}${scrubbed.slice(start, end)}${suffix}`;
}

export function searchSessions(
  db: DatabaseSync,
  query: string,
  options: SessionSearchOptions = {},
): SessionSearchHit[] {
  const trimmed = query.trim();
  if (!trimmed) return [];

  const tables = existingTables(db);
  if (!tables.has("sessions")) return [];

  const limit = clamp(options.limit, DEFAULT_LIMIT, 1, MAX_LIMIT);
  const snippetLen = clamp(options.snippetLength, DEFAULT_SNIPPET_LEN, MIN_SNIPPET_LEN, MAX_SNIPPET_LEN);
  const extraSecrets = options.extraSecrets ?? [];
  const queryLower = trimmed.toLowerCase();
  const pattern = `%${escapeLike(queryLower)}%`;

  const hits: SessionSearchHit[] = [];
  const seen = new Set<string>();

  const titleSql = options.workspaceId
    ? `SELECT id, workspace_id, title, updated_at, last_message
       FROM sessions
       WHERE workspace_id = ? AND (LOWER(title) LIKE ? ESCAPE '\\' OR LOWER(COALESCE(last_message, '')) LIKE ? ESCAPE '\\')
       ORDER BY updated_at DESC
       LIMIT ?`
    : `SELECT id, workspace_id, title, updated_at, last_message
       FROM sessions
       WHERE LOWER(title) LIKE ? ESCAPE '\\' OR LOWER(COALESCE(last_message, '')) LIKE ? ESCAPE '\\'
       ORDER BY updated_at DESC
       LIMIT ?`;

  const titleParams = options.workspaceId
    ? [options.workspaceId, pattern, pattern, limit]
    : [pattern, pattern, limit];

  const sessionRows = db.prepare(titleSql).all(...titleParams) as Array<{
    id: string;
    workspace_id: string;
    title: string;
    updated_at: number;
    last_message: string | null;
  }>;

  for (const row of sessionRows) {
    const titleMatched = String(row.title).toLowerCase().includes(queryLower);
    const sourceText = titleMatched ? String(row.title) : String(row.last_message ?? row.title);
    seen.add(String(row.id));
    hits.push({
      sessionId: String(row.id),
      workspaceId: String(row.workspace_id),
      title: scrubSecrets(String(row.title), extraSecrets),
      updatedAt: Number(row.updated_at),
      matchKind: titleMatched ? "title" : "message",
      snippet: buildSnippet(sourceText, queryLower, snippetLen, extraSecrets),
    });
    if (hits.length >= limit) return hits;
  }

  if (!tables.has("events")) return hits;

  const eventSql = options.workspaceId
    ? `SELECT e.session_id, e.seq, e.data, s.workspace_id, s.title, s.updated_at
       FROM events e
       JOIN sessions s ON s.id = e.session_id
       WHERE s.workspace_id = ? AND LOWER(e.data) LIKE ? ESCAPE '\\'
       ORDER BY e.at DESC, e.seq DESC`
    : `SELECT e.session_id, e.seq, e.data, s.workspace_id, s.title, s.updated_at
       FROM events e
       JOIN sessions s ON s.id = e.session_id
       WHERE LOWER(e.data) LIKE ? ESCAPE '\\'
       ORDER BY e.at DESC, e.seq DESC`;

  const eventParams = options.workspaceId
    ? [options.workspaceId, pattern]
    : [pattern];

  const eventIter = db.prepare(eventSql).iterate(...eventParams) as Iterable<{
    session_id: string;
    seq: number;
    data: string;
    workspace_id: string;
    title: string;
    updated_at: number;
  }>;

  for (const row of eventIter) {
    const sessionId = String(row.session_id);
    if (seen.has(sessionId)) continue;
    const extracted = extractTextFromEventData(String(row.data));
    if (!extracted || !extracted.toLowerCase().includes(queryLower)) continue;
    seen.add(sessionId);
    hits.push({
      sessionId,
      workspaceId: String(row.workspace_id),
      title: scrubSecrets(String(row.title), extraSecrets),
      updatedAt: Number(row.updated_at),
      matchKind: "message",
      snippet: buildSnippet(extracted, queryLower, snippetLen, extraSecrets),
      seq: Number(row.seq),
    });
    if (hits.length >= limit) break;
  }

  return hits;
}
