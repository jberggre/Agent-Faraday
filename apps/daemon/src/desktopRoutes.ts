// Virtual desktop routes: status, start, stop, takeover and the owner's opt-in switch. The server calls
// these only after the token check. Everything but status answers 404 "desktop control is off" unless
// the daemon runs with FARADAY_DESKTOP=1 (read on every request), and start is refused unless the
// owner switched the Experimental opt-in on. Stage 1 only: nothing here clicks or types.
import {
  DesktopControl,
  EXPERIMENTAL_WARNING,
  readDesktopSettings,
  writeDesktopSettings,
  type DesktopState,
  type FaradayService,
  type Spawner,
  type WatchdogLauncher,
  type WindowInfo,
} from "@faraday/kernel";
import { launchWatchdog, realDesktopSpawn, refusingSpawn, refusingWatchdog } from "./desktopSpawn.ts";

/** Test seam, like ServerOptions.mcpSpawn: tests pass a fake spawner, a fake watchdog and a fixed clock. */
export interface DesktopRouteOptions {
  spawn?: Spawner;
  launchWatchdog?: WatchdogLauncher;
  now?: () => string;
  /** Defaults to 99. Display 1 is refused. */
  display?: number;
}

export interface DesktopRouteResult {
  status: number;
  body: Record<string, unknown>;
}

type Body = Record<string, unknown>;

/** Said in status so the panel can show it while the viewer transport waits for the owner. */
export const VIEWER_NOTE = "The live picture is not switched on in this stage. The viewer mode is kept and shown, and it goes back to view only when the time limit ends.";

const controls = new WeakMap<FaradayService, DesktopControl>();

function underTest(): boolean {
  return process.env.NODE_TEST_CONTEXT !== undefined;
}

function controlFor(service: FaradayService, options: DesktopRouteOptions): DesktopControl {
  const cached = controls.get(service);
  if (cached) return cached;
  const control = new DesktopControl({
    dataDir: service.dataDir,
    spawn: options.spawn ?? (underTest() ? refusingSpawn : realDesktopSpawn),
    launchWatchdog: options.launchWatchdog ?? (underTest() ? refusingWatchdog : launchWatchdog),
    audit: (kind, summary, data) => service.audit(kind, summary, { data }),
    display: options.display,
  });
  controls.set(service, control);
  return control;
}

/** Stops the session, if one runs. Called when the daemon stops. */
export async function closeDesktop(service: FaradayService): Promise<void> {
  const control = controls.get(service);
  if (!control) return;
  controls.delete(service);
  await control.stop("the daemon stopped");
}

function enabled(service: FaradayService): boolean {
  return readDesktopSettings(service.config.configDir).desktopControl.enabled;
}

function view(service: FaradayService, state: DesktopState): Body {
  return { ok: true, available: true, enabled: enabled(service), experimentalWarning: EXPERIMENTAL_WARNING, viewerNote: VIEWER_NOTE, ...state };
}

function fail(status: number, error: string): DesktopRouteResult {
  return { status, body: { ok: false, error } };
}

function windowInfo(value: unknown): WindowInfo | null | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  const text = (x: unknown) => typeof x === "string";
  if (!text(v.wmClass) || !text(v.title) || !text(v.exe) || !Array.isArray(v.pidTree) || !v.pidTree.every(text)) return null;
  return { wmClass: v.wmClass as string, title: v.title as string, exe: v.exe as string, pidTree: v.pidTree as string[] };
}

/** Answers a desktop route, or null for a path this module does not own. */
export async function routeDesktop(
  service: FaradayService,
  method: string | undefined,
  path: string,
  body: Body,
  options: DesktopRouteOptions = {},
): Promise<DesktopRouteResult | null> {
  if (!path.startsWith("/api/desktop/")) return null;
  const now = options.now?.() ?? new Date().toISOString();
  const on = process.env.FARADAY_DESKTOP === "1";
  if (method === "GET" && path === "/api/desktop/status") {
    if (!on) return { status: 200, body: { ok: true, available: false, enabled: false, running: false, grant: null, viewer: "view-only" } };
    return { status: 200, body: view(service, await controlFor(service, options).state(now)) };
  }
  if (!on) return fail(404, "desktop control is off");
  const control = controlFor(service, options);

  if (method === "PUT" && path === "/api/desktop/settings") {
    if (typeof body.enabled !== "boolean") return fail(400, "enabled must be true or false");
    writeDesktopSettings(service.config.configDir, body.enabled);
    service.audit("desktop.optin", body.enabled ? "Owner switched on the experimental virtual desktop" : "Owner switched off the virtual desktop", { data: { enabled: body.enabled } });
    if (!body.enabled) await control.stop("the owner switched desktop control off");
    return { status: 200, body: view(service, await control.state(now)) };
  }
  if (method === "POST" && path === "/api/desktop/start") {
    if (!enabled(service)) return fail(403, "Desktop control is switched off. Turn on the experimental switch on the Connect page first.");
    const target = windowInfo(body.target);
    if (target === null) return fail(400, "target must have wmClass, title, exe and pidTree");
    const out = await control.start({ minutes: body.minutes, target }, now);
    return out.ok ? { status: 200, body: view(service, out.state) } : fail(out.status, out.error);
  }
  if (method === "POST" && path === "/api/desktop/stop") {
    return { status: 200, body: view(service, await control.stop("the owner pressed Stop")) };
  }
  if (method === "POST" && path === "/api/desktop/takeover") {
    const out = await control.takeover(now);
    return out.ok ? { status: 200, body: view(service, out.state) } : fail(out.status, out.error);
  }
  return null;
}
