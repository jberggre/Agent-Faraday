// Shared shapes for proactive help: facts Faraday noticed, ideas built on them, and the draft each idea can carry.

/** What Faraday can look at. Each one can be switched off. */
export const SOURCES = [
  { id: "computer", label: "This computer", reads: "Failed services and scheduled jobs, disk space, pending restarts" },
  { id: "projects", label: "Your projects", reads: "Names, dates, unsaved changes and recent change titles in projects added to Faraday" },
  { id: "history", label: "Your work with Faraday", reads: "Your requests, the last answers, failures and unanswered approvals" },
  { id: "dates", label: "Dates", reads: "Upcoming holidays" },
  { id: "documents", label: "Your files", reads: "Documents, notes, spreadsheets and PDFs, a few at a time and the newest first. Never photos, passwords, keys or browser logins" },
  { id: "facts", label: "Saved facts", reads: "What you have confirmed, such as your printer" },
] as const;
export type SourceId = (typeof SOURCES)[number]["id"];

/** One short fact with a stable key, so the same situation is recognized the next day. */
export interface Observation {
  key: string;
  source: SourceId;
  text: string;
  /** Folder of the project the fact is about, when there is one. */
  project?: string;
  /** For a request: when it was made, in seconds. */
  at?: number;
  /** Finished work this fact knows of. Used to check whether an idea is already done. */
  done?: Array<{ at: number; text: string }>;
}

/** How a draft is made. "none" means the idea is only proposed. */
export type Maker = "none" | "files" | "code" | "design";

export type SuggestionStatus = "proposed" | "drafting" | "ready" | "failed" | "snoozed" | "never" | "used" | "discarded" | "expired";

export interface Suggestion {
  id: string;
  topic: string;
  area: string;
  title: string;
  why: string;
  offer: string;
  maker: Maker;
  project: string | null;
  /** Keys of the facts the idea rests on, and their text as it was. */
  factKeys: string[];
  facts: string[];
  score: number;
  /** Good enough to draft before being asked. It only happens when the owner has turned that on for this kind of work. */
  autoDraft: boolean;
  status: SuggestionStatus;
  note: string;
  draftDir: string | null;
  sessionId: string | null;
  createdAt: number;
  snoozedUntil: number | null;
  updatedAt: number;
}

export interface ScanResult {
  at: number;
  outcome: "ideas" | "nothing" | "skipped";
  detail: string;
}

export type ChatMessage = { role: "system" | "user" | "assistant"; content: string };
export type Chat = (messages: ChatMessage[]) => Promise<string>;
