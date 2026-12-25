import { useEffect, useState } from "react";
import type { BootstrapState, Fact } from "@faraday/protocol";

interface LearningProposal {
  id: string;
  title: string;
  evidence: string;
  suggestion: string;
  kind: "skill" | "rule" | "fact";
}
import { apiDelete, apiGet, apiPatch, apiPost } from "../api.ts";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, Card, EmptyState, Icon, SectionHeader, fmtDateTime, statusTone } from "../ui.tsx";
import { SkillsSettingsPanel } from "../HarnessPanels.tsx";

type Tab = "memory" | "knowledge" | "skills" | "learning";

export function LibraryPage({
  state,
  refresh,
  notify,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
}) {
  const [tab, setTab] = useState<Tab>("memory");
  const [search, setSearch] = useState("");
  const [factText, setFactText] = useState("");
  const [factScope, setFactScope] = useState<Fact["scope"]>("personal");
  const [docTitle, setDocTitle] = useState("");
  const [docBody, setDocBody] = useState("");
  const [skillName, setSkillName] = useState("");
  const [skillDesc, setSkillDesc] = useState("");
  const [skillBody, setSkillBody] = useState("");
  const [proposals, setProposals] = useState<LearningProposal[]>([]);
  const [leave, setLeave] = useState(false);

  useEffect(() => {
    if (tab !== "learning") return;
    apiGet<LearningProposal[]>("/learning")
      .then(setProposals)
      .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"));
  }, [tab, notify, state.sessions.length]);

  const filteredFacts = state.facts.filter((f) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return f.text.toLowerCase().includes(q) || f.scope.includes(q) || f.source.toLowerCase().includes(q);
  });

  const addFact = async () => {
    if (!factText.trim()) return;
    try {
      await apiPost("/facts", { text: factText.trim(), scope: factScope });
      setFactText("");
      await refresh();
      notify("Memory fact saved.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const shareFact = async (id: string, shared: boolean) => {
    try {
      await apiPatch(`/facts/${id}`, { shared });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const deleteFact = async (id: string) => {
    try {
      await apiDelete(`/facts/${id}`);
      await refresh();
      notify("Fact deleted.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const addDoc = async () => {
    if (!docTitle.trim() || !docBody.trim()) return;
    try {
      await apiPost("/knowledge", { title: docTitle.trim(), body: docBody.trim() });
      setDocTitle("");
      setDocBody("");
      await refresh();
      notify("Knowledge document added.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const addSkill = async () => {
    if (!skillName.trim() || !skillBody.trim()) return;
    try {
      await apiPost("/skills", { name: skillName.trim(), description: skillDesc.trim() || "Local skill", body: skillBody.trim() });
      setSkillName("");
      setSkillDesc("");
      setSkillBody("");
      await refresh();
      notify("Skill created as a draft. Test it before you activate it.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const skillAction = async (id: string, action: "test" | "activate" | "retire") => {
    try {
      await apiPost(`/skills/${id}/${action}`);
      await refresh();
      notify(`Skill ${action === "test" ? "tested" : action === "activate" ? "activated" : "retired"}.`, "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const exportMemory = async () => {
    try {
      const result = await apiPost<{ dir: string; facts: unknown[]; knowledge: unknown[] }>("/memory/export");
      notify(`Exported ${result.facts.length} fact(s) and ${result.knowledge.length} document(s) to ${result.dir}`, "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  return (
    <div className="fa-page">
      <SectionHeader
        eyebrow="What Faraday knows and reuses"
        title="Library"
        text="Memory facts, documents, tested skills and learn proposals. Nothing is remembered silently."
        actions={
          <Button variant="subtle" size="sm" onClick={() => void exportMemory()}>
            <Icon name="download" size={15} /> Export memory
          </Button>
        }
      />

      <div className="fa-tabs" role="tablist" aria-label="Library sections">
        {(
          [
            ["memory", `Memory ${state.facts.length}`],
            ["knowledge", `Knowledge ${state.knowledge.length}`],
            ["skills", `Skills ${state.skills.length}`],
            ["learning", `Learn${proposals.length ? ` ${proposals.length}` : ""}`],
          ] as const
        ).map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? "is-active" : ""} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>

      {tab === "memory" && (
        <div className="fa-two-col fa-two-col-wide-left">
          <div className="fa-stack">
            <Card
              title="Memory facts"
              subtitle="Small facts the agent may reuse. Secrets are refused at the door."
              actions={
                <div className="fa-search-box">
                  <Icon name="search" size={15} />
                  <input placeholder="Search facts" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search facts" />
                </div>
              }
            >
              {filteredFacts.length === 0 ? (
                state.facts.length === 0 ? (
                  <EmptyState icon="book" title="No facts yet" text="Add a preference, a project fact or a commitment. Facts can be deleted at any time." />
                ) : (
                  <EmptyState icon="search" title={`No facts match “${search.trim()}”`} text="Try a different word or clear the search." />
                )
              ) : (
                <div className="fa-fact-list">
                  {filteredFacts.map((fact) => (
                    <div className="fa-fact" key={fact.id}>
                      <div className="fa-fact-main">
                        <p>{fact.text}</p>
                        <div className="fa-chip-row">
                          <Badge tone={fact.scope === "commitment" ? "gold" : fact.scope === "procedural" ? "info" : "neutral"}>{fact.scope}</Badge>
                          <Badge tone={fact.privacy === "private" ? "info" : "neutral"}>{fact.privacy === "private" ? "this computer only" : "online models too"}</Badge>
                          <span className="fa-muted fa-small">source {fact.source} · {fmtDateTime(fact.createdAt)}</span>
                        </div>
                      </div>
                      <Button variant="subtle" size="sm" onClick={() => void shareFact(fact.id, fact.privacy === "private")}>
                        {fact.privacy === "private" ? "Share with online models" : "Keep on this computer"}
                      </Button>
                      <button type="button" className="fa-icon-button" title="Delete fact" onClick={() => void deleteFact(fact.id)}>
                        <Icon name="trash" size={15} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </Card>
          </div>
          <Card title="Add a fact" subtitle="The memory writer screens every fact for secrets before it saves it.">
            <label className="fa-field">
              <span>Fact</span>
              <textarea rows={4} value={factText} onChange={(e) => setFactText(e.target.value)} placeholder="e.g. I prefer small pull requests with tests." />
            </label>
            <label className="fa-field">
              <span>Scope</span>
              <select value={factScope} onChange={(e) => setFactScope(e.target.value as Fact["scope"])}>
                <option value="personal">Personal — about you</option>
                <option value="project">Project — about this workspace</option>
                <option value="procedural">Procedural — how you like work done</option>
                <option value="commitment">Commitment — something you promised</option>
                <option value="session">Session — for this conversation</option>
              </select>
            </label>
            <Button variant="primary" size="sm" onClick={() => void addFact()} disabled={!factText.trim()}>
              Save fact
            </Button>
            <p className="fa-small-note">Export writes USER.md, MEMORY.md and a JSON bundle into the data folder. You own the files.</p>
          </Card>
        </div>
      )}

      {tab === "knowledge" && (
        <div className="fa-two-col fa-two-col-wide-left">
          <Card title="Knowledge documents" subtitle={`${state.knowledge.length} document(s) available for retrieval.`}>
            {state.knowledge.length === 0 ? (
              <EmptyState icon="library" title="No documents yet" text="Add notes, specs or reference text. Search pulls matching passages into context." />
            ) : (
              <div className="fa-stack-sm">
                {state.knowledge.map((doc) => (
                  <details className="fa-artifact-card" key={doc.id}>
                    <summary>
                      <Badge tone="neutral">doc</Badge>
                      <strong>{doc.title}</strong>
                      <span className="fa-muted fa-small">{doc.source} · {fmtDateTime(doc.createdAt)}</span>
                    </summary>
                    <pre className="fa-preview">{doc.body}</pre>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() =>
                        void apiDelete(`/knowledge/${doc.id}`)
                          .then(() => refresh())
                          .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"))
                      }
                    >
                      Delete document
                    </Button>
                  </details>
                ))}
              </div>
            )}
          </Card>
          <Card title="Add a document" subtitle="Plain text. It stays in the local database.">
            <label className="fa-field">
              <span>Title</span>
              <input value={docTitle} onChange={(e) => setDocTitle(e.target.value)} placeholder="Release checklist" />
            </label>
            <label className="fa-field">
              <span>Body</span>
              <textarea rows={8} value={docBody} onChange={(e) => setDocBody(e.target.value)} placeholder="Write the reference text…" />
            </label>
            <Button variant="primary" size="sm" onClick={() => void addDoc()} disabled={!docTitle.trim() || !docBody.trim()}>
              Add document
            </Button>
          </Card>
        </div>
      )}

      {tab === "skills" && <SkillsSettingsPanel state={state} refresh={refresh} notify={notify} />}

      {tab === "learning" && (
        <Card title="Learn proposals" subtitle="Patterns from your own audit trail. Faraday suggests; you decide. Nothing is saved automatically.">
          {proposals.length === 0 ? (
            <EmptyState icon="spark" title="Nothing to propose yet" text="Use Faraday for a few turns and repeatable patterns will appear here as proposals." />
          ) : (
            <div className="fa-stack">
              {proposals.map((p, i) => (
                <article className="fa-proposal" key={i}>
                  <div className="fa-proposal-head">
                    <Icon name="spark" size={16} />
                    <strong>{p.title}</strong>
                    <Badge tone="neutral">proposal</Badge>
                  </div>
                  <p>{p.suggestion}</p>
                  <p className="fa-muted fa-small">Evidence: {p.evidence}</p>
                </article>
              ))}
            </div>
          )}
          <p className="fa-small-note">Learning is review-first. A proposal becomes a skill draft only when you choose to make it one.</p>
        </Card>
      )}
    </div>
  );
}
