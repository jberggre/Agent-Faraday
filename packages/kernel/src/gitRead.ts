// The git_status and git_diff tools: read only, shut in like any command, and never printing a sign-in file.

import { realpathSync } from "node:fs";
import { join } from "node:path";
import { isSignInPath, runCommand } from "@faraday/sys";

export async function readGit(folder: string, action: "status" | "diff", path?: string, staged?: boolean): Promise<string> {
  const quote = (text: string) => `'${text.replace(/'/g, "'\\''")}'`;
  const run = (command: string) => runCommand({ workspaceRoot: folder, command, timeoutMs: 15_000, network: false });
  const quoted = path ? ` -- ${quote(path)}` : "";
  const cached = staged ? " --cached" : "";
  let command = "git status --short --branch";
  if (action === "diff") {
    // A diff prints what is in the files, so sign-in files are left out of it by name. Without renames, or one could
    // be printed under another name.
    command = `git diff --no-renames${cached}${quoted}`;
    const listed = await run(`git diff --no-renames --name-only -z${cached}${quoted}`);
    const top = realpathSync(folder);
    const names = listed.stdout.split("\0").map((name) => name.trim()).filter(Boolean);
    const kept = names.filter((name) => !isSignInPath(join(top, name)));
    if (kept.length < names.length) {
      if (kept.length === 0) return "(no diff to show: only sign-in files changed, and those are not read)";
      command = `git diff --no-renames${cached} -- ${kept.map((name) => quote(`:(top,literal)${name}`)).join(" ")}`;
    }
  }
  const result = await run(command);
  const output = [result.stdout.trim(), result.stderr.trim()].filter(Boolean).join("\n");
  return output || (action === "diff" ? "(no diff)" : "(clean)");
}
