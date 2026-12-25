// Starting with the computer: a systemd user service, added only when the owner says yes. `faraday autostart remove`
// takes it away. An owner who already starts Faraday some other way gets no second service.
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

const UNIT = "faraday-autostart.service";
const MARK = "# X-Faraday-Entry=autostart";

const unitDir = (env) => join(env.XDG_CONFIG_HOME || join(env.HOME || ".", ".config"), "systemd", "user");
const ours = (file) => readFileSync(file, "utf8").split("\n").includes(MARK);

function systemctl(args) {
  return spawnSync("systemctl", ["--user", ...args], { stdio: "ignore", timeout: 15_000 }).status === 0;
}

/** Names a service of Faraday's own goes by, whatever it runs. */
const OWN_NAME = /^faraday(-app|-daemon|-server)?\.service$/i;
/** A command that runs Faraday's program. Backups, bridges and timers that only mention Faraday are not this. */
const RUNS_FARADAY = /apps\/daemon\/src\/main|bin\/faraday(\.mjs)?(?![\w.-])|(^|[\s"'=/])faraday["']?\s+(app|start|daemon)\b/i;

/** Other services that start Faraday. With `enabledOnly`, just the ones that start by themselves. */
export function otherServices(env = process.env, enabledOnly = false) {
  const dir = unitDir(env);
  const list = (path) => {
    try {
      return readdirSync(path);
    } catch {
      return [];
    }
  };
  const starts = (path) => {
    try {
      return readFileSync(path, "utf8").split("\n").some((line) => line.startsWith("ExecStart=") && RUNS_FARADAY.test(line.slice("ExecStart=".length)));
    } catch {
      return false;
    }
  };
  const names = enabledOnly
    ? list(dir).filter((entry) => /\.(wants|requires)$/.test(entry)).flatMap((entry) => list(join(dir, entry)))
    : list(dir);
  return [...new Set(names)].filter((name) => name.endsWith(".service") && name !== UNIT && (OWN_NAME.test(name) || starts(join(dir, name)))).sort();
}

export function addAutostart({ env = process.env, platform = process.platform, root, node = process.execPath, run = systemctl }) {
  if (platform !== "linux") return { ok: false, message: "Starting with the computer is set up for Linux only." };
  const file = join(unitDir(env), UNIT);
  if (existsSync(file) && !ours(file)) return { ok: false, message: `There is already another service at ${file}. It was left as it is.` };
  const others = otherServices(env, true);
  if (others.length > 0) return { ok: false, message: `Faraday already seems to start with this computer (${others.join(", ")}), so nothing was added.` };

  const daemon = join(root, "apps", "daemon", "src", "main.ts");
  // The service gets little from the login shell, so what Faraday needs to find its programs and data is written down.
  const kept = ["PATH", "FARADAY_HOME", "FARADAY_PORT", "FARADAY_HOST", "XDG_DATA_HOME"].filter((name) => env[name]).map((name) => `${name}=${env[name]}`);
  // These characters have their own meaning in a service file. Refusing them is safer than escaping them.
  if ([node, root, ...kept].some((word) => /["`$\\%\r\n]/.test(word))) return { ok: false, message: "The service can't be made: a folder name has a character it can't hold." };
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(
    file,
    [
      MARK,
      "[Unit]",
      "Description=Faraday",
      "StartLimitIntervalSec=300",
      "StartLimitBurst=5",
      "",
      "[Service]",
      `ExecStart="${node}" --disable-warning=ExperimentalWarning "${daemon}"`,
      ...kept.map((pair) => `Environment="${pair}"`),
      "Restart=on-failure",
      "RestartSec=10",
      "",
      "[Install]",
      "WantedBy=default.target",
      "",
    ].join("\n"),
    { mode: 0o600 },
  );
  // Enabled and not started: the Faraday that is running now keeps the port until the computer is restarted.
  if (!run(["daemon-reload"]) || !run(["enable", UNIT])) {
    rmSync(file, { force: true });
    return { ok: false, message: "This computer's service manager did not accept it, so nothing was added." };
  }
  return { ok: true, message: "Faraday will start by itself from the next time you log in. To turn that off: node bin/faraday.mjs autostart remove" };
}

export function removeAutostart({ env = process.env, run = systemctl }) {
  const file = join(unitDir(env), UNIT);
  if (!existsSync(file)) return { ok: true, message: "Faraday was not set to start with this computer by this command." };
  if (!ours(file)) return { ok: false, message: `The service at ${file} was not made by Faraday. It was left as it is.` };
  // Disable only: a Faraday that is running keeps running.
  const disabled = run(["disable", UNIT]);
  rmSync(file);
  if (!disabled) rmSync(join(unitDir(env), "default.target.wants", UNIT), { force: true });
  run(["daemon-reload"]);
  return { ok: true, message: "Faraday no longer starts with this computer. If it is running now, it keeps running until you stop it." };
}

/** Asks once, at a start from a terminal. Anything but yes means no. */
export async function offerAutostart({ interactive, ask, say = console.log, dataDir, run = systemctl, ...options }) {
  const { env = process.env, platform = process.platform } = options;
  const answered = join(dataDir, "autostart-asked");
  if (!interactive || platform !== "linux" || existsSync(answered) || existsSync(join(unitDir(env), UNIT))) return;
  // Any service of Faraday's, even one that is switched off, means its owner has already made this choice.
  if (otherServices(env).length > 0 || !run(["show-environment"])) return;
  const answer = await ask("Start Faraday by itself when you log in to this computer? [y/N] ");
  mkdirSync(dataDir, { recursive: true });
  writeFileSync(answered, "");
  if (/^y(es)?$/i.test(answer.trim())) say(addAutostart({ ...options, run }).message);
  else say("Not added. You can add it later: node bin/faraday.mjs autostart add");
}
