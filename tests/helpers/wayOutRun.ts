// Runs a shell line in an empty network, joined to the outside only by the given way out.
import { execFile } from "node:child_process";
import type { WayOut } from "../../apps/sys/src/wayOut.ts";

export function runProcessForTest(way: WayOut, command: string): Promise<string> {
  const args = ["--die-with-parent", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", ...way.args, "--", ...way.run("/bin/sh", ["-c", command])];
  return new Promise((done) => execFile("/usr/bin/bwrap", args, { timeout: 30_000 }, (_error, stdout, stderr) => done(`${stdout}${stderr}`)));
}
