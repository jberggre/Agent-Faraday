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
});

test("a reply can never inject markup, links or attributes", () => {
  const html = renderMarkdown('<img src=x onerror=alert(1)> [click](javascript:alert(1)) ```\n<script>x</script>\n```');
  assert.doesNotMatch(html, /<img|<script|<a /i);
  assert.match(html, /&lt;img/);
  const odd = renderMarkdown('```"><b>\nx\n```');
  assert.doesNotMatch(odd, /<b>/);
});

test("an unclosed fence stays plain text", () => {
  assert.equal(renderMarkdown("```js\nno end"), "```js\nno end");
});
