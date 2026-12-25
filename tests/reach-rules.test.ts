// The rules for looking outside a project: what is read, what is hidden in text, and which models may see it.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { PERSONAL_MARK, assertMaySend, hiddenInside, hideSecrets, isLocalModel, readVerdict } from "../packages/kernel/src/reach.ts";

const home = mkdtempSync("/var/tmp/reach-home-");
test.after(() => rmSync(home, { recursive: true, force: true }));
const rules = { home, dataDir: join(home, ".local/share/faraday/v2") };
function put(path: string): string {
  const full = join(home, path);
  mkdirSync(join(full, ".."), { recursive: true });
  writeFileSync(full, "x");
  return full;
}
const verdict = (path: string) => readVerdict(path, rules);

test("documents and project files may be read", () => {
  for (const path of ["Documents/taxes.md", "Desktop/plan.txt", "Desktop/shop/src/tokenizer.py", "Desktop/shop/passwordless-login.md", "Desktop/shop/keyboard.ts"]) assert.equal(verdict(put(path)), "ok", path);
  assert.equal(verdict(join(home, "Documents")), "ok");
  assert.equal(readVerdict("/etc/hostname", rules), "ok");
});

test("secrets may not, whether they are asked about as a file or as a folder", () => {
  const files = [
    ".ssh/id_ed25519", ".ssh/config", ".gnupg/ring", ".aws/credentials", ".kube/config", ".config/gcloud/x.db", ".docker/config.json", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".local/share/keyrings/login.keyring", ".mozilla/firefox/p/logins.json", ".config/google-chrome/Default/Cookies", "snap/firefox/common/x", ".var/app/org.mozilla.firefox/x", ".bash_history",
    ".local/share/faraday/v2/faraday.db", ".electrum/wallets/w", "Documents/vault.kdbx", "Documents/Passwords.txt", "Documents/my recovery codes.pdf", "Documents/seed-phrase.md",
    "Desktop/shop/.env", "Desktop/shop/.env.local", "Desktop/shop/server.key", "Backups/faraday/old.tar.gz",
  ];
  for (const path of files) assert.equal(verdict(put(path)), "secret", path);
  for (const folder of [".ssh", ".config/google-chrome", "snap", ".local/share/keyrings", "Backups"]) assert.equal(verdict(join(home, folder)), "secret", folder);
  assert.equal(readVerdict("/root/x", rules), "secret");
  assert.equal(readVerdict("/etc/shadow", rules), "secret");
});

test("photos are left out until the owner wants help with them", () => {
  const photo = put("Pictures/trip/beach.png");
  assert.equal(verdict(photo), "photo");
  assert.equal(verdict(join(home, "Pictures")), "photo");
  assert.equal(verdict(put("Desktop/IMG_1.HEIC")), "photo");
  assert.equal(readVerdict(photo, { ...rules, photos: true }), "ok");
  mkdirSync(join(home, ".config"), { recursive: true });
  writeFileSync(join(home, ".config/user-dirs.dirs"), 'XDG_PICTURES_DIR="$HOME/Bilder"\n');
  assert.equal(verdict(put("Bilder/a.png")), "photo");
});

test("a link is judged by where it leads, and services and missing files are never read", () => {
  put(".ssh/config");
  symlinkSync(join(home, ".ssh"), join(home, "Documents", "innocent"));
  assert.equal(verdict(join(home, "Documents", "innocent", "config")), "secret");
  symlinkSync(join(home, ".ssh", "not-there"), join(home, "Documents", "dangling"));
  assert.equal(verdict(join(home, "Documents", "dangling")), "secret");
  assert.equal(verdict(join(home, "Documents", "missing.txt")), "outside");
  assert.equal(readVerdict("/proc/self/environ", rules), "outside");
  assert.equal(readVerdict("/run", rules), "outside");
  assert.throws(() => readVerdict("Documents/x", rules), /full path/);
});

test("the list of things to hide in a folder has the secrets and nothing else", () => {
  put("Desktop/shop/src/page.ts");
  put("Desktop/shop/package.json");
  put("Desktop/shop/public/hero.jpg");
  put("Desktop/party.jpg");
  const hide = hiddenInside(join(home, "Desktop"), rules);
  assert.ok(hide.includes(join(home, "Desktop/shop/.env")));
  assert.ok(hide.includes(join(home, "Desktop/shop/server.key")));
  assert.ok(hide.includes(join(home, "Desktop/party.jpg")));
  assert.ok(!hide.some((path) => /page\.ts|tokenizer|taxes|hero/.test(path)));
});

test("passwords and keys inside ordinary text are blanked out, and the rest is kept", () => {
  const text = [
    "Shop notes", "Wifi password: correct horse battery", "the admin password is hunter2 and the door is blue", "API_KEY=abc123def456", '{"client_secret": "zzz-yyy"}',
    "postgres://shop:pa55word@db/x", `token ghp_${"a".repeat(36)}`, "Authorization: Bearer abcdefghijkl", "Order 12 roses for Friday",
  ].join("\n");
  const clean = hideSecrets(text);
  for (const secret of ["horse", "hunter2", "abc123def456", "zzz-yyy", "pa55word", "ghp_", "abcdefghijkl"]) assert.ok(!clean.includes(secret), secret);
  for (const kept of ["Shop notes", "Wifi password", "the door is blue", "Order 12 roses for Friday"]) assert.ok(clean.includes(kept), kept);
});

test("only a model that really runs here counts as local", () => {
  const local = { kind: "local", model: "gemma4:12b", baseUrl: "http://127.0.0.1:11434" };
  assert.equal(isLocalModel(local), true);
  assert.equal(isLocalModel({ ...local, baseUrl: "http://localhost:8080" }), true);
  assert.equal(isLocalModel({ ...local, baseUrl: "http://10.0.2.9:11434" }), false);
  assert.equal(isLocalModel({ ...local, baseUrl: "http://127.0.0.1.example.com" }), false);
  assert.equal(isLocalModel({ ...local, model: "qwen4:480b-cloud" }), false);
  assert.equal(isLocalModel({ ...local, model: "glm:cloud" }), false);
  assert.equal(isLocalModel({ kind: "hosted", model: "x" }), false);
});

test("marked text is refused by an online model and accepted by a local one", () => {
  const messages = [{ content: "hello" }, { content: `${PERSONAL_MARK}\nmy notes` }];
  assert.throws(() => assertMaySend({ kind: "hosted", model: "gpt" }, messages), /runs online/);
  assert.throws(() => assertMaySend({ kind: "local", model: "big:cloud" }, messages), /runs online/);
  assert.doesNotThrow(() => assertMaySend({ kind: "local", model: "gemma4:12b" }, messages));
  assert.doesNotThrow(() => assertMaySend({ kind: "hosted", model: "gpt" }, messages.slice(0, 1)));
});

test("a secret made a moment ago is hidden too", () => {
  const dir = join(home, "Documents", "fresh");
  put("Documents/fresh/shop/page.txt");
  assert.deepEqual(hiddenInside(dir, rules), []);
  assert.deepEqual(hiddenInside(dir, rules), []);
  put("Documents/fresh/shop/.env");
  assert.deepEqual(hiddenInside(dir, rules), [join(dir, "shop", ".env")]);
});

test("sign-in kits and one-time codes are secret, and similar words are not", () => {
  for (const name of ["1Password Emergency Kit A3.pdf", "2fa.txt", "github-otp.txt", "authenticator export.json"]) assert.equal(readVerdict(put(`Documents/${name}`), rules), "secret", name);
  for (const name of ["emergency plan.txt", "hotpot.txt", "first aid kit.txt"]) assert.equal(readVerdict(put(`Documents/${name}`), rules), "ok", name);
});
