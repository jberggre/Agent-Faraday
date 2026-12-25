import { useEffect, useMemo, useState } from "react";
import type { BootstrapState } from "@faraday/protocol";
import type { NotifyFn } from "../types.ts";
import { apiPut } from "../api.ts";
import { Badge, Button, Icon, Modal } from "../ui.tsx";
import { NebulaMark } from "../NebulaMark.tsx";
import { readPerch, writePerch } from "../companionPerch.ts";
import type { PerchChoice } from "../companionPerch.ts";

// The sidebar brand mark: always the Nebula wide eye (avatar framing on a wide grid),
// whatever persona is selected. The persona only changes the roaming companion and the presence window.
export function Orb({
  status,
  reducedMotion = false,
  label,
}: {
  status: string;
  reducedMotion?: boolean;
  label: string;
}) {
  return (
    <span className="fa-orb fa-orb-small">
      <NebulaMark
        width={18}
        height={7}
        fontPx={5}
        framing="avatar"
        transparent
        view="companion"
        mood={status}
        persona="nebula"
        reducedMotion={reducedMotion}
        label={label}
        className="fa-orb-nebula"
      />
    </span>
  );
}

export function PresenceModal({
  state,
  refresh,
  notify,
  onClose,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  onClose: () => void;
}) {
  const [speaking, setSpeaking] = useState(false);
  const [perch, setPerch] = useState<PerchChoice>(() => readPerch());
  const companion = state.preferences.companion;
  const activeRuns = state.runs.filter((r) => !["done", "failed", "cancelled"].includes(r.status));
  const pending = state.approvals.filter((a) => a.status === "pending");
  const latestAssistant = useMemo(() => {
    for (let i = state.events.length - 1; i >= 0; i--) {
      const event = state.events[i];
      if (event.type === "assistant.message" && typeof event.data.text === "string") return event.data.text;
    }
    return "";
  }, [state.events]);
  const status = activeRuns.length > 0 ? (pending.length > 0 ? "waiting" : "thinking") : state.live.status;

  useEffect(() => {
    if (!speaking) return;
    const text = latestAssistant.slice(0, 700);
    if (!text || typeof window.speechSynthesis === "undefined") return;
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.onend = () => setSpeaking(false);
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utterance);
    return () => window.speechSynthesis.cancel();
  }, [speaking, latestAssistant]);

  const pickCompanion = async (next: "nebula" | "sparky" | "vesper") => {
    try {
      await apiPut("/preferences", { patch: { companion: next } });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  return (
    <Modal title="Nebula Live" onClose={onClose} wide>
      <div className="fa-live">
        <div className={`fa-live-stage fa-live-${status}`} aria-live="polite">
          <NebulaMark
            width={120}
            height={42}
            fontPx={6.5}
            interactive
            mood={status}
            persona={companion}
            reducedMotion={state.preferences.reducedMotion}
            label={`${companion === "sparky" ? "Sparky" : companion === "vesper" ? "Vesper" : "Nebula"} presence: ${status}`}
            className="fa-live-nebula"
          />
          <div className="fa-live-status">
            <Badge tone={status === "waiting" ? "gold" : status === "working" || status === "thinking" ? "warn" : "info"}>{status}</Badge>
            <span>{activeRuns.length} active run(s)</span>
            {pending.length > 0 && <span>· {pending.length} approval(s) waiting</span>}
          </div>
        </div>
        <div className="fa-live-side">
          <h3>Presence companions</h3>
          <p className="fa-muted">The face is a view onto real state. It is not a separate product or a second chat.</p>
          {perch === "hidden" && (
            <div className="fa-choice-row">
              <Button
                variant="subtle"
                size="sm"
                onClick={() => {
                  writePerch("roam");
                  setPerch("roam");
                }}
              >
                Show the companion again
              </Button>
            </div>
          )}
          <div className="fa-choice-row">
            {(["nebula", "sparky", "vesper"] as const).map((name) => (
              <Button key={name} variant={companion === name ? "primary" : "subtle"} size="sm" onClick={() => void pickCompanion(name)}>
                {name === "sparky" ? "Sparky" : name === "vesper" ? "Vesper" : "Nebula"}
              </Button>
            ))}
          </div>
          <div className="fa-live-caption">
            <span className="fa-eyebrow">Latest answer</span>
            <p>{latestAssistant || "Nothing has been said yet. Start a turn in Work and the captions will follow."}</p>
          </div>
          <div className="fa-voice-row">
            <Button variant="subtle" size="sm" onClick={() => setSpeaking((s) => !s)} disabled={!latestAssistant}>
              <Icon name="mic" size={15} /> {speaking ? "Stop speaking" : "Speak answer"}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setSpeaking(false)} disabled={!speaking}>
              <Icon name="x" size={15} /> Mute
            </Button>
          </div>
          {speaking && (
            <p className="fa-small-note">
              Browser speech is using your system voice. Local voice add-ons (sidecars) are not installed in this version; captions are always available. Private runs never use cloud voices.
            </p>
          )}
          <div className="fa-live-facts">
            <div>
              <span className="fa-kv-label">Tutor</span>
              <span>{state.preferences.tutor ? "On for Guided depth" : "Paused"}</span>
            </div>
            <div>
              <span className="fa-kv-label">Reduced motion</span>
              <span>{state.preferences.reducedMotion ? "On" : "Off"}</span>
            </div>
            <div>
              <span className="fa-kv-label">Voice</span>
              <span>Captions only · voice add-ons not installed</span>
            </div>
          </div>
        </div>
      </div>
    </Modal>
  );
}
