// A stand-in daemon for the watchdog tests. It starts two `sleep` process groups and the real
// watchdog, prints one JSON line with their pids, then hangs its own event loop forever.
// argv[2] is a JSON object: { dir, deadline, pollMs }.
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { launchWatchdog } from "../../apps/daemon/src/desktopSpawn.ts";

const args = JSON.parse(process.argv[2] ?? "{}") as { dir: string; deadline: string; pollMs: number; hang: boolean };
const env = { PATH: "/usr/bin:/bin" };
const sleeps = [0, 1].map(() => spawn("sleep", ["120"], { env, stdio: "ignore", detached: true }));
const pids = sleeps.map((child) => child.pid ?? 0);
const pidsFile = join(args.dir, "pids.json");
writeFileSync(pidsFile, JSON.stringify(pids), { mode: 0o600 });
const watchdog = launchWatchdog({
  pidsFile,
  deadline: args.deadline,
  parentPid: process.pid,
  stopFile: join(args.dir, "stop"),
  display: 99,
  pollMs: args.pollMs,
});
process.stdout.write(`${JSON.stringify({ sleeps: pids, watchdog: watchdog.pid })}\n`);
if (args.hang) {
  // A hung event loop: no timer, no I/O and no signal handler in this process runs again.
  const until = Date.now() + 120_000;
  while (Date.now() < until) {
    // spin
  }
}
setInterval(() => undefined, 60_000);
