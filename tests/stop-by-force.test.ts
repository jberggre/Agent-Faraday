import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { tempDir } from "./helpers.ts";

const launcher = resolve(fileURLToPath(new URL("..", import.meta.url)), "bin/faraday.mjs");

/** A stand-in daemon that does not exit on SIGTERM. `saves` removes control.json first, as a finished close does. */
async function stuck(saves: boolean) {
  const tmp = tempDir();
  const home = join(tmp.dir, "home");
  mkdirSync(join(tmp.dir, "apps/daemon/src"), { recursive: true });
  mkdirSync(home);
  const script = join(tmp.dir, "apps/daemon/src/main.mjs");
  writeFileSync(script, `import { unlinkSync } from "node:fs";
process.on("SIGTERM", () => { ${saves ? `unlinkSync(${JSON.stringify(join(home, "control.json"))});` : ""} });
setInterval(() => {}, 1000);
console.log("ready");`);
  const daemon = spawn(process.execPath, [script], { stdio: ["ignore", "pipe", "ignore"] });
  await new Promise((ready) => daemon.stdout!.once("data", ready));
  writeFileSync(join(home, "control.json"), JSON.stringify({ pid: daemon.pid }));
  const ended = new Promise<string | null>((done) => daemon.once("exit", (_code, signal) => done(signal)));
  const started = Date.now();
  let out = "";
  const stop = spawn(process.execPath, [launcher, "stop"], { env: { ...process.env, FARADAY_HOME: home } });
  stop.stdout.on("data", (chunk) => (out += chunk));
  const code = await new Promise((done) => stop.once("exit", done));
  const signal = await Promise.race([ended, new Promise<string>((done) => setTimeout(() => done("still running"), 2000).unref())]);
  daemon.kill("SIGKILL");
  const left = existsSync(join(home, "control.json"));
  tmp.cleanup();
  return { code, signal, out, left, ms: Date.now() - started };
}

test("stop ends a daemon by force once it has saved but will not exit", { skip: process.platform !== "linux" }, async () => {
  const result = await stuck(true);
  assert.deepEqual([result.code, result.signal, result.left], [0, "SIGKILL", false]);
  assert.match(result.out, /by force/);
  assert.ok(result.ms < 10_000, `${result.ms} ms`);
});

test("stop gives an unsaved daemon longer before it uses force", { skip: process.platform !== "linux" }, async () => {
  const result = await stuck(false);
  assert.deepEqual([result.code, result.signal, result.left], [0, "SIGKILL", false]);
  assert.ok(result.ms > 9_000, `${result.ms} ms`);
});
