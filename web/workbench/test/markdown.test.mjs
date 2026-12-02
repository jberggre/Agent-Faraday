import test from "node:test";
import assert from "node:assert/strict";

import { renderMarkdown } from "../components/markdown.js";

test("fenced code, inline code and bold are rendered and everything else stays text", () => {
  const html = renderMarkdown("Use **this** and `x`.\n```js\nconst a = 1 < 2;\n```\nDone");
  assert.match(html, /<strong>this<\/strong>/);
  assert.match(html, /<code>x<\/code>/);
  assert.match(html, /<pre><code>const a = 1 &lt; 2;<\/code><\/pre>/);
  assert.match(html, /data-language="js"/);
  assert.match(html, /data-action="copy-code"/);
  assert.match(html, /class="fa-app-code-head"/);
});

test("a reply can never inject markup, links or attributes", () => {
  const html = renderMarkdown(
    '<img src=x onerror=alert(1)> [click](javascript:alert(1)) [bad](data:text/html,<script>alert(1)</script>) [vb](vbscript:x) [rel](/local) ```\n<script>x</script>\n```',
  );
  assert.doesNotMatch(html, /<img|<script|<a /i);
  assert.match(html, /&lt;img/);
  assert.match(html, /&lt;script&gt;/);

  const odd = renderMarkdown('```"><b>\nx\n```');
  assert.doesNotMatch(odd, /<b>/);

  const quotedUrl = renderMarkdown('[bad](https://example.com/"onclick="alert(1))');
  assert.doesNotMatch(quotedUrl, /<a /i);
});

test("safe https and http links render with noopener noreferrer", () => {
  const html = renderMarkdown("Read [the docs](https://example.com/docs) and [http](http://example.com/a?x=1&y=2).");
  assert.match(
    html,
    /<a href="https:\/\/example\.com\/docs" target="_blank" rel="noopener noreferrer">the docs<\/a>/,
  );
  assert.match(
    html,
    /<a href="http:\/\/example\.com\/a\?x=1&amp;y=2" target="_blank" rel="noopener noreferrer">http<\/a>/,
  );
});

test("inline formatting protects inline code and handles italic and strikethrough safely", () => {
  const html = renderMarkdown("`**not bold** *not italic*` and *italic* and ~~gone~~ and foo*bar*baz and a * b * c");
  assert.match(html, /<code>\*\*not bold\*\* \*not italic\*<\/code>/);
  assert.match(html, /<em>italic<\/em>/);
  assert.match(html, /<del>gone<\/del>/);
  assert.match(html, /foo\*bar\*baz/);
  assert.match(html, /a \* b \* c/);
});

test("headings, horizontal rules, blockquotes, lists, tables, and paragraphs render cleanly", () => {
  const md = [
    "# Title One",
    "## Title Two",
    "### Title Three",
    "#### Title Four",
    "",
    "> Quoted line",
    "> Second line",
    "",
    "---",
    "",
    "- Bullet one",
    "* Bullet two",
    "",
    "1. Step one",
    "2. Step two",
    "",
    "| Name | Role |",
    "| :--- | ---: |",
    "| Faraday | Agent |",
    "",
    "First para line 1",
    "First para line 2",
  ].join("\n");

  const html = renderMarkdown(md);
  assert.match(html, /<h2 class="fa-md-h1">Title One<\/h2>/);
  assert.match(html, /<h3 class="fa-md-h2">Title Two<\/h3>/);
  assert.match(html, /<h4 class="fa-md-h3">Title Three<\/h4>/);
  assert.match(html, /<h5 class="fa-md-h4">Title Four<\/h5>/);
  assert.match(html, /<blockquote><p>Quoted line<br>Second line<\/p><\/blockquote>/);
  assert.match(html, /<hr>/);
  assert.match(html, /<ul><li>Bullet one<\/li><li>Bullet two<\/li><\/ul>/);
  assert.match(html, /<ol><li>Step one<\/li><li>Step two<\/li><\/ol>/);
  assert.match(
    html,
    /<div class="fa-md-table-wrap"><table><thead><tr><th style="text-align:left">Name<\/th><th style="text-align:right">Role<\/th><\/tr><\/thead><tbody><tr><td style="text-align:left">Faraday<\/td><td style="text-align:right">Agent<\/td><\/tr><\/tbody><\/table><\/div>/,
  );
  assert.match(html, /<p>First para line 1<br>First para line 2<\/p>/);
});

test("an unclosed fence stays plain text", () => {
  const html = renderMarkdown("```js\nno end <script>");
  assert.doesNotMatch(html, /<pre>|<code>|<div class="fa-app-code"|<script>/i);
  assert.match(html, /```js/);
  assert.match(html, /no end &lt;script&gt;/);
});

test("a link shows where it goes, and an address with hidden direction marks is not a link", () => {
  const html = renderMarkdown("[your invoice](https://evil.example/pay)");
  assert.match(html, /<a href="https:\/\/evil\.example\/pay"[^>]*>your invoice<\/a> <span class="fa-md-link-host">\(evil\.example\)<\/span>/);
  for (const mark of ["‮", "⁦", "‏", "؜"]) {
    assert.doesNotMatch(renderMarkdown(`[x](https://evil.example/${mark}gnp.exe)`), /<a /);
  }
});
