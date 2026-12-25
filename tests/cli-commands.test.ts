import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { copyFixture, tempDir } from "./helpers.ts";

function cli(args: string[], env: NodeJS.ProcessEnv, timeout = 30_000): { status: number | null; out: string } {
  const result = spawnSync(process.execPath, ["--disable-warning=ExperimentalWarning", "bin/faraday.mjs", ...args], {
    cwd: process.cwd(),
    env,
    encoding: "utf8",
    timeout,
    maxBuffer: 4 * 1024 * 1024,
  });
  return { status: result.status, out: `${result.stdout ?? ""}${result.stderr ?? ""}` };
}

test("CLI commands: settings, skills import/export, mission run, wrapped-app proof and scoreboard", async (t) => {
  const home = tempDir("faraday-cli-home-");
  const fixture = copyFixture();
  const env = {
    ...process.env,
    FARADAY_HOME: join(home.dir, "data"),
    FARADAY_FORCE_DEMO: "1",
    FARADAY_WORK_DIR: join(home.dir, "work"),
  };
  t.after(() => {
    // Commands such as missions start and work run leave a daemon behind; stop it before removing its data.
    cli(["stop"], env);
    home.cleanup();
    fixture.cleanup();
  });

  const set = cli(["settings", "set", "helperConcurrency", "3"], env);
  assert.equal(set.status, 0, set.out);
  assert.match(set.out, /Set helperConcurrency/);
  const show = cli(["settings", "show"], env);
  assert.equal(show.status, 0, show.out);
  assert.match(show.out, /"helperConcurrency": 3/);

  const markdown = join(home.dir, "imported.md");
  writeFileSync(markdown, "---\nname: cli-imported\ndescription: Imported from CLI test\n---\n\n# CLI imported\n\nRun a focused check before you finish.\n", "utf8");
  const imported = cli(["library", "skills", "import", markdown], env);
  assert.equal(imported.status, 0, imported.out);
  const idMatch = /Imported draft skill (\S+) \(cli-imported/.exec(imported.out);
  assert.ok(idMatch, imported.out);
  const exported = cli(["library", "skills", "export", idMatch[1]], env);
  assert.equal(exported.status, 0, exported.out);
  assert.match(exported.out, /name: cli-imported/);
  assert.match(exported.out, /Run a focused check/);

  const created = cli(["missions", "create", "Explain what is in this project.", "--workspace", fixture.dir, "--mode", "ask", "--access", "auto", "--route", "private", "--max-turns", "1"], env);
  assert.equal(created.status, 0, created.out);
  const missionId = /Created mission ([^:\s]+)/.exec(created.out)?.[1];
  assert.ok(missionId, created.out);
  const started = cli(["missions", "start", missionId], env, 40_000);
  assert.equal(started.status, 0, started.out);
  assert.match(started.out, /mission \S+: done/);

  const proof = cli(["apps", "prove", "freebuff"], env);
  assert.equal(proof.status, 0, proof.out);
  assert.match(proof.out, /PROVEN freebuff/);
  assert.match(proof.out, /user handoff only/);

  const scoreboard = cli(["fleet", "scoreboard"], env);
  assert.equal(scoreboard.status, 0, scoreboard.out);
  assert.match(scoreboard.out, /runs|No helper runs/);

  const fullRun = cli(["work", "run", "Explain what is in this project.", "--workspace", fixture.dir, "--mode", "ask", "--access", "full", "--deny"], env);
  assert.equal(fullRun.status, 2, fullRun.out);
  assert.match(fullRun.out, /Full access needs --confirm/);
  const fullMission = cli(["missions", "create", "Explain what is in this project.", "--workspace", fixture.dir, "--access", "full"], env);
  assert.notEqual(fullMission.status, 0, fullMission.out);
  assert.match(fullMission.out, /Type exactly/);
});
