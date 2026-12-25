// Live proof for the read-only AT-SPI look. Gated: skipped unless FARADAY_LIVE_DESKTOP=1.
// It only ever uses display :99 and a private session bus started here. It never touches :1.
// Sequence (verified by hand first): Xvfb with -auth, dbus-daemon --nofork for the session bus,
// at-spi-bus-launcher on that bus, the accessibility bus address from org.a11y.Bus.GetAddress,
// then the GTK3 fixture and the helper. Every child runs in its own process group so a kill
// also takes down what it started.
import test from "node:test";
import assert from "node:assert/strict";
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { hostname, tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { createAtspiClient, spawnHelper } from "../packages/kernel/src/desktop/atspiClient.ts";
import { xauthRecord } from "../packages/kernel/src/desktop/session.ts";

const execFileAsync = promisify(execFile);
const LIVE = process.env.FARADAY_LIVE_DESKTOP === "1";
const REPO = fileURLToPath(new URL("..", import.meta.url));
const HELPER = join(REPO, "packages/kernel/src/desktop/atspi.py");
const FIXTURE = join(REPO, "packages/kernel/src/desktop/fixtures/gtk_fixture.py");
const DISPLAY_NUMBER = 99;
const DISPLAY = `:${DISPLAY_NUMBER}`;
const SOCKET = `/tmp/.X11-unix/X${DISPLAY_NUMBER}`;
const CLEAN_PATH = "/usr/bin:/bin";
const OWNER_BUS = "unix:path=/run/user/1000/bus";

/** Starts a child in its own process group so one kill takes down the whole group. */
function startGroup(argv: string[], env: Record<string, string>, stdio: "ignore" | "pipe"): ChildProcess {
  return spawn(argv[0], argv.slice(1), { env, stdio: stdio === "pipe" ? ["ignore", "pipe", "ignore"] : "ignore", detached: true });
}

function killGroup(child: ChildProcess): void {
  if (child.pid === undefined) return;
  try {
    process.kill(-child.pid, "SIGKILL");
  } catch {
    // The group is already gone.
  }
}

/** Resolves with the first line the child prints on stdout (the D-Bus address). */
function firstLine(child: ChildProcess): Promise<string> {
  return new Promise((resolve, reject) => {
    let buffer = "";
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => {
      buffer += chunk;
      const end = buffer.indexOf("\n");
      if (end >= 0) resolve(buffer.slice(0, end).trim());
    });
    child.once("error", reject);
    child.once("exit", () => reject(new Error("the session bus exited before printing its address")));
  });
}

async function sleep(ms: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

/** Asks the session bus for the accessibility bus address that at-spi-bus-launcher registered. */
async function accessibilityBus(sessionBus: string, env: Record<string, string>): Promise<string> {
  for (let i = 0; i < 40; i++) {
    try {
      const { stdout } = await execFileAsync(
        "dbus-send",
        ["--session", "--print-reply=literal", "--dest=org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus.GetAddress"],
        { env: { ...env, DBUS_SESSION_BUS_ADDRESS: sessionBus } },
      );
      if (stdout.trim()) return stdout.trim();
    } catch {
      // The launcher may not have registered yet. Try again.
    }
    await sleep(250);
  }
  throw new Error("the accessibility bus address was never published");
}

async function waitForWindow<T>(check: () => Promise<T | undefined>, attempts: number): Promise<T> {
  for (let i = 0; i < attempts; i++) {
    const found = await check();
    if (found !== undefined) return found;
    await sleep(500);
  }
  throw new Error("timed out waiting for the fixture window");
}

test(
  "live: the fixture window is listed and its Save button is read",
  { skip: LIVE ? false : "set FARADAY_LIVE_DESKTOP=1 to run the live AT-SPI proof" },
  async () => {
    assert.ok(!existsSync(SOCKET), `${SOCKET} already exists; refusing to reuse a display that is not ours`);
    const dir = await mkdtemp(join(tmpdir(), "faraday-atspi-live-"));
    const env = { PATH: CLEAN_PATH, HOME: dir };
    const children: ChildProcess[] = [];
    try {
      const authFile = join(dir, "Xauthority");
      await writeFile(authFile, xauthRecord(hostname(), DISPLAY_NUMBER), { mode: 0o600 });

      const xvfb = startGroup(["Xvfb", DISPLAY, "-auth", authFile, "-nolisten", "tcp", "-screen", "0", "1280x800x24"], env, "ignore");
      children.push(xvfb);

      const sessionChild = startGroup(["dbus-daemon", "--session", "--nofork", "--print-address=1"], env, "pipe");
      children.push(sessionChild);
      const sessionBus = await firstLine(sessionChild);

      const launcher = startGroup(["/usr/libexec/at-spi-bus-launcher", "--launch-immediately"], { ...env, DBUS_SESSION_BUS_ADDRESS: sessionBus }, "ignore");
      children.push(launcher);
      const atspiBus = await accessibilityBus(sessionBus, env);

      const fixture = startGroup(["/usr/bin/python3", "-I", FIXTURE, "--seconds", "60"], {
        DISPLAY,
        XAUTHORITY: authFile,
        HOME: dir,
        PATH: CLEAN_PATH,
        DBUS_SESSION_BUS_ADDRESS: sessionBus,
        AT_SPI_BUS_ADDRESS: atspiBus,
        GTK_MODULES: "gail:atk-bridge",
        GIO_USE_VFS: "local",
        GSETTINGS_BACKEND: "memory",
      }, "ignore");
      children.push(fixture);

      const client = createAtspiClient({
        run: spawnHelper,
        helperPath: HELPER,
        python: "/usr/bin/python3",
        display: DISPLAY,
        xauthority: authFile,
        home: dir,
        path: CLEAN_PATH,
        driverPid: process.pid,
      });

      const found = await waitForWindow(async () => {
        const windows = await client.listWindows(atspiBus);
        return windows.find((w) => w.title === "Faraday Fixture");
      }, 40);
      const nodes = await client.readTree(atspiBus, found.id, 200);
      assert.ok(nodes.some((n) => n.name === "Save"), "the Save button should appear in the tree");

      await assert.rejects(client.listWindows(OWNER_BUS), /\/run\/user\//, "the owner's bus must be refused");
    } finally {
      for (const child of children.reverse()) killGroup(child);
      await sleep(500);
      await rm(SOCKET, { force: true });
      await rm(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    }
  },
);
