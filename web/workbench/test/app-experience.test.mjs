import test from "node:test";
import assert from "node:assert/strict";

import { renderShell } from "../app-shell.js";

test("setup renders the selected owner experience level", () => {
  const html = renderShell({
    setup: {
      experience_level: "developer",
      steps: [],
      needs: [],
    },
  });

  assert.match(html, /How much should Faraday handle\?/);
  assert.match(html, /data-action="set-experience" data-level="never_coded">Never coded/);
  assert.match(html, /data-action="set-experience" data-level="know_a_little">Know a little/);
  assert.match(html, /class="fa-app-experience-choice is-active" role="radio" aria-checked="true" data-action="set-experience" data-level="developer">Developer/);
});

test("setup defaults the owner experience level when the server omits it", () => {
  const html = renderShell({
    setup: {
      steps: [],
      needs: [],
    },
  });

  assert.match(html, /class="fa-app-experience-choice is-active" role="radio" aria-checked="true" data-action="set-experience" data-level="know_a_little">Know a little/);
});
