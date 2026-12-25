// Builds the command lines and clean environment for one virtual desktop session.
// Pure: everything comes in as a parameter. It never reads process.env, the home
// folder or the real bus, so nothing from the owner's session can leak into the spec.

import { isAbsolute, join } from "node:path";

export interface SessionSpec {
  xvfb: string[];
  dbus: string[];
  viewer: string[];
  env: Record<string, string>;
  authFile: string;
}

export interface SessionSpecOptions {
  dataDir: string;
  display: number;
  viewerSocket: string;
}

/** Display 1 is the owner's real X11 session. The driver never starts on it. */
export const REAL_DESKTOP_DISPLAY = 1;

const SCREEN = "1280x800x24";
const CLEAN_PATH = "/usr/bin:/bin";

export function buildSessionSpec(opts: SessionSpecOptions): SessionSpec {
  const { dataDir, display, viewerSocket } = opts;

  if (!Number.isInteger(display) || display < 0) {
    throw new RangeError(`display must be a non-negative integer, got ${display}`);
  }
  if (display === REAL_DESKTOP_DISPLAY) {
    throw new Error(`display :${REAL_DESKTOP_DISPLAY} is the owner's real desktop and is refused`);
  }
  if (!isAbsolute(dataDir)) {
    throw new RangeError("dataDir must be an absolute path");
  }
  if (!isAbsolute(viewerSocket) || viewerSocket.startsWith("/tmp/.X11-unix")) {
    throw new RangeError("viewerSocket must be an absolute path outside the X11 socket folder");
  }

  const desktopDir = join(dataDir, "desktop");
  const authFile = join(desktopDir, "Xauthority");
  const profileDir = join(desktopDir, "profile");
  const displayName = `:${display}`;

  return {
    xvfb: ["Xvfb", displayName, "-auth", authFile, "-nolisten", "tcp", "-screen", "0", SCREEN],
    // The private bus lives as long as this child. The lifecycle step reads its address.
    dbus: ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
    viewer: [
      "x11vnc",
      "-display",
      displayName,
      "-auth",
      authFile,
      "-unixsock",
      viewerSocket,
      "-localhost",
      "-viewonly",
      "-nosel",
      "-noprimary",
    ],
    env: {
      DISPLAY: displayName,
      XAUTHORITY: authFile,
      HOME: profileDir,
      PATH: CLEAN_PATH,
    },
    authFile,
  };
}
