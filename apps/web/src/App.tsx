import { useCallback, useEffect, useRef, useState } from "react";
import { keepInView } from "./keepInView.ts";
import type { AccessMode, BootstrapState, SetupState } from "@faraday/protocol";
import { FULL_ACCESS_PHRASE } from "@faraday/protocol";
import { apiGet, apiPost, apiPut, subscribeEvents } from "./api.ts";
import type { NotifyFn, Page, SessionDetail } from "./types.ts";
import { Badge, Button, Icon, Modal } from "./ui.tsx";
import { TodayPage } from "./pages/TodayPage.tsx";
import { WorkPage } from "./pages/WorkPage.tsx";
import { DueReminders } from "./DueReminders.tsx";
import { FleetPage } from "./pages/FleetPage.tsx";
import { LibraryPage } from "./pages/LibraryPage.tsx";
import { AutomatePage } from "./pages/AutomatePage.tsx";
import { ConnectPage } from "./pages/ConnectPage.tsx";
import { ControlPage } from "./pages/ControlPage.tsx";
import { SetupWizard } from "./pages/SetupWizard.tsx";
import { Orb, PresenceModal } from "./pages/Presence.tsx";
import { NebulaMark } from "./NebulaMark.tsx";
import "./avatars.css";
import { Companion, readAdvice, writeAdvice } from "./Tutor.tsx";
import { CommandPalette } from "./CommandPalette.tsx";
import type { PaletteHandlers } from "./CommandPalette.tsx";
import type { PaletteNavItem } from "./palette.ts";
import type { CompanionAdvice } from "./Tutor.tsx";
import { PanelToggleButton } from "./panel/PanelToggleButton.tsx";

const NAV: Array<{ id: Page; label: string; icon: string }> = [
  { id: "today", label: "Today", icon: "today" },
  { id: "work", label: "Work", icon: "work" },
  { id: "fleet", label: "Fleet", icon: "fleet" },
  { id: "library", label: "Library", icon: "library" },
  { id: "automate", label: "Automate", icon: "automate" },
  { id: "connect", label: "Connect", icon: "connect" },
];

const PAGE_TITLE: Record<Page, string> = {
  today: "Today",
  work: "Work",
  fleet: "Fleet",
  library: "Library",
  automate: "Automate",
  connect: "Connect",
  control: "Settings",
};

const PALETTE_NAV: PaletteNavItem[] = NAV.map((item) => ({ ...item, hint: PAGE_TITLE[item.id] }));

const ACCESS_LABEL: Record<AccessMode, string> = { ask: "Ask first", auto: "Auto", full: "Full" };

interface Toast {
  id: number;
  message: string;
  kind: "ok" | "error" | "info";
}

export default function App() {
  const [state, setState] = useState<BootstrapState | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [page, setPage] = useState<Page>(() => {
    const hash = window.location.hash.toLowerCase();
    return hash === "#providers" || hash === "#connect" ? "connect" : "today";
  });
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [presenceOpen, setPresenceOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [fullModalOpen, setFullModalOpen] = useState(false);
  const [fullInput, setFullInput] = useState("");
  const [fullError, setFullError] = useState("");
  const [fullPhrase, setFullPhrase] = useState<string | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [advice, setAdviceState] = useState<CompanionAdvice>(() => readAdvice());
  const setAdvice = useCallback((next: CompanionAdvice) => {
    setAdviceState(next);
    writeAdvice(next);
  }, []);

  const selectedRef = useRef<string | null>(null);
  selectedRef.current = selectedSessionId;
  const refreshTimer = useRef<number | null>(null);
  const toastSeq = useRef(0);

  const notify: NotifyFn = useCallback((message, kind = "info") => {
    const id = ++toastSeq.current;
    setToasts((list) => [...list.slice(-3), { id, message, kind }]);
    window.setTimeout(() => {
      setToasts((list) => list.filter((t) => t.id !== id));
    }, kind === "error" ? 6500 : 4000);
  }, []);

  const loadSession = useCallback(async (id: string) => {
    try {
      const detail = await apiGet<SessionDetail>(`/sessions/${id}`);
      if (selectedRef.current === id) setSessionDetail(detail);
    } catch {
      if (selectedRef.current === id) {
        setSelectedSessionId(null);
        setSessionDetail(null);
      }
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      const next = await apiGet<BootstrapState>("/bootstrap");
      setState(next);
      setBootError(null);
      if (selectedRef.current) await loadSession(selectedRef.current);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (!state) setBootError(message);
      else notify(message, "error");
    }
    // state is intentionally not a dependency to keep this callback stable for pages.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadSession, notify]);

  useEffect(() => {
    void refresh();
    // Re-read the bootstrap once per load, then rely on live events.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const [stopped, setStopped] = useState(false);
  const wasStopped = useRef(false);

  useEffect(() => {
    const unsubscribe = subscribeEvents((event) => {
      if (selectedRef.current && event.sessionId === selectedRef.current) {
        void loadSession(selectedRef.current);
      }
      if (refreshTimer.current) return;
      refreshTimer.current = window.setTimeout(() => {
        refreshTimer.current = null;
        void refresh();
      }, 500);
    }, (live) => {
      setStopped(!live);
      if (live && wasStopped.current) void refresh();
      wasStopped.current = !live;
    });
    return () => {
      unsubscribe();
      if (refreshTimer.current) window.clearTimeout(refreshTimer.current);
    };
  }, [loadSession, refresh]);

  // Open the setup wizard once, on a first run only (no dismissal and no chat yet).
  useEffect(() => {
    apiGet<SetupState>("/setup")
      .then((setup) => {
        if (setup.firstRun) setWizardOpen(true);
      })
      .catch(() => {
        // The wizard stays closed; Settings has its own entry point.
      });
  }, []);

  useEffect(() => {
    if (!state) return;
    document.documentElement.dataset.theme = state.preferences.theme;
    document.documentElement.classList.toggle("fa-reduce-motion", state.preferences.reducedMotion);
  }, [state]);

  useEffect(() => {
    const saved = window.sessionStorage.getItem("faraday.fullPhrase");
    if (saved === FULL_ACCESS_PHRASE) setFullPhrase(saved);
  }, []);

  useEffect(() => {
    if (state?.preferences.access !== "full") {
      setFullPhrase(null);
      window.sessionStorage.removeItem("faraday.fullPhrase");
    }
  }, [state?.preferences.access]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
      if (event.key === "Escape") setPaletteOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const openSession = useCallback(
    (id: string) => {
      setPage("work");
      setSidebarOpen(false);
      if (!id) {
        selectedRef.current = null;
        setSelectedSessionId(null);
        setSessionDetail(null);
        return;
      }
      selectedRef.current = id;
      setSelectedSessionId(id);
      setSessionDetail(null);
      void loadSession(id);
    },
    [loadSession],
  );

  const navigate = useCallback((next: Page) => {
    setPage(next);
    setSidebarOpen(false);
    setPaletteOpen(false);
  }, []);

  const updatePreferences = useCallback(
    async (patch: Record<string, unknown>, confirmFull?: string) => {
      await apiPut("/preferences", { patch, confirmFull });
      await refresh();
    },
    [refresh],
  );

  const changeAccess = async (mode: AccessMode) => {
    if (mode === "full") {
      setFullInput("");
      setFullError("");
      setFullModalOpen(true);
      return;
    }
    try {
      await updatePreferences({ access: mode });
      notify(`Access set to ${ACCESS_LABEL[mode]}.`, "ok");
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const requestFullAccess = useCallback(() => {
    setFullInput("");
    setFullError("");
    setFullModalOpen(true);
  }, []);

  const confirmFull = async () => {
    if (fullInput !== FULL_ACCESS_PHRASE) {
      setFullError(`Type exactly: ${FULL_ACCESS_PHRASE}`);
      return;
    }
    try {
      await updatePreferences({ access: "full" }, fullInput);
      setFullPhrase(fullInput);
      window.sessionStorage.setItem("faraday.fullPhrase", fullInput);
      setFullModalOpen(false);
      notify("Full access is on for this tab. Protected files and sensitive actions still stop.", "info");
    } catch (error) {
      setFullError(error instanceof Error ? error.message : String(error));
    }
  };

  const trustPill = state ? (
    <TrustPill access={state.preferences.access} onChange={(mode) => void changeAccess(mode)} />
  ) : null;

  const closePalette = useCallback(() => setPaletteOpen(false), []);
  const paletteHandlers: PaletteHandlers = {
    onNavigate: navigate,
    onOpenLive: () => {
      setPaletteOpen(false);
      setPresenceOpen(true);
    },
    onRefresh: () => {
      setPaletteOpen(false);
      void refresh().then(() => notify("State refreshed.", "ok"));
    },
    onProveSandbox: () => {
      setPaletteOpen(false);
      void apiPost("/sandbox/prove")
        .then(() => refresh())
        .then(() => notify("Sandbox check refreshed.", "ok"))
        .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"));
    },
  };

  if (!state) {
    return (
      <div className="fa-boot">
        <div className="fa-boot-inner">
          <div className="fa-landing-mark">
            <NebulaMark width={64} height={26} fontPx={6.5} mood="thinking" label="Faraday boot: waking the command center" className="fa-boot-nebula" />
          </div>
          <h1>Faraday 2</h1>
          {bootError ? (
            <>
              <p className="fa-boot-error">Faraday’s local service did not answer: {bootError}</p>
              <p className="fa-muted">Check that Faraday is running. It only answers on this computer.</p>
              <Button variant="primary" onClick={() => void refresh()}>
                Try again
              </Button>
            </>
          ) : (
            <p className="fa-muted">Waking the command center…</p>
          )}
        </div>
      </div>
    );
  }

  const activeRuns = state.runs.filter((r) => !["done", "failed", "cancelled"].includes(r.status));
  const pendingApprovals = state.approvals.filter((a) => a.status === "pending");
  const showingLiveAvatar = presenceOpen || page === "today" || (page === "work" && (!selectedSessionId || !sessionDetail));

  return (
    <div className="fa-app">
      <a className="fa-skip" href="#faraday-main">Skip to content</a>
      <aside className={`fa-sidebar ${sidebarOpen ? "is-open" : ""}`}>
        <div className="fa-brand">
          <button
            type="button"
            className="fa-brand-mark fa-brand-mark-button"
            onClick={() => setPresenceOpen(true)}
            aria-label="Open the live presence window"
            title="Open the live presence window"
          >
            <Orb status={state.live.status} reducedMotion={state.preferences.reducedMotion} label="Open the live presence window" />
          </button>
          <div className="fa-brand-text">
            <strong title="FARADAY">FARADAY</strong>
            <span title="Local Command Center">Local Command Center</span>
          </div>
        </div>
        <nav className="fa-nav" aria-label="Main">
          <span className="fa-nav-label">Operate</span>
          {NAV.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`fa-nav-item ${page === item.id ? "is-active" : ""}`}
              onClick={() => navigate(item.id)}
              aria-current={page === item.id ? "page" : undefined}
            >
              <Icon name={item.icon} size={19} />
              <span>{item.label}</span>
              {item.id === "today" && pendingApprovals.length > 0 && <span className="fa-nav-count">{pendingApprovals.length}</span>}
              {item.id === "work" && activeRuns.length > 0 && <span className="fa-live-dot" />}
            </button>
          ))}
          <span className="fa-nav-label fa-nav-label-second">System</span>
          <button
            type="button"
            className={`fa-nav-item ${page === "control" ? "is-active" : ""}`}
            onClick={() => navigate("control")}
            aria-current={page === "control" ? "page" : undefined}
          >
            <Icon name="control" size={19} />
            <span>Settings</span>
            {pendingApprovals.length > 0 && <span className="fa-nav-count fa-nav-count-soft">{pendingApprovals.length}</span>}
          </button>
        </nav>
        <div className="fa-sidebar-foot">
          <button type="button" className="fa-live-button" onClick={() => setPresenceOpen(true)}>
            <span className="fa-live-orbit-mini" />
            <span>
              <strong>Nebula Live</strong>
              <small>{activeRuns.length > 0 ? `${activeRuns.length} run(s) active` : "Presence layer"}</small>
            </span>
            <Icon name="chevron" size={15} />
          </button>
          {!state.server.sandbox.proven && (
            <div className="fa-sidebar-meta">
              <Badge tone="warn">Sandbox not working</Badge>
            </div>
          )}
          <p className="fa-sidebar-version">Faraday v{state.version} · local only</p>
        </div>
      </aside>

      <div className="fa-main-wrap">
        <header className="fa-topbar">
          <div className="fa-topbar-left">
            <button type="button" className="fa-icon-button fa-menu-button" onClick={() => setSidebarOpen((open) => !open)} aria-label="Toggle navigation">
              <Icon name="work" size={19} />
            </button>
            <span className="fa-crumb">{PAGE_TITLE[page]}</span>
            {page === "work" && sessionDetail && (
              <>
                {state.workspaces.find((w) => w.id === sessionDetail.session.workspaceId)?.name && (
                  <>
                    <span className="fa-crumb-sep">/</span>
                    <span className="fa-crumb">{state.workspaces.find((w) => w.id === sessionDetail.session.workspaceId)?.name}</span>
                  </>
                )}
                <span className="fa-crumb-sep">/</span>
                <span className="fa-crumb-current">{sessionDetail.session.title}</span>
              </>
            )}
          </div>
          <div className="fa-topbar-right">
            <button type="button" className="fa-palette-button" onClick={() => setPaletteOpen(true)} title="Command palette (Ctrl+K)" aria-label="Jump or act">
              <Icon name="search" size={15} />
              <span>Jump or act…</span>
              <kbd>Ctrl K</kbd>
            </button>
            {activeRuns.length > 0 && (
              <Badge tone={pendingApprovals.length > 0 ? "gold" : "warn"}>
                <span className="fa-live-dot" /> {activeRuns.length} live
              </Badge>
            )}
            {trustPill}
            {page === "work" && <PanelToggleButton />}
            <button type="button" className={`fa-icon-button fa-settings-button ${page === "control" ? "is-active" : ""}`} onClick={() => navigate("control")} title="Settings" aria-label="Settings" aria-current={page === "control" ? "page" : undefined}>
              <Icon name="gear" size={18} />
            </button>
          </div>
        </header>

        {stopped && (
          <div className="fa-setup-notice fa-setup-notice-warn fa-stopped-notice" role="alert">
            <strong>Faraday has stopped.</strong> Nothing here will change until you start it again.
          </div>
        )}

        {state?.config.privacy.damaged && (
          <div className="fa-setup-notice fa-setup-notice-warn fa-stopped-notice" role="alert">
            <strong>Settings file damaged.</strong> Every project stays on this computer until you check your privacy settings. Today has the details.
          </div>
        )}

        <DueReminders state={state} refresh={refresh} notify={notify} />

        <main className="fa-main" id="faraday-main">
          {page === "today" && (
            <TodayPage state={state} refresh={refresh} notify={notify} openSession={openSession} navigate={navigate} openLive={() => setPresenceOpen(true)} openWizard={() => setWizardOpen(true)} />
          )}
          {page === "work" && (
            <WorkPage
              openWizard={() => setWizardOpen(true)}
              state={state}
              detail={sessionDetail}
              selectedSessionId={selectedSessionId}
              refresh={refresh}
              notify={notify}
              openSession={openSession}
              trustPill={trustPill}
              fullPhrase={fullPhrase}
              requestFullAccess={requestFullAccess}
              navigate={navigate}
            />
          )}
          {page === "fleet" && <FleetPage state={state} refresh={refresh} notify={notify} />}
          {page === "library" && <LibraryPage state={state} refresh={refresh} notify={notify} />}
          {page === "automate" && <AutomatePage state={state} refresh={refresh} notify={notify} openSession={openSession} />}
          {page === "connect" && <ConnectPage state={state} refresh={refresh} notify={notify} />}
          {page === "control" && (
            <ControlPage
              state={state}
              refresh={refresh}
              notify={notify}
              updatePreferences={updatePreferences}
              requestFullAccess={requestFullAccess}
              openWizard={() => setWizardOpen(true)}
              initialTab={pendingApprovals.length > 0 ? "safety" : "general"}
              advice={advice}
              setAdvice={setAdvice}
            />
          )}
        </main>
      </div>

      {wizardOpen && <SetupWizard onClose={() => setWizardOpen(false)} />}

      {presenceOpen && <PresenceModal state={state} refresh={refresh} notify={notify} onClose={() => setPresenceOpen(false)} />}
      {!showingLiveAvatar && <Companion state={state} page={page} advice={advice} />}

      {fullModalOpen && (
        <Modal title="Turn on Full access?" onClose={() => setFullModalOpen(false)}>
          <p>
            Full access lets Faraday run writes, shell commands and network calls without asking first. It lasts for this tab only.
          </p>
          <ul className="fa-plain-list">
            <li>Protected files (.env files, .git, .ssh, secret and key files) are still refused.</li>
            <li>Sensitive actions (sending messages, spending money, publishing, passwords and keys, permanent deletes) still need you.</li>
            <li>Prefer Auto unless a task truly needs Full.</li>
          </ul>
          <label className="fa-field">
            <span>Type exactly: <strong>{FULL_ACCESS_PHRASE}</strong></span>
            <input value={fullInput} onChange={(e) => setFullInput(e.target.value)} onKeyDown={(e) => e.key === "Enter" && void confirmFull()} autoFocus aria-label="Full access confirmation phrase" />
          </label>
          {fullError && <p className="fa-form-error">{fullError}</p>}
          <div className="fa-form-actions">
            <Button variant="gold" size="sm" onClick={() => void confirmFull()} disabled={fullInput !== FULL_ACCESS_PHRASE}>
              Allow Full access
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setFullModalOpen(false)}>
              Cancel
            </Button>
          </div>
        </Modal>
      )}

      {paletteOpen && (
        <CommandPalette
          nav={PALETTE_NAV}
          handlers={paletteHandlers}
          onClose={closePalette}
        />
      )}

      <div className="fa-toasts" aria-live="polite">
        {toasts.map((toast) => (
          <div key={toast.id} className={`fa-toast fa-toast-${toast.kind}`}>
            <Icon name={toast.kind === "ok" ? "check" : toast.kind === "error" ? "alert" : "spark"} size={15} />
            <span>{toast.message}</span>
            <button type="button" className="fa-toast-close" onClick={() => setToasts((list) => list.filter((t) => t.id !== toast.id))} aria-label="Dismiss">
              <Icon name="x" size={14} />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

function TrustPill({ access, onChange }: { access: AccessMode; onChange: (mode: AccessMode) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <div className="fa-trust" ref={ref}>
      <button
        type="button"
        className={`fa-trust-button fa-trust-${access}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        title="Access level"
      >
        <span className="fa-trust-dot" />
        {ACCESS_LABEL[access]}
        <Icon name="down" size={14} />
      </button>
      {open && (
        <div className="fa-trust-menu" role="menu" ref={keepInView}>
          <p className="fa-trust-menu-title">Access level</p>
          {(["ask", "auto", "full"] as AccessMode[]).map((mode) => (
            <button
              key={mode}
              type="button"
              role="menuitem"
              className={access === mode ? "is-active" : ""}
              onClick={() => {
                setOpen(false);
                onChange(mode);
              }}
            >
              <span className={`fa-trust-dot fa-trust-${mode}`} />
              <span>
                <strong>{ACCESS_LABEL[mode]}</strong>
                <small>
                  {mode === "ask" && "Every write and command waits for you."}
                  {mode === "auto" && "Routine sandboxed steps run; risky steps ask."}
                  {mode === "full" && "For trusted work only. Needs a typed phrase. Sensitive actions still stop."}
                </small>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
