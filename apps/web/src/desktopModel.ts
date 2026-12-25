// View model for the virtual desktop panel. Pure: no React, no fetch. Every word the panel shows is
// built here from the daemon's status, so the tests read what the owner reads. Rule: no banner, no
// grant. Stop is shown whenever anything runs, with or without a grant.

export type ViewerMode = "view-only" | "takeover";

export interface GrantShape {
  id: string;
  windowId: string;
  startedAt: string;
  expiresAt: string;
  state: "active" | "expired" | "stopped";
}

/** The body of GET /api/desktop/status. Fields beyond `available` are absent when it is false. */
export interface DesktopStatusShape {
  available: boolean;
  enabled: boolean;
  experimentalWarning?: string;
  running: boolean;
  grant: GrantShape | null;
  viewer: ViewerMode;
  display?: string | null;
  warning?: string | null;
  grantWarning?: string;
  defaultMinutes?: number;
  maxMinutes?: number;
  viewerNote?: string;
}

export interface DesktopView {
  show: boolean;
  toggleOn: boolean;
  toggleLabel: string;
  warning: string;
  showControls: boolean;
  showStart: boolean;
  showStop: boolean;
  banner: string | null;
  countdown: string | null;
  viewerLabel: string;
  takeoverLabel: string;
  viewerNote: string | null;
  defaultMinutes: number;
  maxMinutes: number;
  grantWarning: string | null;
  targetWarning: string | null;
  display: string | null;
}

export const BANNER_TEXT = "Faraday is controlling a separate virtual desktop";
export const TOGGLE_LABEL = "Let Faraday use a separate virtual desktop";
const DEFAULT_MINUTES = 5;
const MAX_MINUTES = 30;

/** "4:30 left", or "Time is up" at or below zero. */
export function formatCountdown(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "Time is up";
  const total = Math.floor(ms / 1000);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")} left`;
}

/** Whole minutes between 1 and the maximum; anything else becomes the default. */
export function clampMinutes(value: number, max = MAX_MINUTES, fallback = DEFAULT_MINUTES): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(1, Math.floor(value)));
}

const HIDDEN: DesktopView = {
  show: false,
  toggleOn: false,
  toggleLabel: TOGGLE_LABEL,
  warning: "",
  showControls: false,
  showStart: false,
  showStop: false,
  banner: null,
  countdown: null,
  viewerLabel: "View only",
  takeoverLabel: "Take over",
  viewerNote: null,
  defaultMinutes: DEFAULT_MINUTES,
  maxMinutes: MAX_MINUTES,
  grantWarning: null,
  targetWarning: null,
  display: null,
};

export function desktopView(status: DesktopStatusShape | null, now: string): DesktopView {
  if (!status || !status.available) return HIDDEN;
  const activeGrant = status.running && status.grant?.state === "active" ? status.grant : null;
  const takeover = status.viewer === "takeover";
  const base: DesktopView = {
    ...HIDDEN,
    show: true,
    toggleOn: status.enabled,
    warning: status.experimentalWarning ?? "Experimental.",
    defaultMinutes: status.defaultMinutes ?? DEFAULT_MINUTES,
    maxMinutes: status.maxMinutes ?? MAX_MINUTES,
  };
  if (!status.enabled && !status.running) return base;
  return {
    ...base,
    showControls: true,
    showStart: !status.running,
    showStop: status.running,
    banner: activeGrant ? BANNER_TEXT : null,
    countdown: activeGrant ? formatCountdown(Date.parse(activeGrant.expiresAt) - Date.parse(now)) : null,
    viewerLabel: takeover ? "You have control" : "View only",
    takeoverLabel: takeover ? "Back to view only" : "Take over",
    viewerNote: status.viewerNote ?? null,
    grantWarning: status.grantWarning ?? null,
    targetWarning: status.warning ?? null,
    display: status.display ?? null,
  };
}
