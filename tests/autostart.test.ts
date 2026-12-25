import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { addAutostart, offerAutostart, removeAutostart } from "../scripts/autostart.mjs";

function place(t: test.TestContext) {
  const base = mkdtempSync(join(tmpdir(), "autostart-"));
  t.after(() => rmSync(base, { recursive: true, force: true }));
  const env = { HOME: base, PATH: "/usr/bin:/bin" };
  const units = join(base, ".config/systemd/user");
  const file = join(units, "faraday-autostart.service");
  const calls: string[] = [];
  const run = (args: string[]) => (calls.push(args.join(" ")), true);
  const options = { env, platform: "linux", root: "/opt/my faraday", node: "/usr/bin/node", dataDir: join(base, "data"), run };
  return { env, units, file, calls, options };
}

test("the service is enabled but not started, and can be taken away again", (t) => {
  const { file, calls, options } = place(t);
  assert.equal(addAutostart(options).ok, true);
  const text = readFileSync(file, "utf8");
  assert.match(text, /^ExecStart="\/usr\/bin\/node" --disable-warning=ExperimentalWarning "\/opt\/my faraday\/apps\/daemon\/src\/main\.ts"$/m);
  assert.match(text, /^Environment="PATH=\/usr\/bin:\/bin"$/m);
  assert.match(text, /^WantedBy=default\.target$/m);
  assert.deepEqual(calls, ["daemon-reload", "enable faraday-autostart.service"]);
  assert.equal(removeAutostart(options).ok, true);
  assert.equal(existsSync(file), false);
  assert.ok(calls.includes("disable faraday-autostart.service"));
  assert.ok(!calls.some((c) => /\b(start|stop|--now)\b/.test(c)), "a running Faraday is neither started nor stopped");
});

test("nothing is added when Faraday already starts some other way", async (t) => {
  const { units, file, options } = place(t);
  mkdirSync(join(units, "default.target.wants"), { recursive: true });
  writeFileSync(join(units, "faraday-app.service"), "[Service]\nExecStart=/usr/bin/node x\n");
  writeFileSync(join(units, "default.target.wants", "faraday-app.service"), "");
  const result = addAutostart(options);
  assert.equal(result.ok, false);
  assert.match(result.message, /faraday-app\.service/);
  assert.equal(existsSync(file), false);
  let asked = 0;
  await offerAutostart({ ...options, interactive: true, ask: async () => (asked++, "y"), say: () => {} });
  assert.equal(asked, 0);
});

test("a switched-off Faraday service stops the offer but not the command", async (t) => {
  const { units, options } = place(t);
  mkdirSync(units, { recursive: true });
  writeFileSync(join(units, "faraday-old.service"), "[Service]\nExecStart=/usr/bin/node /srv/old/bin/faraday.mjs app\n");
  let asked = 0;
  await offerAutostart({ ...options, interactive: true, ask: async () => (asked++, "y"), say: () => {} });
  assert.equal(asked, 0);
  assert.equal(addAutostart(options).ok, true);
});

test("it is offered once, and added only after a yes", async (t) => {
  for (const [answer, added] of [["", false], ["n", false], ["y", true], ["Yes", true]] as const) {
    const { file, options } = place(t);
    let asked = 0;
    const ask = async () => (asked++, answer);
    await offerAutostart({ ...options, interactive: true, ask, say: () => {} });
    await offerAutostart({ ...options, interactive: true, ask, say: () => {} });
    assert.equal(asked, 1);
    assert.equal(existsSync(file), added);
  }
});

test("no offer without a terminal or a service manager, and a refused enable leaves nothing behind", async (t) => {
  const { file, options } = place(t);
  let asked = 0;
  const ask = async () => (asked++, "y");
  await offerAutostart({ ...options, interactive: false, ask });
  await offerAutostart({ ...options, interactive: true, ask, run: () => false });
  assert.equal(asked, 0);
  assert.equal(addAutostart({ ...options, run: (args) => args[0] !== "enable" }).ok, false);
  assert.equal(existsSync(file), false);
});

test("services that only go by the name, or only serve Faraday, do not stand in the way", async (t) => {
  const { units, options } = place(t);
  const wants = join(units, "default.target.wants");
  mkdirSync(wants, { recursive: true });
  const add = (name: string, exec: string) => {
    writeFileSync(join(units, name), `[Service]\n${exec}\n`);
    writeFileSync(join(wants, name), `[Service]\n${exec}\n`);
  };
  add("faraday-backup.timer", "");
  add("faraday-backup.service", "ExecStart=/home/a/.local/share/faraday-backup/backup.sh");
  add("model-bridge.service", "ExecStart=/usr/bin/python3 /home/a/bridge/forward.py --for faraday");
  let asked = 0;
  await offerAutostart({ ...options, interactive: true, ask: async () => (asked++, "n"), say: () => {} });
  assert.equal(asked, 1);
  assert.equal(addAutostart(options).ok, true);
});

test("a service that starts Faraday under any name still blocks", (t) => {
  for (const [name, exec] of [["my-helper.service", "ExecStart=/usr/bin/node /opt/f/apps/daemon/src/main.ts"], ["assistant.service", 'ExecStart="/usr/bin/node" "/opt/f/bin/faraday.mjs" app'], ["faraday-app.service", "ExecStart=/home/a/run.sh"]] as const) {
    const { units, options } = place(t);
    const wants = join(units, "default.target.wants");
    mkdirSync(wants, { recursive: true });
    writeFileSync(join(units, name), `[Service]\n${exec}\n`);
    writeFileSync(join(wants, name), "");
    assert.match(addAutostart(options).message, new RegExp(name), name);
  }
});
