import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { tempDir } from "./helpers.ts";

test("the daemon stops while a page holds the live connection open, and the page's token still works after a restart", async () => {
  const tmp = tempDir();
  const dataDir = join(tmp.dir, "data");
  const first = await createFaradayServer({ dataDir, port: 0, host: "127.0.0.1" });
  const live = await fetch(`${first.url}api/events`, { headers: { authorization: `Bearer ${first.token}` } });
  assert.equal(live.status, 200);
  const reader = live.body!.getReader();
  const ended = (async () => {
    try {
      while (!(await reader.read()).done) continue;
    } catch {
      // A cut connection ends it too.
    }
  })();
  let timer: NodeJS.Timeout | undefined;
  const stopped = await Promise.race([first.close().then(() => true), new Promise<boolean>((done) => (timer = setTimeout(() => done(false), 3000)))]);
  clearTimeout(timer);
  if (!stopped) await reader.cancel();
  assert.equal(stopped, true, "close() waited for the open page");
  await ended;
  const second = await createFaradayServer({ dataDir, port: 0, host: "127.0.0.1" });
  assert.equal(second.token, first.token);
  await second.close();
  tmp.cleanup();
});
