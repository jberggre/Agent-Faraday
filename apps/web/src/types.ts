import type {
  Approval,
  Artifact,
  CheckRecord,
  FaradayEvent,
  OwnerQuestion,
  RunRecord,
  SessionRecord,
} from "@faraday/protocol";

export type Page = "today" | "work" | "fleet" | "library" | "automate" | "connect" | "control";

export interface SessionDetail {
  session: SessionRecord;
  events: FaradayEvent[];
  runs: RunRecord[];
  artifacts: Artifact[];
  checks: CheckRecord[];
  approvals: Approval[];
  questions?: OwnerQuestion[];
  planId?: string;
  /** Ids of the attached files Faraday still keeps for this chat. */
  attachments?: string[];
}

export type NotifyFn = (message: string, kind?: "ok" | "error" | "info") => void;

export interface PageProps {
  refresh: () => Promise<void>;
  notify: NotifyFn;
  openSession?: (id: string) => void;
}
