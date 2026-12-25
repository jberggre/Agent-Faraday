import { useEffect, useState } from "react";
import type { AccessMode, BootstrapState, Depth, Grant, HealthReport, ThemeName } from "@faraday/protocol";
import { ACCESS_MODES, DEPTHS, THEMES } from "@faraday/protocol";
import { apiDelete, apiGet, apiPost, apiPut } from "../api.ts";
import { ApprovalCard } from "../ApprovalCard.tsx";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, Card, EmptyState, Icon, SectionHeader, fmtDateTime, statusTone, timeAgo } from "../ui.tsx";
import { HarnessSettingsPanel } from "../HarnessPanels.tsx";
import { ModelsTab } from "../setup/ModelsTab.tsx";
import type { CompanionAdvice } from "../Tutor.tsx";

const ACCESS_COPY: Record<AccessMode, { title: string; text: string }> = {
  ask: { title: "Ask first", text: "Every write, shell command, network call and external action waits for your approval." },
  auto: { title: "Auto", text: "Routine reversible writes and sandboxed commands run. High-risk, network, credentials and owner acts still ask." },
  full: { title: "Full", text: "A short-term mode for a task you fully trust. Protected files and sensitive actions still need you. Needs the typed phrase." },
};

const DEPTH_COPY: Record<Depth, string> = {
  guided: "Guided walks you through choices. Default access stays Ask.",
  standard: "Standard shows the main controls and keeps a record of what happened. Default access stays Ask.",
  expert: "Expert shows dense detail. New work starts with Auto access, which runs routine steps without asking. Full access still needs the phrase.",
};

const DEPTH_LABEL: Record<Depth, string> = { guided: "Guided", standard: "Standard", expert: "Expert" };

const THEME_LABEL: Record<ThemeName, string> = {
  "nebula-dark": "Nebula Dark — deep space blue, ember orange",
  "nebula-light": "Nebula Light — warm paper, ember orange",
  obsidian: "Obsidian — true dark, gold accents",
  slate: "Slate — cool grey, calm teal",
};

export type SettingsTab = "general" | "agent" | "models" | "safety" | "advanced";

const SETTINGS_TABS: Array<{ id: SettingsTab; label: string }> = [
  { id: "general", label: "General" },
  { id: "agent", label: "Agent" },
  { id: "models", label: "Models" },
  { id: "safety", label: "Safety" },
  { id: "advanced", label: "Advanced" },
];

export function ControlPage({
  state,
  refresh,
  notify,
  updatePreferences,
  requestFullAccess,
  openWizard,
  advice = "app",
  setAdvice,
  initialTab = "general",
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  updatePreferences: (patch: Record<string, unknown>, confirmFull?: string) => Promise<void>;
  requestFullAccess: () => void;
  openWizard?: () => void;
  advice?: CompanionAdvice;
  setAdvice?: (next: CompanionAdvice) => void;
  initialTab?: SettingsTab;
}) {
  const [tab, setTab] = useState<SettingsTab>(initialTab);
  const [grants, setGrants] = useState<Grant[]>([]);
  const [sandboxProof, setSandboxProof] = useState<{ proven: boolean; backend: string; detail: string; checks: Array<{ id: string; ok: boolean; detail: string }> } | null>(null);
  const [fenceText, setFenceText] = useState("");
  const [fenceResult, setFenceResult] = useState<{ blocked: boolean; reason: string; findings: Array<{ rule: string; kind: string; sample: string }> } | null>(null);
  const [fenceProof, setFenceProof] = useState<{ ok: boolean; canaries: Array<{ name: string; blocked: boolean; redacted: boolean; reasons: string[] }> } | null>(null);
  const [keywords, setKeywords] = useState(state.config.privacy.keywords.join(", "));
  const [privateProjects, setPrivateProjects] = useState(state.config.privacy.privateProjects.join(", "));
  const [health, setHealth] = useState<HealthReport | null>(null);
  const [opsResult, setOpsResult] = useState<string[] | null>(null);
  const [config, setConfig] = useState<Record<string, string> | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const loadGrants = () => {
    apiGet<Grant[]>("/grants")
      .then(setGrants)
      .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"));
  };
  useEffect(loadGrants, [notify]);

  useEffect(() => {
    setKeywords(state.config.privacy.keywords.join(", "));
    setPrivateProjects(state.config.privacy.privateProjects.join(", "));
  }, [state.config.privacy.keywords, state.config.privacy.privateProjects]);

  const savePreferences = async (patch: Record<string, unknown>) => {
    try {
      await updatePreferences(patch);
      notify("Setting saved.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const proveSandbox = async () => {
    setBusy("sandbox");
    try {
      const proof = await apiPost<{ proven: boolean; backend: string; detail: string; checks: Array<{ id: string; ok: boolean; detail: string }> }>("/sandbox/prove");
      setSandboxProof(proof);
      await refresh();
      notify(proof.proven ? "Sandbox check passed on this machine." : "Sandbox check did not pass. Autonomous mode stays off.", proof.proven ? "ok" : "error");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const checkFence = async () => {
    if (!fenceText.trim()) return;
    try {
      setFenceResult(await apiPost("/fence/check", { text: fenceText }));
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const proveFence = async () => {
    setBusy("fence");
    try {
      const result = await apiPost<{ ok: boolean; canaries: Array<{ name: string; blocked: boolean; redacted: boolean; reasons: string[] }> }>("/fence/prove");
      setFenceProof(result);
      await refresh();
      notify(result.ok ? "All safety-test items were blocked." : "One or more safety-test items got through.", result.ok ? "ok" : "error");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const savePrivacyChecks = async (checks: boolean) => {
    try {
      await apiPut("/privacy", { checks });
      await refresh();
      notify(checks ? "Privacy checks are on." : "Privacy checks are off.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const savePrivacy = async () => {
    try {
      await apiPut("/privacy", {
        keywords: keywords.split(",").map((s) => s.trim()).filter(Boolean),
        privateProjects: privateProjects.split(",").map((s) => s.trim()).filter(Boolean),
      });
      await refresh();
      notify("Privacy rules updated.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const revokeGrant = async (id: string) => {
    try {
      await apiDelete(`/grants/${id}`);
      await refresh();
      loadGrants();
      notify("Grant revoked.", "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const runHealth = async () => {
    try {
      const report = await apiGet<HealthReport>("/health");
      setHealth(report);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const runOp = async (kind: "check" | "backup" | "watchman") => {
    setBusy(kind);
    try {
      if (kind === "check") {
        const result = await apiPost<{ ok: boolean; checks: Array<{ id: string; ok: boolean; detail: string }> }>("/ops/check");
        setOpsResult([`System check: ${result.ok ? "all passed" : "problems found"}`, ...result.checks.map((c) => `${c.ok ? "OK  " : "FAIL"} ${c.id}: ${c.detail}`)]);
      } else if (kind === "backup") {
        const result = await apiPost<{ ok: boolean; path: string; bytes: number }>("/ops/backup");
        setOpsResult([`Backup written: ${result.path} (${result.bytes} bytes)`]);
      } else {
        const result = await apiPost<{ ok: boolean; checked: number; findings: Array<{ path: string; rule: string; sample: string }> }>("/ops/watchman");
        setOpsResult([`Safety scan checked ${result.checked} file(s); ${result.findings.length} issue(s) found.`,...result.findings.map((f) => `${f.path}: ${f.rule} (${f.sample})`)]);
      }
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(null);
    }
  };

  const loadConfig = async () => {
    try {
      const snapshot = await apiGet<{ files: Record<string, string> }>("/config");
      setConfig(snapshot.files);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const pending = state.approvals.filter((a) => a.status === "pending");
  const decided = state.approvals.filter((a) => a.status !== "pending").slice(0, 8);
  const monthStart = Math.floor(new Date(new Date().getFullYear(), new Date().getMonth(), 1).getTime() / 1000);
  const monthMetrics = state.metrics.filter((m) => m.at >= monthStart && m.kind === "model_call");
  const monthSpend = monthMetrics.reduce((s, m) => s + m.costUsd, 0);
  const totalCalls = state.metrics.filter((m) => m.kind === "model_call").length;
  const totalToolCalls = state.metrics.filter((m) => m.kind === "tool_call").length;
  const prefs = state.preferences;

  const general = tab === "general";
  const safety = tab === "safety";
  const advanced = tab === "advanced";

  return (
    <div className="fa-page">
      <SectionHeader title="Settings" text="Preferences, the agent, safety and advanced tools." />

      <div className="fa-seg fa-settings-tabs" role="tablist" aria-label="Settings sections">
        {SETTINGS_TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            className={`fa-seg-btn ${tab === item.id ? "is-active" : ""}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === "agent" && <HarnessSettingsPanel state={state} refresh={refresh} notify={notify} />}
      {tab === "models" && <ModelsTab onOpenWizard={() => openWizard?.()} />}

      <div className={`fa-control-grid ${general || tab === "agent" || tab === "models" ? "is-single" : ""}`}>
        <div className="fa-control-main">
          {safety && <>
          <Card title="Approval inbox" subtitle="Pending decisions across every session.">
            {pending.length === 0 ? (
              <EmptyState icon="check" title="No approvals pending" text="When the agent needs to write a file, run a command or contact the network, the request lands here." />
            ) : (
              <div className="fa-stack">
                {pending.map((a) => (
                  <ApprovalCard key={a.id} approvalId={a.id} state={state} refresh={refresh} notify={notify} />
                ))}
              </div>
            )}
            {decided.length > 0 && (
              <details className="fa-decided-list">
                <summary>Recent decisions ({decided.length})</summary>
                <div className="fa-stack-sm">
                  {decided.map((a) => (
                    <ApprovalCard key={a.id} approvalId={a.id} state={state} refresh={refresh} notify={notify} compact />
                  ))}
                </div>
              </details>
            )}
          </Card>

          <Card title="Permissions and rules" subtitle="One set of rules decides every action. A permission never covers a sensitive action.">
            <div className="fa-access-grid">
              {ACCESS_MODES.map((mode) => (
                <button
                  key={mode}
                  type="button"
                  className={`fa-access-card ${prefs.access === mode ? "is-active" : ""}`}
                  onClick={() => {
                    if (mode === "full") requestFullAccess();
                    else void savePreferences({ access: mode });
                  }}
                >
                  <span className="fa-access-title">
                    {ACCESS_COPY[mode].title}
                    {prefs.access === mode && <Badge tone={mode === "full" ? "gold" : mode === "auto" ? "warn" : "info"}>current</Badge>}
                  </span>
                  <span className="fa-access-text">{ACCESS_COPY[mode].text}</span>
                </button>
              ))}
            </div>
            <div className="fa-policy-grid">
              <div>
                <span className="fa-eyebrow">Always allowed</span>
                <ul className="fa-plain-list">
                  <li>Reading workspace files and listing folders</li>
                  <li>Memory search. Saving a memory, a reminder or a task from a chat is asked every time.</li>
                  <li>Planning and review without edits</li>
                </ul>
              </div>
              <div>
                <span className="fa-eyebrow">Always refused</span>
                <ul className="fa-plain-list">
                  <li>Protected files: <code className="fa-inline-code">.env</code> files, <code className="fa-inline-code">.git</code>, <code className="fa-inline-code">.ssh</code>, secret folders and files, key files (<code className="fa-inline-code">*.pem</code>, <code className="fa-inline-code">*.key</code>, <code className="fa-inline-code">*.p12</code>, <code className="fa-inline-code">*.pfx</code>), and <code className="fa-inline-code">id_rsa</code> / <code className="fa-inline-code">id_ed25519</code></li>
                  <li>Network in Private mode, or writes in Plan and Review modes</li>
                  <li>Sensitive actions: sending messages, spending money, publishing, passwords and keys, permanent deletes</li>
                </ul>
              </div>
            </div>
            <div className="fa-inline-note">
              <Icon name="shield" size={15} /> Full access is confirmed with a typed phrase and lasts for this tab only. Protected files and sensitive actions still stop.
            </div>
          </Card>

          <Card
            title="Permissions"
            subtitle="Wider approvals you chose. Revoke any time."
            actions={
              <Button variant="ghost" size="sm" onClick={loadGrants}>
                <Icon name="refresh" size={14} /> Refresh
              </Button>
            }
          >
            {grants.length === 0 ? (
              <EmptyState icon="key" title="No permissions active" text="Choose “Allow for session” or “Allow for project” on an approval to create a narrow permission." />
            ) : (
              <div className="fa-table-wrap">
                <table className="fa-table">
                  <thead>
                    <tr>
                      <th>Tool</th>
                      <th>Kind</th>
                      <th>Scope</th>
                      <th>Expires</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {grants.map((grant) => (
                      <tr key={grant.id}>
                        <td><code className="fa-inline-code">{grant.tool}</code></td>
                        <td>{grant.kind}</td>
                        <td>{grant.scope}</td>
                        <td className="fa-small">{grant.expiresAt ? fmtDateTime(grant.expiresAt) : "no expiry"}</td>
                        <td>
                          <Button variant="ghost" size="sm" onClick={() => void revokeGrant(grant.id)}>Revoke</Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card title="Privacy checks" subtitle="Checks content before it leaves this machine.">
            <div className="fa-switch-row">
              <div>
                <strong>Privacy checks</strong>
                <p className="fa-small-note">Off: Faraday still never sends secret files or API keys, and helpers run in a sandbox whenever your computer can provide one (each run says if it could not). On: it also keeps files and text that match your private keywords and private folders on this computer.</p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={state.config.privacy.checks}
                aria-label="Privacy checks"
                className={`fa-toggle ${state.config.privacy.checks ? "is-on" : ""}`}
                onClick={() => void savePrivacyChecks(!state.config.privacy.checks)}
              >
                <span className="fa-toggle-dot" />
              </button>
            </div>
            <div className="fa-fence-grid">
              <div>
                <label className="fa-field">
                  <span>Test text</span>
                  <textarea rows={4} value={fenceText} onChange={(e) => setFenceText(e.target.value)} placeholder="Paste a sample message, key or private note…" />
                </label>
                <div className="fa-form-actions">
                  <Button variant="primary" size="sm" onClick={() => void checkFence()} disabled={!fenceText.trim()}>
                    Check
                  </Button>
                  <Button variant="subtle" size="sm" onClick={() => void proveFence()} disabled={busy === "fence"}>
                    {busy === "fence" ? "Testing…" : "Run safety test"}
                  </Button>
                </div>
                {fenceResult && (
                  <div className={`fa-fence-result ${fenceResult.blocked ? "is-blocked" : "is-allowed"}`}>
                    <strong>{fenceResult.blocked ? "BLOCKED" : "ALLOWED"}</strong>
                    <p>{fenceResult.reason}</p>
                    {fenceResult.findings.map((f, i) => (
                      <code className="fa-inline-code" key={i}>{f.rule} ({f.kind}): {f.sample}</code>
                    ))}
                  </div>
                )}
                {fenceProof && (
                  <div className="fa-fence-result">
                    <strong>{fenceProof.ok ? "Safety test passed" : "Safety test failed"}</strong>
                    <ul className="fa-plain-list">
                      {fenceProof.canaries.map((c) => (
                        <li key={c.name}>{c.blocked ? "blocked" : c.redacted ? "redacted" : "got through"} — {c.name} {c.reasons.length ? `(${c.reasons.join(", ")})` : ""}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
              <div className="fa-stack-sm">
                <label className="fa-field">
                  <span>Private keywords (comma separated; used only when privacy checks are on)</span>
                  <input value={keywords} onChange={(e) => setKeywords(e.target.value)} placeholder="confidential, merger, salary" />
                </label>
                <label className="fa-field">
                  <span>Private project paths (comma separated; used only when privacy checks are on)</span>
                  <input value={privateProjects} onChange={(e) => setPrivateProjects(e.target.value)} placeholder="clients/acme, private" />
                </label>
                <Button variant="subtle" size="sm" onClick={() => void savePrivacy()}>
                  Save privacy rules
                </Button>
                <p className="fa-small-note">
                  Secret files are always left out, and key values are replaced with [REDACTED]. With privacy checks on, the fence also blocks matching keywords and private folders. It is a safety net, not a guarantee: review the approval before you allow a hosted request.
                </p>
              </div>
            </div>
            {state.fenceReceipts.length > 0 && (
              <details className="fa-decided-list">
                <summary>Privacy check records ({state.fenceReceipts.length})</summary>
                <div className="fa-table-wrap">
                  <table className="fa-table">
                    <thead>
                      <tr><th>When</th><th>Target</th><th>Reason</th></tr>
                    </thead>
                    <tbody>
                      {state.fenceReceipts.slice(0, 12).map((r) => (
                        <tr key={r.id}>
                          <td className="fa-small">{fmtDateTime(r.at)}</td>
                          <td><code className="fa-inline-code">{r.target}</code></td>
                          <td className="fa-small">{r.reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
          </Card>

          </>}
          {advanced && <>
          <Card title="Usage and cost" subtitle="Measured locally. Hosted caps apply before each call.">
            <div className="fa-stat-grid">
              <div className="fa-stat">
                <span className="fa-stat-label">Hosted spend this month</span>
                <strong>${monthSpend.toFixed(2)}</strong>
                <span className="fa-muted fa-small">of ${state.config.spend.monthlyCapUsd.toFixed(2)} cap</span>
              </div>
              <div className="fa-stat">
                <span className="fa-stat-label">Per-run cap</span>
                <strong>${state.config.spend.perRunCapUsd.toFixed(2)}</strong>
                <span className="fa-muted fa-small">hosted calls stop at cap</span>
              </div>
              <div className="fa-stat">
                <span className="fa-stat-label">Model calls (retained)</span>
                <strong>{totalCalls}</strong>
                <span className="fa-muted fa-small">shows the latest 200</span>
              </div>
              <div className="fa-stat">
                <span className="fa-stat-label">Tool calls (retained)</span>
                <strong>{totalToolCalls}</strong>
                <span className="fa-muted fa-small">local and sandboxed</span>
              </div>
            </div>
            <p className="fa-small-note">Local GPU minutes are not measured. Demo model calls cost $0.00.</p>
          </Card>

          <Card title="Operations"subtitle="Health check, backup, system check and safety scan.">
            <div className="fa-chip-row">
              <Button variant="subtle" size="sm" onClick={() => void runHealth()}>
                <Icon name="shield" size={14} /> Health check
              </Button>
              <Button variant="subtle" size="sm" onClick={() => void runOp("check")} disabled={busy === "check"}>
                <Icon name="cpu" size={14} /> System check
              </Button>
              <Button variant="subtle" size="sm" onClick={() => void runOp("backup")} disabled={busy === "backup"}>
                <Icon name="download" size={14} /> Backup database
              </Button>
              <Button variant="subtle" size="sm" onClick={() => void runOp("watchman")} disabled={busy === "watchman"}>
                <Icon name="eye" size={14} /> Safety scan
              </Button>
            </div>
            {health && (
              <div className="fa-result-panel">
                <div className="fa-result-head">
                  <strong>Health check: {health.ok ? "healthy" : "needs attention"}</strong>
                  <Badge tone={health.ok ? "ok" : "bad"}>{health.ok ? "all checks pass" : "see fixes"}</Badge>
                </div>
                {health.checks.map((check) => (
                  <div className={`fa-result-line ${check.ok ? "" : "is-bad"}`} key={check.id}>
                    <span>{check.ok ? "OK" : "FAIL"}</span>
                    <div>
                      <strong>{check.id}</strong> — {check.detail}
                      {!check.ok && check.fix && <p className="fa-small-note">Fix: {check.fix}</p>}
                    </div>
                  </div>
                ))}
              </div>
            )}
            {opsResult && (
              <div className="fa-result-panel">
                <pre className="fa-log">{opsResult.join("\n")}</pre>
              </div>
            )}
          </Card>

          <Card title="Settings files" subtitle="Four settings files in plain JSON text, kept in the data folder.">
            <div className="fa-chip-row">
              <Button variant="subtle" size="sm" onClick={() => void loadConfig()}>
                <Icon name="book" size={14} /> Show config files
              </Button>
            </div>
            {config &&
              Object.entries(config).map(([name, content]) => (
                <details className="fa-artifact-card" key={name}>
                  <summary>
                    <Badge tone="neutral">json</Badge>
                    <strong>{name}</strong>
                  </summary>
                  <pre className="fa-preview">{content}</pre>
                </details>
              ))}
          </Card>
          </>}
        </div>

        <div className="fa-control-side">
          {general && <>
          <Card title="Appearance and depth" subtitle="Depth sets defaults for new work.">
            <div className="fa-stack-sm">
              <span className="fa-eyebrow">How much detail</span>
              {DEPTHS.map((depth) => (
                <button
                  key={depth}
                  type="button"
                  className={`fa-depth-card ${prefs.depth === depth ? "is-active" : ""}`}
                  onClick={() => void savePreferences({ depth })}
                >
                  <span className="fa-depth-title">{DEPTH_LABEL[depth]}{prefs.depth === depth && <Badge tone="accent">current</Badge>}</span>
                  <span className="fa-access-text">{DEPTH_COPY[depth]}</span>
                </button>
              ))}
            </div>
            <div className="fa-stack-sm fa-settings-gap">
              <label className="fa-field">
                <span>Theme</span>
                <select value={prefs.theme} onChange={(e) => void savePreferences({ theme: e.target.value })}>
                  {THEMES.map((theme) => (
                    <option key={theme} value={theme}>{THEME_LABEL[theme]}</option>
                  ))}
                </select>
              </label>
              <div className="fa-switch-row">
                <div>
                  <strong>Reduced motion</strong>
                  <p className="fa-small-note">Stops the presence orb and ambient motion.</p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={prefs.reducedMotion}
                  aria-label="Reduced motion"
                  className={`fa-toggle ${prefs.reducedMotion ? "is-on" : ""}`}
                  onClick={() => void savePreferences({ reducedMotion: !prefs.reducedMotion })}
                >
                  <span className="fa-toggle-dot" />
                </button>
              </div>
              <label className="fa-field">
                <span>Presence companion</span>
                <select value={prefs.companion} onChange={(e) => void savePreferences({ companion: e.target.value })}>
                  <option value="nebula">Nebula (Faraday's eye)</option>
                  <option value="sparky">Sparky (the sun-buddy)</option>
                  <option value="vesper">Vesper (the owl)</option>
                </select>
              </label>
              <label className="fa-field">
                <span>Companion advice</span>
                <select value={advice} onChange={(e) => setAdvice?.(e.target.value as CompanionAdvice)}>
                  <option value="off">Off</option>
                  <option value="app">App tips</option>
                  <option value="code">Code tips</option>
                </select>
              </label>
              <p className="fa-small-note">The companion roams the screen on its own, follows your cursor and now and then says something. Advice picks what it talks about.</p>
              <div className="fa-switch-row">
                <div>
                  <strong>Guided tutor notes</strong>
                  <p className="fa-small-note">Explains each step for Guided depth.</p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={prefs.tutor}
                  aria-label="Guided tutor notes"
                  className={`fa-toggle ${prefs.tutor ? "is-on" : ""}`}
                  onClick={() => void savePreferences({ tutor: !prefs.tutor })}
                >
                  <span className="fa-toggle-dot" />
                </button>
              </div>
            </div>
          </Card>
          </>}
          {safety && <>
          <Card title="Sandbox" subtitle="Real isolation check on this machine.">
            <div className="fa-kv-list">
              <div><span className="fa-kv-label">Backend</span><Badge tone={state.server.sandbox.proven ? "ok" : "warn"}>{state.server.sandbox.backend}</Badge></div>
              <div><span className="fa-kv-label">Status</span><span>{state.server.sandbox.proven ? "Verified here" : "Not verified"}</span></div>
              <div><span className="fa-kv-label">Detail</span><span className="fa-small">{state.server.sandbox.detail}</span></div>
            </div>
            <p className="fa-small-note">Autonomous mode stays off if the sandbox check fails. Changes to files run inside the sandbox; read-only tools do not.</p>
            <Button variant="subtle" size="sm" onClick={() => void proveSandbox()} disabled={busy === "sandbox"}>
              <Icon name="shield" size={14} /> {busy === "sandbox" ? "Testing…" : "Test sandbox now"}
            </Button>
            {sandboxProof && (
              <div className="fa-result-panel">
                <div className="fa-result-head">
                  <strong>{sandboxProof.backend}: {sandboxProof.proven ? "passed" : "not passed"}</strong>
                  <Badge tone={sandboxProof.proven ? "ok" : "bad"}>{sandboxProof.proven ? "pass" : "fail"}</Badge>
                </div>
                <p className="fa-small-note">{sandboxProof.detail}</p>
                {sandboxProof.checks.map((check) => (
                  <div className={`fa-result-line ${check.ok ? "" : "is-bad"}`} key={check.id}>
                    <span>{check.ok ? "ok" : "fail"}</span>
                    <div><strong>{check.id}</strong> — {check.detail}</div>
                  </div>
                ))}
              </div>
            )}
          </Card>
          </>}
          {advanced && <>
          <Card title="Audit trail" subtitle="A permanent log of decisions, runs and settings changes. Entries cannot be edited.">
            <div className="fa-audit-list">
              {state.audit.slice(0, 40).map((entry) => (
                <div className="fa-audit-row" key={entry.seq}>
                  <span className="fa-audit-kind">{entry.kind}</span>
                  <span className="fa-audit-summary">{entry.summary}</span>
                  <span className="fa-muted fa-small fa-nowrap">{timeAgo(entry.at)}</span>
                </div>
              ))}
            </div>
            <p className="fa-small-note">The activity log includes approvals, permissions, privacy checks, settings, jobs and messages you approve. Seq {state.audit[0]?.seq ?? 0} is newest.</p>
          </Card>
          </>}
        </div>
      </div>
    </div>
  );
}
