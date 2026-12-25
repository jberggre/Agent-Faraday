#!/usr/bin/env node
// Faraday 2 launcher.
//   faraday            open the CLI console (starts/reuses the daemon, no browser)
//   faraday app        start the daemon and open the web app
//   faraday <command>  delegate to the CLI

import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, openSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { fileURLToPath } from "node:url";
import { addAutostart, offerAutostart, removeAutostart } from "../scripts/autostart.mjs";
import { ensureWeb } from "../scripts/ensure-web.mjs";
import { addMenuEntry, offerMenuEntry, removeMenuEntry } from "../scripts/menu-entry.mjs";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const argv = process.argv.slice(2);
const nodeArgs = ["--disable-warning=ExperimentalWarning"];

function dataDir() {
  if (process.env.FARADAY_HOME) return resolve(process.env.FARADAY_HOME);
  const xdg = process.env.XDG_DATA_HOME;
  return resolve(xdg ? join(xdg, "faraday", "v2") : join(process.env.HOME || ".", ".local", "share", "faraday", "v2"));
}

function readJson(path) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return null;
  }
}

function readToken(dir) {
  try {
    return readFileSync(join(dir, "control.token"), "utf8").trim();
  } catch {
    return "";
  }
}

function isAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function looksLikeFaraday(pid) {
  if (!isAlive(pid)) return false;
  try {
    const cmdline = readFileSync(`/proc/${pid}/cmdline`, "utf8");
    return /faraday|daemon\/src\/main|apps\/daemon/i.test(cmdline);
  } catch {
    return true;
  }
}

/** When the process began (Linux). With the pid it names one process, so a reused pid is never mistaken for it. */
function startedAt(pid) {
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, "utf8");
    return stat.slice(stat.lastIndexOf(")") + 2).split(" ")[19] ?? null;
  } catch {
    return null;
  }
}

/** Waits up to `ms` for the process to end. */
async function ended(pid, ms) {
  for (const until = Date.now() + ms; Date.now() < until; ) {
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 150));
    if (!isAlive(pid)) return true;
  }
  return false;
}

async function healthOk(control, dir) {
  if (!control?.url) return false;
  try {
    const res = await fetch(new URL("api/health", control.url), {
      headers: { authorization: `Bearer ${readToken(dir)}` },
      signal: AbortSignal.timeout(1500),
    });
    return res.ok;
  } catch {
    return false;
  }
}

async function runningInfo(dir) {
  const control = readJson(join(dir, "control.json"));
  if (!control?.pid || !looksLikeFaraday(control.pid)) return null;
  if (!(await healthOk(control, dir))) return null;
  return control;
}

function portFree(port, host) {
  return new Promise((resolvePromise) => {
    const probe = createServer();
    probe.once("error", () => resolvePromise(false));
    probe.once("listening", () => probe.close(() => resolvePromise(true)));
    probe.listen(port, host);
  });
}

function openBrowser(url) {
  if (process.env.FARADAY_NO_OPEN === "1") return;
  const platform = process.platform;
  let command = "xdg-open";
  let args = [url];
  if (platform === "darwin") {
    command = "open";
  } else if (platform === "win32") {
    command = "cmd";
    args = ["/c", "start", "", url];
  } else if (!process.env.DISPLAY && !process.env.WAYLAND_DISPLAY) {
    return;
  }
  try {
    const child = spawn(command, args, { detached: true, stdio: "ignore" });
    child.on("error", () => {});
    child.unref();
  } catch {
    // The URL is printed, so opening a browser is best effort.
  }
}

async function statusCommand(dir) {
  const info = await runningInfo(dir);
  if (info) {
    console.log(`Faraday 2 is running at ${info.url} (pid ${info.pid})`);
    console.log(`Data folder: ${info.dataDir ?? dir}`);
    return 0;
  }
  console.log("Faraday 2 is not running.");
  console.log(`Data folder: ${dir}`);
  return 1;
}

async function stopCommand(dir) {
  const control = readJson(join(dir, "control.json"));
  if (!control?.pid || !isAlive(control.pid)) {
    if (existsSync(join(dir, "control.json"))) rmSync(join(dir, "control.json"), { force: true });
    console.log("Faraday 2 is not running.");
    return 0;
  }
  if (!looksLikeFaraday(control.pid)) {
    rmSync(join(dir, "control.json"), { force: true });
    console.log("Removed a stale control file; that process is not Faraday.");
    return 0;
  }
  const born = startedAt(control.pid);
  process.kill(control.pid, "SIGTERM");
  let gone = await ended(control.pid, 4500);
  // The daemon removes control.json as its last step, after its data is saved. Until then it gets longer.
  if (!gone && readJson(join(dir, "control.json"))?.pid === control.pid) gone = await ended(control.pid, 10_000);
  let forced = false;
  // Force only the very process that was asked to stop, checked again now.
  if (!gone && born !== null && startedAt(control.pid) === born && looksLikeFaraday(control.pid)) {
    try {
      process.kill(control.pid, "SIGKILL");
      forced = true;
    } catch {
      // It ended on its own just now.
    }
    gone = await ended(control.pid, 3000);
  }
  if (gone) {
    rmSync(join(dir, "control.json"), { force: true });
    console.log(`Stopped Faraday 2 (pid ${control.pid})${forced ? " by force: it did not exit by itself" : ""}.`);
    return 0;
  }
  console.error(`Faraday did not stop after SIGTERM (pid ${control.pid}).`);
  return 1;
}

async function ensureDaemon(dir, options) {
  const explicitPort = options.port !== undefined;
  let port = options.port ?? Number(process.env.FARADAY_PORT ?? "3210");
  const host = process.env.FARADAY_HOST ?? "127.0.0.1";
  if (!Number.isFinite(port) || port <= 0) port = 3210;

  const existing = await runningInfo(dir);
  if (existing) {
    if (explicitPort && existing.port !== port) {
      return { ok: false, error: `Faraday 2 is already running at ${existing.url}. Stop it first or use that port.` };
    }
    return { ok: true, control: existing, already: true };
  }
  if (options.noOpen) process.env.FARADAY_NO_OPEN = "1";

  if (options.needWeb && !ensureWeb({ quiet: Boolean(options.quiet) })) {
    return { ok: false, error: "The web UI could not be built." };
  }

  if (!(await portFree(port, host))) {
    if (explicitPort || process.env.FARADAY_PORT) {
      return { ok: false, error: `Port ${port} on ${host} is already in use. Stop the other program, run "faraday stop", or pick another port.` };
    }
    let found = 0;
    for (let candidate = port + 1; candidate <= port + 20; candidate++) {
      if (await portFree(candidate, host)) {
        found = candidate;
        break;
      }
    }
    if (!found) return { ok: false, error: `Ports ${port}-${port + 20} are all busy. Stop another program or choose a port with --port.` };
    if (!options.quiet) console.log(`Port ${port} is busy; using port ${found} instead.`);
    port = found;
  }

  mkdirSync(dir, { recursive: true });
  const logPath = join(dir, "daemon.log");
  const logFd = openSync(logPath, "a");
  const child = spawn(process.execPath, [...nodeArgs, join(root, "apps/daemon/src/main.ts")], {
    cwd: root,
    env: {
      ...process.env,
      FARADAY_HOME: dir,
      FARADAY_PORT: String(port),
      FARADAY_HOST: host,
      FARADAY_NO_OPEN: options.noOpen ? "1" : "",
    },
    detached: true,
    stdio: ["ignore", logFd, logFd],
  });
  child.unref();

  let control = null;
  for (let i = 0; i < 100; i++) {
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 200));
    const candidate = readJson(join(dir, "control.json"));
    if (candidate?.pid && candidate.port === port && (await healthOk(candidate, dir))) {
      control = candidate;
      break;
    }
    if (!isAlive(child.pid)) break;
  }

  if (!control) {
    let tail = "";
    try {
      tail = readFileSync(logPath, "utf8").trim().split("\n").slice(-12).join("\n");
    } catch {
      // no log
    }
    return { ok: false, error: `Faraday 2 daemon did not start.${tail ? `\nLast daemon log lines (${logPath}):\n${tail}` : ""}` };
  }
  return { ok: true, control, already: false };
}

// The page carries no key. A browser is let in by a link holding a one-time code, which the running Faraday gives only to
// someone who can read its key file.
async function entryLink(dir, control) {
  try {
    const res = await fetch(new URL("api/enter/code", control.url), {
      method: "POST",
      headers: { authorization: `Bearer ${readToken(dir)}` },
      signal: AbortSignal.timeout(3000),
    });
    const answer = await res.json();
    return res.ok && typeof answer.link === "string" ? answer.link : null;
  } catch {
    return null;
  }
}

async function openCommand(dir, noOpen) {
  const control = await runningInfo(dir);
  const link = control ? await entryLink(dir, control) : null;
  if (!link) {
    console.error(control ? "Faraday did not give a link. Stop it and start it again." : "Faraday is not running. Start it first.");
    return 1;
  }
  console.log("This link lets one browser in, once, within ten minutes:");
  console.log(`  ${link}`);
  console.log("After that the bookmark works in that browser.");
  if (!noOpen) openBrowser(link);
  return 0;
}

async function startCommand(dir, options) {
  const result = await ensureDaemon(dir, options);
  if (!result.ok) {
    console.error(result.error);
    return 1;
  }
  const control = result.control;
  if (!options.quiet) {
    if (result.already) console.log(`Faraday 2 is already running at ${control.url}`);
    else console.log(`Faraday 2 is running at ${control.url}`);
    console.log(`Data folder: ${control.dataDir ?? dir}`);
    console.log(`Control token file: ${join(dir, "control.token")}`);
    console.log("To let a new browser in: faraday open");
    console.log("Stop it with: faraday stop");
  }
  if (!options.noOpen) openBrowser((await entryLink(dir, control)) ?? control.url);
  return 0;
}

async function question(text) {
  const lines = createInterface({ input: process.stdin, output: process.stdout });
  // Ctrl-D or Ctrl-C at the question means no.
  const closed = new Promise((done) => lines.once("close", () => done("")));
  const answer = await Promise.race([lines.question(text).catch(() => ""), closed]);
  lines.close();
  return answer;
}

function menuCommand(word) {
  const act = { add: () => addMenuEntry({ root }), remove: () => removeMenuEntry({}) }[word];
  const result = act ? act() : { ok: false, message: "Use: faraday menu add, or faraday menu remove" };
  console.log(result.message);
  return result.ok ? 0 : 1;
}

function autostartCommand(word) {
  if (word === "add" && !ensureWeb({ quiet: false })) return 1;
  const act = { add: () => addAutostart({ root }), remove: () => removeAutostart({}) }[word];
  const result = act ? act() : { ok: false, message: "Use: faraday autostart add, or faraday autostart remove" };
  console.log(result.message);
  return result.ok ? 0 : 1;
}

function runCli(cliArgs, extraEnv = {}) {
  const result = spawnSync(process.execPath, [...nodeArgs, join(root, "apps/cli/src/main.ts"), ...cliArgs], {
    cwd: process.cwd(),
    env: { ...process.env, FARADAY_HOME: dataDir(), ...extraEnv },
    stdio: "inherit",
  });
  return typeof result.status === "number" ? result.status : 1;
}

async function main() {
  const dir = dataDir();
  const first = argv[0];
  if (first === "--version" || first === "version") {
    console.log("faraday 2.0.0-beta.1");
    return;
  }
  if (first === "--help" || first === "-h" || first === "help") {
    process.exitCode = runCli(["--help"]);
    return;
  }
  if (first === "status") {
    process.exitCode = await statusCommand(dir);
    return;
  }
  if (first === "stop") {
    process.exitCode = await stopCommand(dir);
    return;
  }
  if (first === "open") {
    process.exitCode = await openCommand(dir, argv.includes("--no-open") || process.env.FARADAY_NO_OPEN === "1");
    return;
  }
  if (first === "autostart") {
    process.exitCode = autostartCommand(argv[1]);
    return;
  }
  if (first === "menu") {
    process.exitCode = menuCommand(argv[1]);
    return;
  }
  const appCommands = ["start", "serve", "app", "dashboard", "workbench"];
  if (appCommands.includes(first)) {
    const rest = argv.slice(1);
    if (rest.includes("--help") || rest.includes("-h")) {
      process.exitCode = runCli(["--help"]);
      return;
    }
    const options = { noOpen: rest.includes("--no-open") || process.env.FARADAY_NO_OPEN === "1", port: undefined, quiet: false, needWeb: true };
    for (let i = 0; i < rest.length; i++) {
      if (rest[i] === "--port") {
        options.port = Number(rest[i + 1]);
        i++;
      } else if (rest[i].startsWith("--port=")) {
        options.port = Number(rest[i].slice(7));
      }
    }
    process.exitCode = await startCommand(dir, options);
    if (process.exitCode === 0) {
      const terminal = { interactive: Boolean(process.stdin.isTTY && process.stdout.isTTY), ask: question, dataDir: dir, root };
      await offerMenuEntry(terminal);
      await offerAutostart(terminal);
    }
    return;
  }
  // No arguments or CLI flags: open the CLI console. Start/reuse the daemon
  // quietly so the CLI and the web app share one store, but do not open a browser.
  const cliArgs = argv;
  const options = { noOpen: true, port: undefined, quiet: true, needWeb: false };
  for (let i = 0; i < cliArgs.length; i++) {
    if (cliArgs[i] === "--port") {
      options.port = Number(cliArgs[i + 1]);
      i++;
    } else if (cliArgs[i].startsWith("--port=")) {
      options.port = Number(cliArgs[i].slice(7));
    }
  }
  const daemon = await ensureDaemon(dir, options);
  if (!daemon.ok) {
    console.error(daemon.error);
    process.exitCode = 1;
    return;
  }
  const token = readToken(dir);
  process.exitCode = runCli(cliArgs, {
    FARADAY_DAEMON_URL: daemon.control.url,
    FARADAY_DAEMON_TOKEN: token,
  });
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
