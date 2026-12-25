import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { addMenuEntry, offerMenuEntry, removeMenuEntry } from "../scripts/menu-entry.mjs";

function place() {
  const base = mkdtempSync(join(tmpdir(), "menu-"));
  const env = { HOME: base };
  const file = join(base, ".local/share/applications/faraday-open.desktop");
  const options = { env, platform: "linux", root: "/opt/my faraday", node: "/usr/bin/node", dataDir: join(base, "data") };
  return { base, env, file, options };
}

test("the entry starts Faraday and opens the browser, and can be taken away again", () => {
  const { file, options } = place();
  assert.equal(addMenuEntry(options).ok, true);
  const text = readFileSync(file, "utf8");
  assert.match(text, /^Name=Open Faraday$/m);
  assert.match(text, /^Exec="\/usr\/bin\/node" "\/opt\/my faraday\/bin\/faraday\.mjs" app$/m);
  assert.equal(removeMenuEntry(options).ok, true);
  assert.equal(existsSync(file), false);
});

test("an entry Faraday did not write here is neither replaced nor removed", () => {
  const { base, file, options } = place();
  mkdirSync(join(base, ".local/share/applications"), { recursive: true });
  writeFileSync(file, "[Desktop Entry]\nName=Mine\n");
  assert.equal(addMenuEntry(options).ok, false);
  assert.equal(removeMenuEntry(options).ok, false);
  assert.match(readFileSync(file, "utf8"), /Name=Mine/);
});

test("it is offered once, and added only after a yes", async () => {
  for (const [answer, added] of [["", false], ["n", false], ["y", true], ["Yes", true]] as const) {
    const { file, options } = place();
    let asked = 0;
    const ask = async () => (asked++, answer);
    await offerMenuEntry({ ...options, interactive: true, ask, say: () => {} });
    await offerMenuEntry({ ...options, interactive: true, ask, say: () => {} });
    assert.equal(existsSync(file), added, answer);
    assert.equal(asked, 1);
  }
});

test("nothing is asked without a terminal or away from Linux", async () => {
  const { file, options } = place();
  const ask = async () => assert.fail("asked");
  await offerMenuEntry({ ...options, interactive: false, ask, say: () => {} });
  await offerMenuEntry({ ...options, platform: "darwin", interactive: true, ask, say: () => {} });
  assert.equal(existsSync(file), false);
});

test("a folder name a menu entry cannot hold is refused", () => {
  const { options } = place();
  assert.equal(addMenuEntry({ ...options, root: '/opt/a"b' }).ok, false);
});

test("faraday menu add and remove work from the command line", { skip: process.platform !== "linux" }, () => {
  const { env, file } = place();
  const call = (word: string) => spawnSync(process.execPath, ["bin/faraday.mjs", "menu", word], { env: { ...process.env, ...env, XDG_DATA_HOME: "" }, encoding: "utf8" });
  assert.equal(call("add").status, 0);
  assert.equal(existsSync(file), true);
  assert.equal(call("remove").status, 0);
  assert.equal(existsSync(file), false);
  assert.equal(call("nonsense").status, 1);
});
