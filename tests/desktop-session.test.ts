import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, stat, readFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DesktopSession, type Spawner, type SpawnedProcess } from "../packages/kernel/src/desktop/session.ts";

const FAKE_BUS = "unix:path=/run/faraday-test/private-bus";

type Child = { argv: string[]; env: Record<string, string>; killed: number; exitCb?: () => void };

function fakeSpawner(busAddress: string | null = FAKE_BUS) {
  const children: Child[] = [];
  const spawn: Spawner = (argv, env) => {
    const child: Child = { argv, env, killed: 0 };
    children.push(child);
    const proc: SpawnedProcess = {
      pid: 2000 + children.length,
      busAddress: argv[0] === "dbus-daemon" && busAddress !== null ? busAddress : undefined,
      kill() {
        child.killed += 1;
        // A real child reports its exit after a kill, so the session must ignore that.
        child.exitCb?.();
      },
      onExit(cb) {
        child.exitCb = cb;
      },
    };
    return proc;
  };
  return { spawn, children };
}

async function withDataDir(run: (dataDir: string) => Promise<void>) {
  const dataDir = await mkdtemp(join(tmpdir(), "p3b-session-"));
  try {
    await run(dataDir);
  } finally {
    await rm(dataDir, { recursive: true, force: true });
  }
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 20));

test("start launches Xvfb, then the private bus, then the viewer, in that order", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    const out = await session.start();
    assert.equal(out.display, ":99");
    assert.deepEqual(
      children.map((c) => c.argv[0]),
      ["Xvfb", "dbus-daemon", "x11vnc"],
    );
    assert.equal(session.isRunning(), true);
    await session.stop();
  });
});

test("every child gets the built env, and only the viewer gets the private bus address", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    await session.start();
    const [xvfb, dbus, viewer] = children;
    for (const c of [xvfb, dbus, viewer]) {
      assert.equal(c.env.DISPLAY, ":99");
      assert.equal(c.env.XAUTHORITY, join(dataDir, "desktop", "Xauthority"));
    }
    assert.equal(xvfb.env.DBUS_SESSION_BUS_ADDRESS, undefined);
    assert.equal(dbus.env.DBUS_SESSION_BUS_ADDRESS, undefined);
    assert.equal(viewer.env.DBUS_SESSION_BUS_ADDRESS, FAKE_BUS);
    await session.stop();
  });
});

test("stop kills every child exactly once and a second stop does nothing", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    await session.start();
    await session.stop();
    await session.stop();
    assert.deepEqual(
      children.map((c) => c.killed),
      [1, 1, 1],
    );
    assert.equal(session.isRunning(), false);
  });
});

test("a child exiting on its own stops the session and the other children", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    await session.start();
    const [xvfb, dbus, viewer] = children;
    dbus.exitCb?.();
    await flush();
    assert.equal(session.isRunning(), false);
    assert.equal(xvfb.killed, 1);
    assert.equal(viewer.killed, 1);
    assert.equal(dbus.killed, 1);
    assert.equal(existsSync(join(dataDir, "desktop", "Xauthority")), false);
  });
});

test("the auth cookie is a 0600 Xauthority record while running and is removed on stop", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    await session.start();
    const cookie = join(dataDir, "desktop", "Xauthority");
    const info = await stat(cookie);
    assert.equal(info.mode & 0o777, 0o600);
    const bytes = await readFile(cookie);
    assert.ok(bytes.includes(Buffer.from("MIT-MAGIC-COOKIE-1")));
    await session.stop();
    assert.equal(existsSync(cookie), false);
  });
});

test("display 1, the owner's real desktop, is refused before anything starts", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z", display: 1 });
    await assert.rejects(session.start(), /real desktop/);
    assert.equal(children.length, 0);
    assert.equal(session.isRunning(), false);
  });
});

test("if the bus reports no address, start fails and the started children are stopped", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner(null);
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    await assert.rejects(session.start(), /bus address/);
    assert.equal(children.length, 2);
    assert.equal(children[0].killed, 1);
    assert.equal(children[1].killed, 1);
    assert.equal(session.isRunning(), false);
    assert.equal(existsSync(join(dataDir, "desktop", "Xauthority")), false);
  });
});

test("starting a running session again launches nothing new", async () => {
  await withDataDir(async (dataDir) => {
    const { spawn, children } = fakeSpawner();
    const session = new DesktopSession({ spawn, dataDir, now: () => "2026-12-20T10:00:00.000Z" });
    await session.start();
    await session.start();
    assert.equal(children.length, 3);
    await session.stop();
  });
});
