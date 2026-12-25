// What web_search says when the search site turns it away, and when there is truly nothing to find.
import test, { type TestContext } from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { makeService } from "./helpers.ts";

async function searchAgainst(t: TestContext, provider: "duckduckgo" | "searxng", status: number, body: string) {
  const env = await makeService();
  const server = createFakeServer((_req, res) => {
    res.writeHead(status, { "content-type": provider === "searxng" ? "application/json" : "text/html" });
    res.end(body);
  });
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", () => ready()));
  const address = server.address();
  t.after(async () => {
    env.cleanup();
    await new Promise<void>((done) => server.close(() => done()));
  });
  env.service.config.updateSearch({ provider, endpoint: `http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}/html/` });
  return () => env.service.webSearch("blue widgets");
}

const CHALLENGE = `<html><body><form id="challenge-form" action="//duckduckgo.com/anomaly.js?cc=x"><div class="anomaly-modal__title">Unfortunately, bots use DuckDuckGo too.</div></form></body></html>`;
const NOTHING = `<html><body><div class="results"><div class="result results_links result--no-result"><div class="no-results">No results.</div></div></div></body></html>`;
const FOUND = `<a class="result__a" href="https://example.com/g">Captcha guide</a><a class="result__snippet">How g-recaptcha and a challenge-form work</a>`;

for (const status of [202, 403, 429]) {
  test(`DuckDuckGo answering HTTP ${status} is reported as a block, with what to do`, async (t) => {
    const search = await searchAgainst(t, "duckduckgo", status, CHALLENGE);
    await assert.rejects(search, (error: Error) => {
      assert.match(error.message, new RegExp(`blocked this search \\(HTTP ${status}`));
      assert.match(error.message, /SearXNG/);
      assert.match(error.message, /Connect page, under Web search/);
      assert.match(error.message, /other words will not help/);
      assert.doesNotMatch(error.message, /No results|different query/);
      return true;
    });
  });
}

test("a robot check sent as a normal page is reported as a block too", async (t) => {
  await assert.rejects(await searchAgainst(t, "duckduckgo", 200, CHALLENGE), /blocked this search \(a robot check/);
});

test("a real search with nothing found says there are no results", async (t) => {
  assert.equal(await (await searchAgainst(t, "duckduckgo", 200, NOTHING))(), 'No results for "blue widgets".');
});

test("a page Faraday cannot read is not passed off as no results", async (t) => {
  await assert.rejects(await searchAgainst(t, "duckduckgo", 200, "<html><body>Something new</body></html>"), /could not read the results page/);
});

test("results that talk about robot checks are still results", async (t) => {
  assert.match(await (await searchAgainst(t, "duckduckgo", 200, FOUND))(), /1\. Captcha guide/);
});

test("SearXNG limiting requests is reported as a block", async (t) => {
  await assert.rejects(await searchAgainst(t, "searxng", 429, "Too Many Requests"), /blocked this search \(HTTP 429/);
});

test("SearXNG refusing JSON says which setting to change", async (t) => {
  await assert.rejects(await searchAgainst(t, "searxng", 403, "Forbidden"), /search\.formats/);
});

test("SearXNG with every engine turned away says so instead of no results", async (t) => {
  const body = JSON.stringify({ results: [], unresponsive_engines: [["duckduckgo", "CAPTCHA"], ["google", "Suspended: too many requests"]] });
  await assert.rejects(await searchAgainst(t, "searxng", 200, body), /duckduckgo \(CAPTCHA\), google \(Suspended: too many requests\)/);
});

test("SearXNG with nothing found and nothing wrong says there are no results", async (t) => {
  assert.equal(await (await searchAgainst(t, "searxng", 200, JSON.stringify({ results: [], unresponsive_engines: [] })))(), 'No results for "blue widgets".');
});
