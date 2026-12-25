#!/usr/bin/env node
// CLI smoke: Demo model only, temp FARADAY_HOME and temp workspace.
// 1. Full-screen TUI through a real PTY (script(1)).
// 2. Plain line REPL through --no-tui.
// Leaves no daemon and no temp files behind.

import { spawnSync } from "node:child_process";
import { cpSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const tmp = mkdtempSync(join(tmpdir(), "faraday-cli-smoke-"));
const home = join(tmp, "home");
const workspace = join(tmp, "calc-demo");
cpSync(join(root, "fixtures", "calc-demo"), workspace, { recursive: true });

function freePort() {
  return new Promise((resolvePort, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close(() => resolvePort(port));
    });
  });
}

const port = await freePort();
const env = {
  ...process.env,
  FARADAY_HOME: home,
  FARADAY_WORK_DIR: join(tmp, "work"),
  FARADAY_PORT: String(port),
  FARADAY_NO_OPEN: "1",
  FARADAY_FORCE_DEMO: "1",
  TERM: "xterm-256color",
  FORCE_COLOR: "0",
};

function fail(message, output) {
  console.error(`FAIL: ${message}`);
  if (output) console.error(output.slice(-3000));
  process.exitCode = 1;
}

try {
  // Start/reuse a quiet daemon for the TUI session.
  const tuiInput = `(sleep 2; printf '%s' 'Explain what is in this project.'; sleep 1; printf '\\r'; sleep 8; printf '\\x11') | script -qefc "node bin/faraday.mjs --workspace '${workspace}' --mode ask --route private" /dev/null`;
  const tui = spawnSync("bash", ["-lc", tuiInput], { cwd: root, env, encoding: "utf8", timeout: 35_000, maxBuffer: 8 * 1024 * 1024 });
  const tuiOut = `${tui.stdout ?? ""}${tui.stderr ?? ""}`;
  if (tui.status !== 0) {
    fail(`TUI smoke exited with ${String(tui.status)}`, tuiOut);
  } else if (!tuiOut.includes("| __|") || !tuiOut.includes("// CHAT")) {
    fail("TUI did not draw the Faraday wordmark header", tuiOut);
  } else if (!tuiOut.includes("FARADAY") || !/fs_list|Read before writing|project files are listed/.test(tuiOut)) {
    fail("TUI did not show the conversation", tuiOut);
  } else if (/database is not open|Unhandled|TypeError/i.test(tuiOut)) {
    fail("TUI reported an internal error", tuiOut);
  } else {
    console.log("PASS cli tui: 80x24 layout, sent a Demo turn, left with Ctrl+Q");
  }

  // Plain line REPL fallback with --no-tui (also the path for FARADAY_TUI=0).
  const lineInput = `(sleep 1; printf '%s\\n' 'Explain what is in this project.'; sleep 10; printf '/quit\\n') | node bin/faraday.mjs --no-tui --workspace '${workspace}' --mode ask --route private`;
  const line = spawnSync("bash", ["-lc", lineInput], {
    cwd: root,
    env,
    encoding: "utf8",
    timeout: 30_000,
    maxBuffer: 8 * 1024 * 1024,
  });
  const lineOut = `${line.stdout ?? ""}${line.stderr ?? ""}`;
  if (line.status !== 0) {
    fail(`line REPL exited with ${String(line.status)}`, lineOut);
  } else if (!lineOut.includes("Faraday 2 line mode")) {
    fail("line REPL did not start", lineOut);
  } else if (!lineOut.includes("FARADAY") || !/project files are listed|fs_list|READY|Explain/.test(lineOut)) {
    fail("line REPL did not print an answer", lineOut);
  } else if (/database is not open|Unhandled|TypeError/i.test(lineOut)) {
    fail("line REPL reported an internal error", lineOut);
  } else {
    console.log("PASS cli line mode: --no-tui fallback, Demo turn, /quit");
  }

  const stop = spawnSync(process.execPath, ["bin/faraday.mjs", "stop"], { cwd: root, env, encoding: "utf8", timeout: 15_000 });
  if (stop.status !== 0 && !/not running/i.test(`${stop.stdout}${stop.stderr}`)) {
    fail("daemon did not stop cleanly", `${stop.stdout}${stop.stderr}`);
  }
} finally {
  spawnSync(process.execPath, ["bin/faraday.mjs", "stop"], { cwd: root, env, encoding: "utf8", timeout: 15_000 });
  rmSync(tmp, { recursive: true, force: true });
}

if (!process.exitCode) console.log("CLI smoke passed.");
