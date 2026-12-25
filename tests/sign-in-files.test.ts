// A command that names sign-in or key files is refused without asking, and a chat that cannot use a helper says so.

import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { namedSecret } from "../packages/kernel/src/reach.ts";
import { helperUnavailableNote, NO_OTHER_WAY } from "../packages/kernel/src/helperAsk.ts";
import { command, scriptedRun } from "./helpers/scriptedRun.ts";

test("names of sign-in and key files are found, and ordinary commands are left alone", (t) => {
  const home = "/home/owner"; // not there: names are enough
  const root = join(home, "proj");
  const named = (text: string) => namedSecret(root, text, { home });
  for (const text of ["ls -la ~/.claude", "cat ~/.claude/.credentials.json", "cat $HOME/.ssh/id_ed25519", `head ${home}/.config/gh/hosts.yml`, "cd ~ && cat .claude.json", "find / -name .credentials.json", "cat ~/.mozilla/firefox/x/key4.db", "cp ~/Documents/passwords.txt ."]) assert.ok(named(text), text);
  for (const text of ["npm test", "cat .env.example", "ls .claude", "grep -rn password src", "curl https://example.com/api/secrets", "echo hi > hello.txt", "ls ~/.local/bin", "cat /etc/hostname", `cat ${root}/.env`, "ls ~", "which claude"]) assert.equal(named(text), null, text);
});

test("a named sign-in file is refused with no approval card, also with full access", async (t) => {
  const env = await scriptedRun(t);
  for (const access of ["auto", "full"] as const) {
    const { answers, asked } = await env.run([{ calls: [command("cat ~/.claude/.credentials.json")] }, { text: "Done." }], { access, decide: "once" });
    assert.match(answers.join("\n"), /never reads those/);
    assert.equal(asked.length, 0);
  }
});

test("asking for a helper in a private chat tells the model at once", async (t) => {
  assert.ok(helperUnavailableNote("Use Claude Code to write hello.txt"));
  assert.ok(helperUnavailableNote("ask antigravity to check it"));
  assert.equal(helperUnavailableNote("What is Claude Code?"), null);
  assert.equal(helperUnavailableNote("Write hello.txt"), null);
  const env = await scriptedRun(t);
  const { requests } = await env.run([{ calls: [{ name: "delegate", arguments: { helperId: "claude", prompt: "x" } }] }, { text: "Done." }], { text: "Use Claude Code to write hello.txt" });
  assert.match(requests[0].messages.at(-1)!.content!, /not available in this chat/);
  assert.ok(!requests[0].messages[0].content!.includes("Use delegate to"));
  assert.ok(requests[1].messages.at(-1)!.content!.includes(NO_OTHER_WAY));
});
