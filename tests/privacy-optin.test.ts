import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { ConfigStore, defaultConfig } from "../packages/kernel/src/config.ts";
import { checkOutbound, fenceCanaryResults, isFloorSecretName, redactSecretValues } from "../packages/kernel/src/fenceFloor.ts";
import { copyWorkspaceFiltered } from "../packages/kernel/src/helperCopy.ts";
import type { FencePolicy } from "../packages/kernel/src/fenceFloor.ts";
import { makeService, standInClaude, tempDir } from "./helpers.ts";

// Every secret in this file is built at runtime from obvious filler. None is a real key.
const FAKE_OPENAI = "sk-" + "a".repeat(40);
const FAKE_GITHUB = "ghp_" + "b".repeat(36);
const FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP";
const FAKE_PEM = ["-----BEGIN " + "RSA PRIVATE KEY-----", "MIIBFAKEFAKEFAKE", "-----END " + "RSA PRIVATE KEY-----"].join("\n");

const OFF: FencePolicy = { checks: false, keywords: ["confidential"] };
const ON: FencePolicy = { checks: true, keywords: ["confidential"] };

function makeSource(files: Record<string, string | Buffer>): { dir: string; cleanup: () => void } {
  const t = tempDir("faraday-privacy-src-");
  for (const [name, body] of Object.entries(files)) {
    const full = join(t.dir, name);
    mkdirSync(dirname(full), { recursive: true });
    writeFileSync(full, body);
  }
  return t;
}

// Copies a source folder with the helper filter and hands back the copy plus a cleanup.
function copyOf(source: string, policy: FencePolicy, fenceContent = true): { copy: { dest: string; redacted: string[] }; cleanup: () => void } {
  const copy = copyWorkspaceFiltered(source, policy, { fenceContent });
  return { copy, cleanup: () => rmSync(copy.dest, { recursive: true, force: true }) };
}

test("secret-named files are never copied, whatever the privacy checks say", () => {
  const src = makeSource({
    ".env": "ORIGINAL=1\n",
    "secrets.env": "TOKEN=abc\n",
    "id_rsa": "not a real key\n",
    "id_custom.pub": "ssh-ed25519 AAAA\n",
    "deploy/credentials": "user=me\n",
    "notes.txt": "plain notes\n",
  });
  try {
    for (const policy of [OFF, ON]) {
      const { copy, cleanup } = copyOf(src.dir, policy);
      try {
        assert.equal(existsSync(join(copy.dest, ".env")), false, "checks " + policy.checks + ": .env copied");
        assert.equal(existsSync(join(copy.dest, "secrets.env")), false, "checks " + policy.checks + ": secrets.env copied");
        assert.equal(existsSync(join(copy.dest, "id_rsa")), false, "checks " + policy.checks + ": id_rsa copied");
        assert.equal(existsSync(join(copy.dest, "deploy", "credentials")), false, "checks " + policy.checks + ": credentials copied");
        assert.equal(existsSync(join(copy.dest, "id_custom.pub")), true, "public keys outside the protected list are still copied");
        assert.equal(existsSync(join(copy.dest, "notes.txt")), true);
      } finally {
        cleanup();
      }
    }
  } finally {
    src.cleanup();
  }
});

test("secret name matching follows the floor list", () => {
  for (const name of [".env", ".env.local", "config/.env.production", "secrets.env", "server.pem", "tls.key", "id_ed25519", "credentials.json", "app-token.json", ".netrc", ".npmrc", ".pypirc"]) {
    assert.equal(isFloorSecretName(name), true, name);
  }
  for (const name of ["id_rsa.pub", "src/secretScrub.ts", "lib/tokens.ts", "docs/readme.md", "environment.ts"]) {
    assert.equal(isFloorSecretName(name), false, name);
  }
});

test("a file holding a high-confidence key has the key replaced in the copy when checks are off", () => {
  const src = makeSource({
    "config.txt": `const key = "${FAKE_OPENAI}";\nconst gh = "${FAKE_GITHUB}";\nconst aws = "${FAKE_AWS}";\nkeep this line\n`,
    "cert.txt": `${FAKE_PEM}\nafter the block\n`,
  });
  try {
    const { copy, cleanup } = copyOf(src.dir, OFF);
    try {
      const config = readFileSync(join(copy.dest, "config.txt"), "utf8");
      assert.match(config, /\[REDACTED\]/);
      assert.equal(config.includes("a".repeat(40)), false);
      assert.equal(config.includes("b".repeat(36)), false);
      assert.equal(config.includes("ABCDEFGHIJKLMNOP"), false);
      assert.ok(config.includes("keep this line"));
      const cert = readFileSync(join(copy.dest, "cert.txt"), "utf8");
      assert.equal(cert.includes("MIIBFAKE"), false);
      assert.ok(cert.includes("after the block"));
      assert.ok(copy.redacted.includes("config.txt"));
      assert.ok(copy.redacted.includes("cert.txt"));
    } finally {
      cleanup();
    }
  } finally {
    src.cleanup();
  }
});

test("pattern-only source files are copied byte for byte when checks are off", () => {
  const names = [
    "packages/kernel/src/secretScrub.ts",
    "packages/kernel/src/pacing.ts",
    "packages/kernel/src/mcpManager.ts",
    "packages/kernel/src/fence.ts",
    "packages/kernel/src/fenceFloor.ts",
  ];
  const files: Record<string, Buffer> = {};
  for (const name of names) files[name.split("/").pop() as string] = readFileSync(join(process.cwd(), name));
  const src = makeSource(files);
  try {
    const { copy, cleanup } = copyOf(src.dir, OFF);
    try {
      assert.deepEqual(copy.redacted, [], "no pattern-only file may be redacted");
      for (const [name, bytes] of Object.entries(files)) {
        assert.ok(readFileSync(join(copy.dest, name)).equals(bytes), name + " changed in the copy");
      }
    } finally {
      cleanup();
    }
  } finally {
    src.cleanup();
  }
});

test("privacy checks on still drop files that match a private keyword", () => {
  const src = makeSource({ "memo.txt": "This is a confidential client note.\n", "plain.txt": "hello\n" });
  try {
    const on = copyOf(src.dir, ON);
    try {
      assert.equal(existsSync(join(on.copy.dest, "memo.txt")), false);
      assert.equal(existsSync(join(on.copy.dest, "plain.txt")), true);
    } finally {
      on.cleanup();
    }
    const off = copyOf(src.dir, OFF);
    try {
      assert.equal(readFileSync(join(off.copy.dest, "memo.txt"), "utf8"), "This is a confidential client note.\n");
    } finally {
      off.cleanup();
    }
  } finally {
    src.cleanup();
  }
});

test("outbound text is redacted and never blocked when checks are off, and blocked when they are on", () => {
  const off = checkOutbound(OFF, { text: `use ${FAKE_OPENAI} and ${FAKE_PEM}`, privateProject: true });
  assert.equal(off.blocked, false);
  assert.equal(off.text, `use [REDACTED] and [REDACTED]`);
  const keyword = checkOutbound(OFF, { text: "a confidential note" });
  assert.equal(keyword.blocked, false);
  assert.equal(keyword.text, "a confidential note");
  const on = checkOutbound(ON, { text: `use ${FAKE_OPENAI}` });
  assert.equal(on.blocked, true);
  assert.equal(on.text, `use ${FAKE_OPENAI}`);
  assert.equal(redactSecretValues("-----BEGIN RSA PRIVATE KEY-----\nno end line").count, 0);
});

test("a delegate prompt with a fake key is redacted, not blocked, when checks are off", async (t) => {
  const env = await makeService();
  const tmp = tempDir("faraday-privacy-helper-");
  const binDir = join(tmp.dir, "bin");
  mkdirSync(binDir, { recursive: true });
  const script = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
printf 'Review report: no defects found.\nPrompt seen: %s\n' "$prompt"
exit 0
`;
  writeFileSync(join(binDir, "claude"), script, "utf8");
  chmodSync(join(binDir, "claude"), 0o755);
  const previousPath = process.env.PATH ?? "";
  process.env.PATH = `${binDir}:/usr/bin:/bin`;
  t.after(() => {
    process.env.PATH = previousPath;
    env.cleanup();
    tmp.cleanup();
  });
  const fixture = tempDir("faraday-privacy-fixture-");
  t.after(() => fixture.cleanup());
  writeFileSync(join(fixture.dir, "calc.txt"), "1 + 1\n");
  env.service.updatePrivacy({ checks: false });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const proof = await env.service.connections.proveHelperReview("claude");
  assert.equal(proof.ok, true, proof.message);
  const result = await env.service.subagents.delegateDirect({
    workspaceId: workspace.id,
    helperId: "claude",
    prompt: `Review this key ${FAKE_OPENAI} and summarize.`,
    mode: "review",
  });
  assert.equal(result.result.includes("no defects"), true);
  assert.match(result.result, /\[REDACTED\]/);
  assert.equal(result.result.includes("a".repeat(40)), false);
  assert.equal(env.service.store.listAudit(80).some((entry) => entry.kind === "helper.blocked"), false);
});

test("a private workspace cannot delegate to a helper, with checks on or off", async (t) => {
  t.after(standInClaude());
  const env = await makeService();
  const fixture = tempDir("faraday-privacy-private-");
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
  });
  writeFileSync(join(fixture.dir, "calc.txt"), "1 + 1\n");
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir, private: true });
  for (const checks of [false, true]) {
    env.service.updatePrivacy({ checks });
    await assert.rejects(
      () => env.service.subagents.delegateDirect({ workspaceId: workspace.id, helperId: "claude", prompt: "Review calc.txt.", mode: "review" }),
      /private/i,
    );
  }
});

test("with checks on, a keyword prompt is blocked; with checks off it is sent", async (t) => {
  t.after(standInClaude());
  const env = await makeService();
  const fixture = tempDir("faraday-privacy-keyword-");
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
  });
  writeFileSync(join(fixture.dir, "calc.txt"), "1 + 1\n");
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  env.service.updatePrivacy({ checks: true, keywords: ["confidential"] });
  await assert.rejects(
    () => env.service.subagents.delegateDirect({ workspaceId: workspace.id, helperId: "claude", prompt: "Review this confidential note.", mode: "review" }),
    /Privacy checks blocked/,
  );
  env.service.updatePrivacy({ checks: false });
  const checked = checkOutbound(OFF, { text: "Review this confidential note." });
  assert.equal(checked.blocked, false);
});

const configFile = (dir: string): string => join(dir, "config", "faraday.json");
const privacyOn = (dir: string) => (JSON.parse(readFileSync(configFile(dir), "utf8")) as { privacy: { checks?: boolean } }).privacy.checks;

/** A data folder as an earlier build left it. `marker` is what the Dec 20 update wrote about itself. */
function oldFolder(privacy: Record<string, unknown>, marker: Record<string, unknown> | null) {
  const t = tempDir("faraday-privacy-migration-");
  mkdirSync(join(t.dir, "config"), { recursive: true });
  writeFileSync(configFile(t.dir), JSON.stringify({ ...defaultConfig(), privacy }));
  if (marker) writeFileSync(join(t.dir, "config", "privacy-migration.json"), JSON.stringify(marker));
  return t;
}
const SWITCHED_OFF = { version: 1, undone: false, acknowledged: true, backupPath: "faraday.json.bak-before-privacy-optin-x" };

test("an owner whose checks an update switched off gets them back once, with a note", () => {
  const t = oldFolder({ checks: false, privateProjects: [], keywords: ["client-x"] }, SWITCHED_OFF);
  try {
    const first = new ConfigStore(t.dir);
    assert.equal(first.config.privacy.checks, true);
    assert.equal(privacyOn(t.dir), true);
    assert.deepEqual(first.config.privacy.keywords, ["client-x"]);
    assert.match(first.config.privacy.notice ?? "", /on again/);
    assert.match(new ConfigStore(t.dir).config.privacy.notice ?? "", /on again/, "the note stays until it is answered");

    // Switching them off afterwards is the owner's choice, and it stays.
    const second = new ConfigStore(t.dir);
    second.updatePrivacy({ checks: false });
    assert.equal(second.config.privacy.notice, undefined);
    assert.equal(new ConfigStore(t.dir).config.privacy.checks, false);
  } finally {
    t.cleanup();
  }
});

test("checks an owner switched off themselves stay off", () => {
  for (const marker of [null, { version: 1, undone: false, acknowledged: true }]) {
    const t = oldFolder({ checks: false, privateProjects: [], keywords: [] }, marker);
    try {
      const store = new ConfigStore(t.dir);
      assert.equal(store.config.privacy.checks, false);
      assert.equal(store.config.privacy.notice, undefined);
    } finally {
      t.cleanup();
    }
  }
});

test("an update never switches checks off: a file without the setting means on", () => {
  const t = oldFolder({ privateProjects: [], keywords: [] }, null);
  try {
    const before = readFileSync(configFile(t.dir), "utf8");
    assert.equal(new ConfigStore(t.dir).config.privacy.checks, true);
    assert.equal(readFileSync(configFile(t.dir), "utf8"), before);
  } finally {
    t.cleanup();
  }
});

test("a fresh install starts with privacy checks on and has nothing to say", () => {
  const t = tempDir("faraday-privacy-fresh-");
  try {
    const store = new ConfigStore(t.dir);
    assert.equal(store.config.privacy.checks, true);
    assert.equal(store.config.privacy.notice, undefined);
    assert.equal(new ConfigStore(t.dir).config.privacy.checks, true);
  } finally {
    t.cleanup();
  }
});

test("the safety test passes with checks off by proving redaction, and with checks on by blocking", () => {
  const off = fenceCanaryResults(OFF);
  assert.equal(off.every((canary) => canary.ok), true);
  assert.equal(off.some((canary) => canary.name === "Private keyword"), false);
  const on = fenceCanaryResults(ON);
  assert.equal(on.every((canary) => canary.blocked && canary.ok), true);
  assert.ok(on.some((canary) => canary.name === "Private keyword"));
});
