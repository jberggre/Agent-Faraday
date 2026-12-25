import test from "node:test";
import assert from "node:assert/strict";
import { buildSessionSpec } from "../packages/kernel/src/desktop/sessionSpec.ts";

const DATA_DIR = "/var/lib/faraday-test/data";
const VIEWER_SOCKET = "/var/lib/faraday-test/data/desktop/viewer.sock";

function base(over: Partial<{ dataDir: string; display: number; viewerSocket: string }> = {}) {
  return { dataDir: DATA_DIR, display: 99, viewerSocket: VIEWER_SOCKET, ...over };
}

test("Xvfb uses a cookie file, no TCP listener, and no open access flag", () => {
  const spec = buildSessionSpec(base());
  assert.equal(spec.xvfb[0], "Xvfb");
  assert.ok(spec.xvfb.includes(":99"));
  assert.ok(spec.xvfb.includes("-auth"));
  assert.equal(spec.xvfb[spec.xvfb.indexOf("-auth") + 1], spec.authFile);
  const nolisten = spec.xvfb.indexOf("-nolisten");
  assert.ok(nolisten >= 0);
  assert.equal(spec.xvfb[nolisten + 1], "tcp");
  assert.equal(spec.xvfb.includes("-ac"), false);
});

test("the auth cookie lives under the data folder", () => {
  const spec = buildSessionSpec(base());
  assert.ok(spec.authFile.startsWith(`${DATA_DIR}/`));
});

test("the viewer is local only, view-only, with no clipboard sync and a unix socket", () => {
  const spec = buildSessionSpec(base());
  const v = spec.viewer;
  assert.equal(v[0], "x11vnc");
  assert.ok(v.includes("-unixsock"));
  assert.equal(v[v.indexOf("-unixsock") + 1], VIEWER_SOCKET);
  for (const flag of ["-localhost", "-viewonly", "-nosel", "-noprimary"]) {
    assert.ok(v.includes(flag), `missing ${flag}`);
  }
  const line = v.join(" ");
  assert.equal(/-listen/.test(line), false);
  assert.equal(/0\.0\.0\.0/.test(line), false);
  assert.equal(/\b100\.\d+\.\d+\.\d+\b/.test(line), false);
});

test("the private bus is held by dbus-daemon", () => {
  const spec = buildSessionSpec(base());
  assert.equal(spec.dbus[0], "dbus-daemon");
});

test("env is built from scratch and never copies the caller's bus or AT-SPI keys", () => {
  const saved: Record<string, string | undefined> = {};
  const fake: Record<string, string> = {
    DBUS_SESSION_BUS_ADDRESS: "unix:path=/run/user/1000/bus",
    AT_SPI_BUS_ADDRESS: "unix:path=/run/user/1000/at-spi/bus",
    DISPLAY: ":1",
    XAUTHORITY: "/home/owner/.Xauthority",
    SSH_AUTH_SOCK: "/tmp/agent.sock",
  };
  for (const k of Object.keys(fake)) {
    saved[k] = process.env[k];
    process.env[k] = fake[k];
  }
  try {
    const spec = buildSessionSpec(base());
    const keys = Object.keys(spec.env);
    for (const k of keys) {
      assert.equal(k.startsWith("DBUS_SESSION"), false);
      assert.equal(k.startsWith("AT_SPI"), false);
    }
    assert.deepEqual(keys.sort(), ["DISPLAY", "HOME", "PATH", "XAUTHORITY"]);
    assert.equal(spec.env.DISPLAY, ":99");
    assert.equal(spec.env.XAUTHORITY, spec.authFile);
    assert.equal(JSON.stringify(spec).includes("/run/user/1000"), false);
    assert.equal(JSON.stringify(spec).includes("/home/owner"), false);
    assert.equal(JSON.stringify(spec).includes("/tmp/agent.sock"), false);
  } finally {
    for (const k of Object.keys(fake)) {
      if (saved[k] === undefined) delete process.env[k];
      else process.env[k] = saved[k];
    }
  }
});

test("HOME is the desktop profile folder inside the data folder", () => {
  const spec = buildSessionSpec(base());
  assert.ok(spec.env.HOME.startsWith(`${DATA_DIR}/`));
  assert.notEqual(spec.env.HOME, process.env.HOME);
});

test("display 1 is refused because that is the owner's real desktop", () => {
  assert.throws(() => buildSessionSpec(base({ display: 1 })), /real desktop/);
});

test("a non-integer or negative display is refused", () => {
  assert.throws(() => buildSessionSpec(base({ display: 2.5 })));
  assert.throws(() => buildSessionSpec(base({ display: -1 })));
});

test("a relative data folder is refused", () => {
  assert.throws(() => buildSessionSpec(base({ dataDir: "data" })));
});

test("a viewer socket inside the X11 socket folder is refused", () => {
  assert.throws(() => buildSessionSpec(base({ viewerSocket: "/tmp/.X11-unix/X99" })));
});
