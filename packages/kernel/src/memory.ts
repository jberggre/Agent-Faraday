// Memory, knowledge and learning proposals with sources, consent and export.

import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Fact, KnowledgeDoc } from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import { policyOf, screenStoredText } from "./fenceFloor.ts";
import type { ConfigStore } from "./config.ts";
import { hideSecrets } from "./reach.ts";
import type { Store } from "./store.ts";

export interface LearningProposal {
  id: string;
  title: string;
  evidence: string;
  suggestion: string;
  kind: "skill" | "rule" | "fact";
}

/** Short names for a password, which only count with a number after them: "PIN is 4821", but not "pin the notes". */
const SHORT_SECRET = /\b(pins?|pwd|pw|pass ?codes?|passwords|passphrases)\b[^.\n]{0,20}?(\bis\b|\bare\b|=|:)[ \t]*[^\s]*\d/i;

export class MemoryService {
  readonly store: Store;
  readonly config: ConfigStore;

  constructor(store: Store, config: ConfigStore) {
    this.store = store;
    this.config = config;
  }

  /** Why this text would not be kept, or null. The words never quote it. */
  refusal(text: string): string | null {
    const fence = screenStoredText(policyOf(this.config.config.privacy), text);
    if (fence.blocked) return `This looks like a secret or private keyword and was not saved: ${fence.reason}`;
    // The patterns above know keys and "password=". This also knows how people write passwords down.
    return hideSecrets(text) !== text || SHORT_SECRET.test(text) ? "This looks like a password or key and was not saved." : null;
  }

  addFact(input: { text: string; scope?: Fact["scope"]; source?: string; workspaceId?: string; confidence?: number; private?: boolean }): Fact {
    const text = input.text.trim();
    if (!text) throw new Error("A fact needs text.");
    if (text.length > 2000) throw new Error("A fact is limited to 2,000 characters.");
    const refused = this.refusal(text);
    if (refused) throw new Error(refused);
    const fence = screenStoredText(policyOf(this.config.config.privacy), text);
    const scope: Fact["scope"] = input.scope ?? "project";
    const allowed: Fact["scope"][] = ["personal", "project", "session", "procedural", "commitment"];
    if (!allowed.includes(scope)) throw new Error("Unknown memory scope.");
    const fact: Fact = {
      id: newId("fact"),
      scope,
      workspaceId: input.workspaceId,
      text,
      source: input.source ?? "owner",
      confidence: typeof input.confidence === "number" ? Math.max(0, Math.min(1, input.confidence)) : 0.8,
      privacy: input.private || fence.findings.length > 0 ? "private" : "public",
      createdAt: nowUnix(),
    };
    this.store.addFact(fact);
    // The words stay out of the audit log, which is kept after the fact is deleted.
    this.store.appendAudit("memory.add", `Saved a ${scope} fact`, { data: { factId: fact.id } });
    return fact;
  }

  /** The owner's own choice, made in the memory list: whether online models may be given a fact. */
  shareFact(id: string, shared: boolean): Fact | null {
    const fact = this.store.listFacts(10_000).find((entry) => entry.id === id);
    if (!fact) return null;
    if (shared) {
      const fence = screenStoredText(policyOf(this.config.config.privacy), fact.text);
      if (fence.blocked || fence.findings.length > 0) throw new Error("This looks like a secret or private keyword, so it cannot be given to online models.");
    }
    const privacy = shared ? "public" : "private";
    this.store.setFactPrivacy(id, privacy);
    this.store.appendAudit("memory.share", `${shared ? "Shared a fact with online models" : "Kept a fact on this computer"}`, { data: { factId: id } });
    return { ...fact, privacy };
  }

  search(query: string): Fact[] {
    return this.store.searchFacts(query.trim());
  }

  /** `local` is false when a model that runs online asks: it does not get facts marked private. */
  searchText(query: string, local = true): string {
    const facts = this.search(query).filter((fact) => local || fact.privacy !== "private");
    if (facts.length === 0) return "No matching memory.";
    return facts
      .map((fact) => `- [${fact.scope}] ${fact.text} (source: ${fact.source}, confidence: ${fact.confidence})`)
      .join("\n");
  }

  listKnowledge(): KnowledgeDoc[] {
    return this.store.listKnowledge();
  }

  addKnowledge(input: { title: string; body: string; source?: string }): KnowledgeDoc {
    const title = input.title.trim();
    const body = input.body.trim();
    if (!title || !body) throw new Error("A document needs a title and body.");
    const doc: KnowledgeDoc = {
      id: newId("doc"),
      title,
      body: body.slice(0, 200_000),
      source: input.source ?? "owner",
      createdAt: nowUnix(),
    };
    this.store.addKnowledge(doc);
    this.store.appendAudit("knowledge.add", `Added knowledge document: ${title}`, { data: { docId: doc.id } });
    return doc;
  }

  exportAll(): { exportedAt: number; facts: Fact[]; knowledge: KnowledgeDoc[]; files: Record<string, string>; dir?: string } {
    const facts = this.store.listFacts(1000);
    const knowledge = this.store.listKnowledge(1000);
    const personal = facts.filter((f) => f.scope === "personal");
    const other = facts.filter((f) => f.scope !== "personal");
    const userMd = [
      "# USER — how I work",
      "",
      ...personal.map((f) => `- ${f.text} (source: ${f.source})`),
      "",
    ].join("\n");
    const memoryMd = [
      "# MEMORY — projects, procedures and commitments",
      "",
      ...other.map((f) => `- [${f.scope}] ${f.text} (source: ${f.source})`),
      "",
    ].join("\n");
    const dir = join(this.config.dataDir, "exports");
    mkdirSync(dir, { recursive: true });
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    const exportDir = join(dir, `memory-${stamp}`);
    mkdirSync(exportDir, { recursive: true });
    writeFileSync(join(exportDir, "USER.md"), userMd, "utf8");
    writeFileSync(join(exportDir, "MEMORY.md"), memoryMd, "utf8");
    writeFileSync(join(exportDir, "memory.json"), JSON.stringify({ exportedAt: nowUnix(), facts, knowledge }, null, 2), "utf8");
    this.store.appendAudit("memory.export", `Exported ${facts.length} facts and ${knowledge.length} documents`, { data: { dir: exportDir } });
    return {
      exportedAt: nowUnix(),
      facts,
      knowledge,
      files: { "USER.md": userMd, "MEMORY.md": memoryMd },
      dir: exportDir,
    };
  }

  learningProposals(): LearningProposal[] {
    const proposals: LearningProposal[] = [];
    const runs = this.store.listRuns(50);
    const skills = this.store.listSkills();
    const verify = skills.find((s) => s.name === "verify-change");
    if (verify?.status !== "active") {
      proposals.push({
        id: "learn_verify_change",
        title: "Activate the verify-change skill",
        evidence: verify
          ? `Changes should end in a check. verify-change is ${verify.status}, not active.`
          : "Changes should end in a check. No verify-change skill is installed.",
        suggestion: verify
          ? "Activate verify-change so every Build turn ends with a named check."
          : "Add, test and activate a verify-change skill so every Build turn ends with a named check.",
        kind: "skill",
      });
    }
    const failed = runs.filter((r) => r.status === "failed");
    if (failed.length > 0) {
      proposals.push({
        id: "learn_failed_runs",
        title: `${failed.length} run(s) failed and may need a smaller brief`,
        evidence: failed
          .slice(0, 3)
          .map((r) => `${r.id}: ${r.error ?? "no reason recorded"}`)
          .join("; "),
        suggestion: "Review the failure reason before retrying. Add a project rule if the same cause repeats.",
        kind: "rule",
      });
    }
    const checkedRuns = new Set(this.store.listChecks().map((c) => c.runId));
    const unchecked = runs.filter((r) => r.status === "done" && !checkedRuns.has(r.id));
    if (unchecked.length > 0) {
      proposals.push({
        id: "learn_unchecked",
        title: "Some finished runs had no check",
        evidence: `${unchecked.length} finished run(s) recorded no check.`,
        suggestion: "Use run_check at the end of a Build turn so done means checked.",
        kind: "rule",
      });
    }
    return proposals;
  }
}
