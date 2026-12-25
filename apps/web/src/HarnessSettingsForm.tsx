import { useEffect, useMemo, useState } from "react";
import type { AccessMode, BootstrapState, HarnessSettings, RouteName, RunMode } from "@faraday/protocol";
import {
  ACCESS_MODES,
  DEFAULT_HARNESS,
  FULL_ACCESS_PHRASE,
  HARNESS_BOOLEAN_KEYS,
  HARNESS_KEYS,
  HARNESS_NUMBER_LIMITS,
  ROUTES,
  RUN_MODES,
  validateHarnessPatch,
} from "@faraday/protocol";
import { apiPut } from "./api.ts";
import type { NotifyFn } from "./types.ts";
import { Button, Card, Icon, Toggle } from "./ui.tsx";

// Human labels for every option the protocol allows. The Record types force a
// label for each new option, so the form cannot silently fall behind the daemon.
const MODE_LABELS: Record<RunMode, { label: string; help: string }> = {
  build: { label: "Build", help: "Reads and changes files, running checks as access allows." },
  plan: { label: "Plan", help: "Read-only. Produces a plan and no edits." },
  review: { label: "Review", help: "Read-only. Critiques code and reports findings." },
  ask: { label: "Ask", help: "Read-only. Answers questions about the workspace." },
  research: { label: "Research", help: "Gathers and summarizes information." },
};

const ROUTE_LABELS: Record<RouteName, { label: string; help: string }> = {
  auto: { label: "Auto", help: "Picks a route from your rules." },
  deep: { label: "Deep", help: "Strongest model for hard reasoning." },
  fast: { label: "Fast", help: "Quicker, lighter model." },
  private: { label: "Private", help: "Stays on this machine." },
};

const ACCESS_LABELS: Record<AccessMode, { label: string; help: string }> = {
  ask: { label: "Ask first", help: "Asks before any file change or command. Reads are free." },
  auto: { label: "Auto", help: "Allows routine reversible writes and sandboxed commands; asks for the rest." },
  full: { label: "Full", help: "Allows everything inside the workspace without asking. Sensitive actions still ask." },
};

// Settings that change what runs without asking. They stay locked until unlocked, and a change needs a confirmation tick.
const RISKY: Partial<Record<keyof HarnessSettings, string>> = {
  defaultAccess: "Access decides what runs without asking. Auto and Full let the agent act on its own inside the workspace.",
  missionMaxTurns: "Raises how many turns a mission may take before it stops, with no check-in from you.",
  missionMaxMinutes: "Raises how long a mission may run unattended.",
  loopMaxIterations: "Raises how many passes a loop may make unattended.",
  loopMaxMinutes: "Raises how long a loop may run unattended.",
};

type FieldDef =
  | { key: "defaultMode" | "defaultRoute" | "defaultAccess"; label: string; help: string; kind: "choice" }
  | { key: keyof typeof HARNESS_NUMBER_LIMITS; label: string; help: string; kind: "number"; unit?: string }
  | { key: (typeof HARNESS_BOOLEAN_KEYS)[number]; label: string; help: string; kind: "toggle" };

const FIELDS: FieldDef[] = [
  { key: "defaultMode", label: "Default mode", help: "Mode new runs start in.", kind: "choice" },
  { key: "defaultRoute", label: "Default route", help: "Which model route new runs start on.", kind: "choice" },
  { key: "defaultAccess", label: "Default access", help: "How much runs may do without asking.", kind: "choice" },
  { key: "maxSteps", label: "Max steps per turn", help: "Tool steps one turn may take.", kind: "number" },
  { key: "turnTimeoutMs", label: "Turn timeout", help: "Stops a turn that runs too long.", kind: "number", unit: "min" },
  { key: "checkinSeconds", label: "Progress report interval", help: "How often long runs report progress back to you.", kind: "number", unit: "s" },
  { key: "missionMaxTurns", label: "Max steps per mission", help: "Turns allowed for one mission.", kind: "number" },
  { key: "missionMaxMinutes", label: "Mission max minutes", help: "Minutes allowed for one mission.", kind: "number", unit: "min" },
  { key: "loopMaxIterations", label: "Max passes per loop", help: "Passes allowed for one loop.", kind: "number" },
  { key: "loopMaxMinutes", label: "Loop max minutes", help: "Minutes allowed for one loop.", kind: "number", unit: "min" },
  { key: "compactionThreshold", label: "Summary trigger", help: "How full the memory window gets before older messages are summarized. 0.8 means 80% full.", kind: "number" },
  { key: "helperConcurrency", label: "Helpers running at once", help: "Helpers that may run at the same time.", kind: "number" },
  { key: "skillAutoLoad", label: "Load skills automatically", help: "Add matching active skills to the agent's memory on its own.", kind: "toggle" },
  { key: "notifications", label: "Notifications", help: "Desktop notices when Faraday needs you, has a suggestion, or finishes a long or scheduled job.", kind: "toggle" },
  { key: "safetyCopy", label: "Daily safety copy", help: "Keeps a copy of chats and settings for the last five days, inside Faraday's data folder.", kind: "toggle" },
];

// The daemon stores the turn timeout in ms; the form shows and edits minutes.
const MS_PER_MINUTE = 60_000;
const MINUTE_KEYS = new Set<keyof HarnessSettings>(["turnTimeoutMs"]);

// Less-used knobs, folded under "More options" so the Agent tab stays short.
const MORE_KEYS = new Set<keyof HarnessSettings>([
  "checkinSeconds",
  "missionMaxTurns",
  "missionMaxMinutes",
  "loopMaxIterations",
  "loopMaxMinutes",
  "compactionThreshold",
]);

type Draft = Record<keyof HarnessSettings, string | boolean>;

function toDraftValue(key: keyof HarnessSettings, value: HarnessSettings[keyof HarnessSettings]): string | boolean {
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return String(MINUTE_KEYS.has(key) ? value / MS_PER_MINUTE : value);
  return value;
}

function toDraft(settings: HarnessSettings): Draft {
  const draft = {} as Draft;
  for (const key of HARNESS_KEYS) draft[key] = toDraftValue(key, settings[key]);
  return draft;
}

function fromDraft(draft: Draft, key: keyof HarnessSettings): HarnessSettings[keyof HarnessSettings] {
  const value = draft[key];
  if (typeof value === "boolean") return value;
  if (MINUTE_KEYS.has(key)) return value.trim() === "" ? Number.NaN : Math.round(Number(value) * MS_PER_MINUTE);
  if (key in HARNESS_NUMBER_LIMITS) return value.trim() === "" ? Number.NaN : Number(value);
  return value as never;
}

function roundForText(n: number): string {
  return String(Math.round(n * 100) / 100);
}

function errText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function HarnessSettingsPanel({
  state,
  refresh,
  notify,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
}) {
  const saved = state.config.harness;
  const [draft, setDraft] = useState<Draft>(() => toDraft(saved));
  const [unlocked, setUnlocked] = useState<Set<string>>(() => new Set());
  const [confirmed, setConfirmed] = useState<Set<string>>(() => new Set());
  const [confirmFull, setConfirmFull] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setDraft(toDraft(saved));
    setConfirmed(new Set());
  }, [saved]);

  // Changed fields, converted to the types the daemon expects.
  const changed = useMemo(() => {
    const patch: Partial<Record<keyof HarnessSettings, HarnessSettings[keyof HarnessSettings]>> = {};
    for (const key of HARNESS_KEYS) {
      const next = fromDraft(draft, key);
      if (next !== saved[key]) patch[key] = next;
    }
    return patch;
  }, [draft, saved]);
  const changedKeys = Object.keys(changed) as Array<keyof HarnessSettings>;

  // Per-field problems, from the same validator the daemon runs.
  const fieldErrors = useMemo(() => {
    const out: Partial<Record<keyof HarnessSettings, string>> = {};
    for (const key of HARNESS_KEYS) {
      const errors = validateHarnessPatch({ [key]: fromDraft(draft, key) });
      if (errors.length > 0) out[key] = errors[0];
    }
    return out;
  }, [draft]);

  const riskyChanged = changedKeys.filter((key) => RISKY[key]);
  const unconfirmedRisky = riskyChanged.filter((key) => !confirmed.has(key));
  const fullChosen = draft.defaultAccess === "full";
  const fullNeedsPhrase = fullChosen && saved.defaultAccess !== "full";
  const hasErrors = Object.keys(fieldErrors).length > 0;
  const canSave =
    !busy && changedKeys.length > 0 && !hasErrors && unconfirmedRisky.length === 0 && (!fullNeedsPhrase || confirmFull.trim() === FULL_ACCESS_PHRASE);

  const setField = (key: keyof HarnessSettings, value: string | boolean) => setDraft((prev) => ({ ...prev, [key]: value }));

  const toggleUnlock = (key: string) =>
    setUnlocked((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  // Locking again also drops any unsaved edit to that field, so nothing sneaks through unconfirmed.
  const lockAgain = (key: keyof HarnessSettings) => {
    setDraft((prev) => ({ ...prev, [key]: toDraft(saved)[key] }));
    setUnlocked((prev) => {
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
    toggleConfirm(key, false);
  };

  const toggleConfirm = (key: string, on: boolean) =>
    setConfirmed((prev) => {
      const next = new Set(prev);
      if (on) next.add(key);
      else next.delete(key);
      return next;
    });

  const save = async () => {
    setBusy(true);
    try {
      const patch: Record<string, unknown> = {};
      for (const key of changedKeys) patch[key] = changed[key];
      await apiPut("/harness", { patch, confirmFull: fullNeedsPhrase ? confirmFull : undefined });
      setConfirmFull("");
      setUnlocked(new Set());
      setConfirmed(new Set());
      await refresh();
      notify("Agent settings saved.", "ok");
    } catch (error) {
      notify(errText(error), "error");
    } finally {
      setBusy(false);
    }
  };

  const resetField = (key: keyof HarnessSettings) => setField(key, toDraftValue(key, DEFAULT_HARNESS[key]));

  const resetAll = () => setDraft(toDraft(DEFAULT_HARNESS));

  const renderField = (field: FieldDef) => {
    if (field.kind === "choice") return renderChoice(field);
    if (field.kind === "number") return renderNumber(field);
    return renderToggle(field);
  };

  const renderChoice = (field: Extract<FieldDef, { kind: "choice" }>) => {
    const key = field.key;
    const risky = Boolean(RISKY[key]);
    const locked = risky && !unlocked.has(key);
    const value = String(draft[key]);
    const options: Array<{ value: string; label: string; help: string }> =
      key === "defaultMode"
        ? RUN_MODES.map((v) => ({ value: v, ...MODE_LABELS[v] }))
        : key === "defaultRoute"
          ? ROUTES.map((v) => ({ value: v, ...ROUTE_LABELS[v] }))
          : ACCESS_MODES.map((v) => ({ value: v, ...ACCESS_LABELS[v] }));
    const selected = options.find((o) => o.value === value);

    return (
      <div className="fa-harness-row" key={key}>
        <div className="fa-harness-label">
          <span className="fa-field-title">{field.label}</span>
          <span className="fa-muted fa-small">{field.help}</span>
        </div>
        <div className="fa-harness-control">
          {key === "defaultMode" ? (
            <select value={value} disabled={locked} aria-label={field.label} onChange={(e) => setField(key, e.target.value)}>
              {options.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          ) : (
            <div className="fa-seg" role="radiogroup" aria-label={field.label}>
              {options.map((o) => (
                <button
                  key={o.value}
                  type="button"
                  role="radio"
                  aria-checked={value === o.value}
                  className={`fa-seg-btn ${value === o.value ? "is-active" : ""} ${key === "defaultAccess" && o.value === "full" ? "is-danger" : ""}`}
                  disabled={locked}
                  title={o.help}
                  onClick={() => setField(key, o.value)}
                >
                  {o.label}
                </button>
              ))}
            </div>
          )}
          {key === "defaultMode" && selected && <span className="fa-muted fa-small">{selected.help}</span>}
          {key === "defaultRoute" && selected && <span className="fa-muted fa-small">{selected.help}</span>}
          {key === "defaultAccess" && selected && <span className="fa-muted fa-small">{selected.help}</span>}
          {renderRiskBlock(key, risky, locked)}
          {renderResetRow(key)}
        </div>
      </div>
    );
  };

  const renderNumber = (field: Extract<FieldDef, { kind: "number" }>) => {
    const key = field.key;
    const limit = HARNESS_NUMBER_LIMITS[key];
    const inMinutes = MINUTE_KEYS.has(key);
    const shownMin = inMinutes ? limit.min / MS_PER_MINUTE : limit.min;
    const shownMax = inMinutes ? limit.max / MS_PER_MINUTE : limit.max;
    const error = fieldErrors[key] && inMinutes ? `Use a value from ${roundForText(shownMin)} to ${roundForText(shownMax)} minutes.` : fieldErrors[key];
    const risky = Boolean(RISKY[key]);
    const locked = risky && !unlocked.has(key);
    return (
      <div className="fa-harness-row" key={key}>
        <div className="fa-harness-label">
          <span className="fa-field-title">{field.label}</span>
          <span className="fa-muted fa-small">{field.help}</span>
        </div>
        <div className="fa-harness-control">
          <div className="fa-harness-number">
            <input
              type="number"
              inputMode={limit.integer && !inMinutes ? "numeric" : "decimal"}
              min={shownMin}
              max={shownMax}
              step={inMinutes ? "any" : limit.integer ? 1 : 0.05}
              value={String(draft[key])}
              disabled={locked}
              aria-label={field.label}
              aria-invalid={Boolean(error)}
              aria-describedby={`${key}-range`}
              onChange={(e) => setField(key, e.target.value)}
            />
            {field.unit && <span className="fa-muted fa-small">{field.unit}</span>}
            <span id={`${key}-range`} className="fa-muted fa-small">
              Allowed {inMinutes ? roundForText(shownMin) : limit.min} to {inMinutes ? roundForText(shownMax) : limit.max}
              {!inMinutes && limit.integer ? ", whole numbers" : ""}
            </span>
          </div>
          {error && <span className="fa-field-error" role="alert">{error}</span>}
          {renderRiskBlock(key, risky, locked)}
          {renderResetRow(key)}
        </div>
      </div>
    );
  };

  const renderToggle = (field: Extract<FieldDef, { kind: "toggle" }>) => {
    const key = field.key;
    return (
      <div className="fa-harness-row" key={key}>
        <div className="fa-harness-label">
          <span className="fa-field-title">{field.label}</span>
          <span className="fa-muted fa-small">{field.help}</span>
        </div>
        <div className="fa-harness-control">
          <Toggle checked={Boolean(draft[key])} label={field.label} onChange={(next) => setField(key, next)} />
          {renderResetRow(key)}
        </div>
      </div>
    );
  };

  // Shown under risky fields: a warning always, an unlock button while locked, and a confirmation tick once changed.
  function renderRiskBlock(key: keyof HarnessSettings, risky: boolean, locked: boolean) {
    if (!risky) return null;
    const isChanged = changedKeys.includes(key);
    return (
      <div className="fa-harness-warn" role="note">
        <Icon name="alert" size={15} />
        <div>
          <p>{RISKY[key]}</p>
          {locked ? (
            <Button variant="subtle" size="sm" onClick={() => toggleUnlock(key)}>Unlock to edit</Button>
          ) : (
            <div className="fa-harness-confirm">
              <Button variant="ghost" size="sm" onClick={() => lockAgain(key)}>Lock again</Button>
              {isChanged && (
                <label className="fa-check">
                  <input type="checkbox" checked={confirmed.has(key)} onChange={(e) => toggleConfirm(key, e.target.checked)} />
                  <span>Confirm this change</span>
                </label>
              )}
            </div>
          )}
        </div>
      </div>
    );
  }

  function renderResetRow(key: keyof HarnessSettings) {
    const current = fromDraft(draft, key);
    // A locked risky field cannot be edited, so it offers no reset either.
    if (current === DEFAULT_HARNESS[key] || (RISKY[key] && !unlocked.has(key))) return null;
    return (
      <button type="button" className="fa-link-btn fa-small" onClick={() => resetField(key)} disabled={busy}>
        Reset to default ({MINUTE_KEYS.has(key) ? `${roundForText((DEFAULT_HARNESS[key] as number) / MS_PER_MINUTE)} min` : String(DEFAULT_HARNESS[key])})
      </button>
    );
  }

  return (
    <Card title="Agent settings" subtitle="Defaults for new runs, budgets and notifications.">
      <div className="fa-harness-list">
        {FIELDS.filter((field) => !MORE_KEYS.has(field.key)).map(renderField)}
      </div>
      <details className="fa-decided-list">
        <summary>More options</summary>
        <div className="fa-harness-list">{FIELDS.filter((field) => MORE_KEYS.has(field.key)).map(renderField)}</div>
      </details>
      {fullChosen && (
        <label className="fa-field fa-harness-phrase">
          <span>Full access phrase (required to set Full as the default)</span>
          <input value={confirmFull} onChange={(e) => setConfirmFull(e.target.value)} placeholder="Type the exact confirmation phrase" />
        </label>
      )}
      {changedKeys.length > 0 && (
        <p className="fa-small-note">{changedKeys.length} unsaved change{changedKeys.length === 1 ? "" : "s"}. Nothing is applied until you save.</p>
      )}
      {unconfirmedRisky.length > 0 && (
        <p className="fa-small-note fa-note-warn">Tick "Confirm this change" on {unconfirmedRisky.map((k) => FIELDS.find((f) => f.key === k)?.label ?? k).join(", ")} to enable saving.</p>
      )}
      <div className="fa-form-actions">
        <Button variant="primary" size="sm" disabled={!canSave} onClick={() => void save()}>{busy ? "Saving…" : "Save agent settings"}</Button>
        <Button variant="ghost" size="sm" disabled={busy || changedKeys.length === 0} onClick={() => { setDraft(toDraft(saved)); setConfirmFull(""); }}>Discard changes</Button>
        <Button variant="subtle" size="sm" disabled={busy} onClick={resetAll}>Reset all to defaults</Button>
      </div>
    </Card>
  );
}
