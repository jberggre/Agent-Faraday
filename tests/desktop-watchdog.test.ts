// The desktop watchdog is its own process. These tests use real `sleep` process groups as fake Xvfb
// and driver children, and a stand-in daemon that starts the watchdog and then hangs its event loop.
// The watchdog must kill the groups on the deadline, on parent death, on the stop file and on SIGTERM,
// and a hung daemon must not stop it. Nothing here opens a display.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { alive, killDecision, validPgids } from "../packages/kernel/src/desktop/watchdog.ts";

const HELPER = fileURLToPath(new URL("./helpers/hungDaemon.ts", import.meta.url));

// alive() reads /proc and treats a zombie as dead: a hung daemon never reaps its killed children.
async function waitFor(check: () => boolean, ms: number): Promise<boolean> {
  const until = Date.now() + ms;
  while (Date.now() < until) {
    if (check()) return true;
    await new Promise((r) => setTimeout(r, 50));
  }
  return check();
}

type Started = { daemon: ChildProcess; sleeps: number[]; watchdog: number; dir: string };

async function startFakeDaemon(t: test.TestContext, deadlineMs: number, hang: boolean): Promise<Started> {
  const dir = mkdtempSync(join(tmpdir(), "faraday-watchdog-"));
  const deadline = new Date(Date.now() + deadlineMs).toISOString();
  const daemon = spawn(process.execPath, ["--disable-warning=ExperimentalWarning", HELPER, JSON.stringify({ dir, deadline, pollMs: 100, hang })], {
    env: { PATH: "/usr/bin:/bin" },
    stdio: ["ignore", "pipe", "inherit"],
  });
  const line = await new Promise<string>((resolve, reject) => {
    let buf = "";
    daemon.stdout?.setEncoding("utf8");
    daemon.stdout?.on("data", (c: string) => {
      buf += c;
      const end = buf.indexOf("\n");
      if (end >= 0) resolve(buf.slice(0, end));
    });
    daemon.once("exit", () => reject(new Error("fake daemon exited early")));
  });
  const parsed = JSON.parse(line) as { sleeps: number[]; watchdog: number };
  const started = { daemon, dir, ...parsed };
  t.after(() => {
    for (const pid of [...started.sleeps, started.watchdog]) {
      try { process.kill(pid, "SIGKILL"); } catch { /* gone */ }
    }
    try { daemon.kill("SIGKILL"); } catch { /* gone */ }
    rmSync(dir, { recursive: true, force: true });
  });
  return started;
}

test("a hung daemon does not stop the watchdog: the deadline kills the children", async (t) => {
  const s = await startFakeDaemon(t, 1500, true);
  assert.ok(s.sleeps.every(alive), "the children run before the deadline");
  assert.ok(await waitFor(() => !s.sleeps.some(alive), 6000), "the children die at the deadline");
  assert.ok(alive(s.daemon.pid ?? 0), "the daemon is still alive and hung");
  assert.ok(await waitFor(() => !alive(s.watchdog), 3000), "the watchdog exits after its work");
});

test("the watchdog kills the children when its parent daemon dies", async (t) => {
  const s = await startFakeDaemon(t, 60_000, false);
  s.daemon.kill("SIGKILL");
  assert.ok(await waitFor(() => !s.sleeps.some(alive), 5000));
  assert.ok(await waitFor(() => !alive(s.watchdog), 3000));
});

test("the stop file makes the watchdog kill the children, even with the daemon hung", async (t) => {
  const s = await startFakeDaemon(t, 60_000, true);
  writeFileSync(join(s.dir, "stop"), "stop\n");
  assert.ok(await waitFor(() => !s.sleeps.some(alive), 5000));
  assert.ok(alive(s.daemon.pid ?? 0));
});

/** True once the watchdog installed its handlers. Node catches SIGTERM from the start, so this reads
 *  the SIGHUP bit (bit 0 of SigCgt), which the watchdog installs together with SIGTERM and SIGINT. */
function catchesSigterm(pid: number): boolean {
  try {
    const line = readFileSync(`/proc/${pid}/status`, "utf8").split("\n").find((l) => l.startsWith("SigCgt:"));
    return line !== undefined && (BigInt(`0x${line.slice(7).trim()}`) & 1n) !== 0n;
  } catch {
    return false;
  }
}

test("SIGTERM to the watchdog kills the children first", async (t) => {
  const s = await startFakeDaemon(t, 60_000, true);
  assert.ok(await waitFor(() => catchesSigterm(s.watchdog), 5000), "the watchdog installs its signal handlers");
  process.kill(s.watchdog, "SIGTERM");
  assert.ok(await waitFor(() => !s.sleeps.some(alive), 5000));
});

test("killDecision: deadline, parent gone and stop file each mean kill; otherwise wait", () => {
  const base = { now: "2026-12-20T10:00:00.000Z", deadline: "2026-12-20T10:05:00.000Z", parentAlive: true, stopRequested: false };
  assert.equal(killDecision(base), null);
  assert.match(killDecision({ ...base, now: "2026-12-20T10:05:00.000Z" }) ?? "", /deadline/);
  assert.match(killDecision({ ...base, parentAlive: false }) ?? "", /daemon/);
  assert.match(killDecision({ ...base, stopRequested: true }) ?? "", /stop/);
  assert.match(killDecision({ ...base, deadline: "not a time" }) ?? "", /deadline/, "a bad deadline kills rather than waits");
});

test("validPgids drops 0, 1, negatives, the watchdog itself and anything that is not a number", () => {
  assert.deepEqual(validPgids([0, 1, -5, 4001, "x", 4002.5, 4003], 4003), [4001]);
});
