// web_fetch reads public pages: redirects are followed and every hop is checked, HTML becomes clean text,
// PDFs are read through pdftotext, and blocked, signed-in and oversized pages say why. Nothing here touches the
// network: the fetch and the name lookup are fakes.
import test from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { createServer, type RequestListener } from "node:http";
import { networkInterfaces } from "node:os";
import { gzipSync } from "node:zlib";
import { FetchError, fetchReadable, htmlToReadableText, isPrivateAddress, readPdfText, checkFetchTarget } from "../packages/kernel/src/webFetch.ts";
import { parseFetchUrl } from "../packages/kernel/src/tools.ts";
import { probeSandbox } from "@faraday/sys";

// The real PDF test runs only where the sandbox has been proven to work (this cloud container has not).
const sandboxProven = (await probeSandbox()).proven;

const PUBLIC = { "example.com": ["93.184.216.34"], "docs.example.org": ["203.0.113.7"] } as Record<string, string[]>;
const resolveHost = async (host: string) => PUBLIC[host] ?? [];

function fakeFetch(routes: Record<string, () => Response>, seen: string[] = []): typeof fetch {
  return (async (input: string | URL | Request) => {
    const url = String(input);
    seen.push(url);
    const route = routes[url];
    if (!route) return new Response("not found", { status: 404, headers: { "content-type": "text/plain" } });
    return route();
  }) as typeof fetch;
}

const html = (body: string, headers: Record<string, string> = {}) =>
  new Response(body, { status: 200, headers: { "content-type": "text/html; charset=utf-8", ...headers } });
const redirect = (location: string, status = 301) => new Response("", { status, headers: { location } });

const env = { ...process.env, FARADAY_ALLOW_LOCAL_FETCH: "" } as NodeJS.ProcessEnv;
const base = { resolveHost, env };

test("readable text keeps the article and drops menus, scripts and styles", () => {
  const page = `<!doctype html><html><head><title>Roads &amp; Rail</title><style>p{color:red}</style></head>
  <body><nav><a href="/">Home</a> <a href="/menu">Menu</a></nav>
  <script>alert("x")</script>
  <main><h1>Trains</h1><p>Trains run&nbsp;on &ldquo;tracks&rdquo; &mdash; fast.</p><ul><li>One</li><li>Two</li></ul></main>
  <footer>Copyright 2026</footer></body></html>`;
  const { title, text } = htmlToReadableText(page);
  assert.equal(title, "Roads & Rail");
  assert.equal(text, "Trains\nTrains run on “tracks” — fast.\nOne\nTwo");
});

test("isPrivateAddress covers loopback, private, link-local, carrier NAT and mapped forms", () => {
  for (const ip of ["127.0.0.1", "10.1.2.3", "172.20.0.1", [192, 168, 1, 9].join("."), "169.254.1.1", "100.64.0.1", "0.0.0.0", "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1"]) {
    assert.equal(isPrivateAddress(ip), true, ip);
  }
  for (const ip of ["93.184.216.34", "8.8.8.8", "2606:4700::1111"]) assert.equal(isPrivateAddress(ip), false, ip);
});

test("a redirect to a public page is followed and each hop is reported", async () => {
  const seen: string[] = [];
  const fetchImpl = fakeFetch({
    "https://example.com/old": () => redirect("https://docs.example.org/new"),
    "https://docs.example.org/new": () => html("<main><p>Final text</p></main>"),
  }, seen);
  const result = await fetchReadable("https://example.com/old", { ...base, fetchImpl });
  assert.equal(result.ok, true);
  assert.equal(result.finalUrl, "https://docs.example.org/new");
  assert.equal(result.text, "Final text");
  assert.deepEqual(seen, ["https://example.com/old", "https://docs.example.org/new"]);
  assert.ok(result.notes.some((note) => note.startsWith("followed redirect 1")));
});

test("a redirect to a local address is refused, even from a public page", async () => {
  const fetchImpl = fakeFetch({ "https://example.com/a": () => redirect("http://127.0.0.1:8080/secret") });
  await assert.rejects(fetchReadable("https://example.com/a", { ...base, fetchImpl }), (error: unknown) => error instanceof FetchError && error.failure === "redirect-blocked");
});

test("a redirect to a public-looking name that resolves to a private address is refused", async () => {
  const fetchImpl = fakeFetch({ "https://example.com/a": () => redirect("https://internal.example.com/x") });
  const resolve = async (host: string) => (host === "internal.example.com" ? ["10.0.0.5"] : resolveHost(host));
  await assert.rejects(fetchReadable("https://example.com/a", { ...base, fetchImpl, resolveHost: resolve }), (error: unknown) => error instanceof FetchError && error.failure === "redirect-blocked");
});

test("the first address is checked the same way as a redirect target", async () => {
  await assert.rejects(checkFetchTarget(new URL("https://intranet.example.com/"), { ...base, resolveHost: async () => ["10.0.1.10"] }), (error: unknown) => error instanceof FetchError && error.failure === "blocked");
  assert.throws(() => parseFetchUrl("http://localhost:3000/"), /blocks local and private/);
});

test("too many redirects stops the read", async () => {
  const fetchImpl = fakeFetch({ "https://example.com/loop": () => redirect("https://example.com/loop") });
  await assert.rejects(fetchReadable("https://example.com/loop", { ...base, fetchImpl }), (error: unknown) => error instanceof FetchError && error.failure === "too-many-redirects");
});

test("sign-in, rate limits and password pages are reported, not read", async () => {
  const signedOut = fakeFetch({ "https://example.com/a": () => new Response("no", { status: 403, headers: { "content-type": "text/html" } }) });
  const limited = fakeFetch({ "https://example.com/a": () => new Response("slow", { status: 429, headers: { "content-type": "text/html" } }) });
  const login = fakeFetch({ "https://example.com/a": () => html('<html><body><form><input type="password" name="p"></form>Log in</body></html>') });
  assert.equal((await fetchReadable("https://example.com/a", { ...base, fetchImpl: signedOut })).failure, "needs-sign-in");
  assert.equal((await fetchReadable("https://example.com/a", { ...base, fetchImpl: limited })).failure, "rate-limited");
  assert.equal((await fetchReadable("https://example.com/a", { ...base, fetchImpl: login })).failure, "needs-sign-in");
});

test("a long page is cut and the cut is said", async () => {
  const body = `<main>${"<p>word word word word</p>".repeat(2000)}</main>`;
  const result = await fetchReadable("https://example.com/long", { ...base, fetchImpl: fakeFetch({ "https://example.com/long": () => html(body) }) });
  assert.equal(result.text.length, 20_000);
  assert.ok(result.notes.some((note) => /Part 1 of 2: characters 1 to 20,000 of \d/.test(note) && /"part": 2/.test(note)));
});

test("images and other non-text types are refused", async () => {
  const fetchImpl = fakeFetch({ "https://example.com/p.png": () => new Response("\x89PNG", { status: 200, headers: { "content-type": "image/png" } }) });
  await assert.rejects(fetchReadable("https://example.com/p.png", { ...base, fetchImpl }), (error: unknown) => error instanceof FetchError && error.failure === "unsupported");
});

test("a PDF is read through the text reader and the page count is said", async () => {
  const pdf = new Uint8Array(Buffer.from("%PDF-1.4\n%fake\n"));
  const fetchImpl = fakeFetch({ "https://example.com/doc.pdf": () => new Response(pdf, { status: 200, headers: { "content-type": "application/pdf" } }) });
  const result = await fetchReadable("https://example.com/doc.pdf", { ...base, fetchImpl, readPdf: async () => "Page  one\n\n\n\nPage two" });
  assert.equal(result.kind, "pdf");
  assert.equal(result.text, "Page one\n\nPage two");
  assert.ok(result.notes.some((note) => note === "PDF: all 1 page read."));
});

test("pdftotext reads a real PDF file in the sandbox", { skip: !existsSync("/usr/bin/pdftotext") || !sandboxProven ? "no proven sandbox here" : false }, async () => {
  const stream = "BT /F1 24 Tf 72 720 Td (Hello from a test PDF) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let out = "%PDF-1.4\n";
  const offsets: number[] = [];
  objects.forEach((body, i) => {
    offsets.push(out.length);
    out += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = out.length;
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.map((o) => `${String(o).padStart(10, "0")} 00000 n `).join("\n")}\n`;
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  const text = await readPdfText(new Uint8Array(Buffer.from(out, "latin1")));
  assert.match(text, /Hello from a test PDF/);
});

async function localServer(t: { after(fn: () => unknown): void }, handler: RequestListener) {
  let hits = 0;
  const server = createServer((req, res) => {
    hits += 1;
    handler(req, res);
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => void server.close());
  return { port: (server.address() as { port: number }).port, hits: () => hits };
}

test("a name that answers differently the second time cannot reach this computer", async (t) => {
  const server = await localServer(t, (_req, res) => void res.end("secret"));
  let lookups = 0;
  // Public when it is checked, loopback when the connection looks it up again.
  const rebinding = async () => (++lookups === 1 ? ["93.184.216.34"] : ["127.0.0.1"]);
  await assert.rejects(fetchReadable(`http://rebind.example.com:${server.port}/`, { env, resolveHost: rebinding }), (error: unknown) => error instanceof FetchError && error.failure === "blocked");
  assert.equal(lookups, 2);
  assert.equal(server.hits(), 0);
});

test("the real connection reads a compressed page", async (t) => {
  const server = await localServer(t, (_req, res) => {
    res.writeHead(200, { "content-type": "text/plain", "content-encoding": "gzip" });
    res.end(gzipSync("Squeezed text."));
  });
  const result = await fetchReadable(`http://pages.example.com:${server.port}/`, { env: { ...env, FARADAY_ALLOW_LOCAL_FETCH: "1" }, resolveHost: async () => ["127.0.0.1"] });
  assert.equal(result.text, "Squeezed text.");
});

test("tunnel, reserved and own-network addresses are not public", () => {
  for (const ip of ["::7f00:1", "64:ff9b::a00:1", "2002:7f00:1::1", "2001:0:1::1", "fec0::1", "ff02::1", "::ffff:7f00:1", "198.18.0.1", "192.0.0.8"]) {
    assert.equal(isPrivateAddress(ip), true, ip);
  }
  for (const entry of Object.values(networkInterfaces()).flat()) {
    if (entry) assert.equal(isPrivateAddress(entry.address.split("%")[0]), true, entry.address);
  }
});

test("a large page of broken markup is read quickly", () => {
  const started = Date.now();
  for (const piece of ["<", "<nav ", "<script", "<!--", "<main", "<title"]) htmlToReadableText(piece.repeat(Math.ceil(2_000_000 / piece.length)));
  assert.ok(Date.now() - started < 5_000, `${Date.now() - started} ms`);
});

const LONG_BODY = `<main>${Array.from({ length: 2000 }, (_, i) => `<p>Sentence number ${i + 1} is here.</p>`).join("")}</main>`;
const longPage = () => fakeFetch({ "https://example.com/long": () => html(LONG_BODY) });

test("part 2 of a long page returns the next characters and names the next call", async () => {
  const whole = await fetchReadable("https://example.com/long", { ...base, fetchImpl: longPage() });
  const second = await fetchReadable("https://example.com/long", { ...base, fetchImpl: longPage(), part: 2 });
  assert.equal(second.ok, true);
  assert.equal(second.text.length, 20_000);
  assert.ok(whole.text.startsWith(whole.text.slice(0, 20)));
  assert.ok(second.notes.some((note) => /Part 2 of \d+/.test(note) && /"part": 3/.test(note)));
  const total = Number((whole.notes[0].match(/ of ([\d,]+)\./) ?? [])[1]?.replace(/,/g, "") ?? 0);
  const last = Math.ceil(total / 20_000);
  assert.ok(last > 2, "the test page has more than two parts");
  const lastRead = await fetchReadable("https://example.com/long", { ...base, fetchImpl: longPage(), part: last });
  assert.ok(lastRead.notes.some((note) => note.includes("This is the last part.")));
});

test("a part number out of range says what to use instead", async () => {
  const result = await fetchReadable("https://example.com/long", { ...base, fetchImpl: longPage(), part: 99 });
  assert.equal(result.text, "");
  assert.ok(result.notes.some((note) => /has \d+ parts\. Call web_fetch with "part" set to a whole number from 1 to \d+/.test(note)));
  const zero = await fetchReadable("https://example.com/long", { ...base, fetchImpl: longPage(), part: 0 });
  assert.equal(zero.text, "");
});

test("find returns the text around matches with their part numbers", async () => {
  const body = `<main><p>${"filler ".repeat(3000)}</p><p>The reactor coolant limit is 42 bar.</p><p>${"filler ".repeat(100)}</p></main>`;
  const page = () => fakeFetch({ "https://example.com/f": () => html(body) });
  const result = await fetchReadable("https://example.com/f", { ...base, fetchImpl: page(), find: "Coolant Limit" });
  assert.match(result.text, /\[match at character [\d,]+, part 2\]/);
  assert.match(result.text, /coolant limit is 42 bar/);
  assert.ok(result.notes.some((note) => /Found 1 match for "Coolant Limit"/.test(note) && /"part" set to that number/.test(note)));
  const missing = await fetchReadable("https://example.com/f", { ...base, fetchImpl: page(), find: "zebra" });
  assert.equal(missing.text, "");
  assert.ok(missing.notes.some((note) => /No match for "zebra" on this page \(searched all [\d,]+ characters\)/.test(note)));
});

test("find shows at most five matches and says there are more; find wins over part", async () => {
  const body = `<main>${"ping pong ".repeat(50)}</main>`;
  const page = () => fakeFetch({ "https://example.com/p": () => html(body) });
  const result = await fetchReadable("https://example.com/p", { ...base, fetchImpl: page(), find: "ping", part: 2 });
  assert.equal((result.text.match(/\[match at character/g) ?? []).length, 5);
  assert.ok(result.notes.some((note) => /Found 5 or more matches for "ping"/.test(note)));
});

test("a PDF note says how many pages were really read", async () => {
  const pdf = () => new Response(new Uint8Array(Buffer.from("%PDF-1.4\n")), { status: 200, headers: { "content-type": "application/pdf" } });
  const fetchFor = () => fakeFetch({ "https://example.com/form.pdf": pdf });
  const three = await fetchReadable("https://example.com/form.pdf", { ...base, fetchImpl: fetchFor(), readPdf: async () => "Form A\fPage two\fPage three\f" });
  assert.ok(three.notes.includes("PDF: all 3 pages read."));
  const forty = await fetchReadable("https://example.com/form.pdf", { ...base, fetchImpl: fetchFor(), readPdf: async () => "x\f".repeat(40) });
  assert.ok(forty.notes.some((note) => note === "PDF: the first 40 pages were read. The file may have more pages, which are not read."));
  assert.ok(!three.text.includes("\f"));
});
