# Faraday Handoff: What Was Done, What Is Left

Repo: `/home/james/Desktop/faraday/faraday-public` (branch `main`).
Run everything from this folder with `.venv/bin/python`.

## Rules (always)
- No AI attribution in commits, code or docs. Commit with `--author "James Berggren <73611253+jberggre@users.noreply.github.com>"`.
- Never edit `faraday_ops/rails.py` or the `--fw-*` tokens in `web/workbench/workbench.css`.
- Keep every Python file under 2,000 lines.
- Use only `--fa-*` tokens in `web/workbench/styles/*.css`.
- Never print or log secrets, cookies or tokens. Never bypass a login or CAPTCHA.
- Before any push: `node --test web/workbench/test/*.test.mjs`, `pytest` on touched suites (run twice), `.venv/bin/ruff check faraday_ops tests`, and `.venv/bin/python scripts/public_scan.py --summary` (must report `hits: 0`).

## Current state
Local `main` is ahead of `public/main` by 9 commits as of this edit (`git rev-list --count public/main..HEAD`; measure it, do not trust this line). The list in this file ages the moment it is written, so it is not copied here.

Remote layout is being consolidated to one remote, `origin` = `jberggre/Agent-faraday` (public). The old private remote `project-faraday` is read-only from here on.

## Done
1. **app_wrapper** (Gemini/Copilot web drivers over CDP, intent router, dispatcher, MCP server). Chrome launches headless on demand and closes when done. Router model is `gemma4:12b`.
2. **Telegram gateway**: multi-model routing, `sendPhoto` image handoff with retries, outbound guard, session history.
3. **Plugins page** (`web/workbench/views/plugins.js`): Marketplace and Installed tabs, search and source filters, curated connectors, community directories (Claude/Copilot/Gemini), CLI tool scan, inspector drawer, local folder install. Backend `browse`/`source` params added to `GET /v1/addons/directories`.
4. KPI strips added to `mcp.js`, `connectors.js` and `knowledge.js`. Duplicate connector handlers removed from `dashboard-workbench.js`. Four unused CSS classes removed. `.fa-plug-*` styles added to `styles/controls.css`.
5. Verified after the Plugins work:
   - `node --test`: 1023 pass, 0 fail.
   - pytest (`test_app_css_classes`, `test_theme_contrast`, `test_directories`, `test_directory_routes`, `test_control_route_tables`): 107 passed, twice.
   - `ruff check`: passed.
   - After restarting `faraday-control` and `faraday-telegram-control`: the four core services were active and `faraday-chrome-cdp` inactive, as intended.
   - Live `GET /v1/addons/directories?browse=1`, `/v1/workbench/plugins` and `/v1/addons` all returned 200.
   - Live `IntentRouter` returned a valid route.

## Left to do (in order)

### 1. Fix the failing live smoke test
`.venv/bin/python -m pytest -q app_wrapper/tests/test_cdp_smoke.py` gave 2 passed, 1 failed.
- Failing: `test_gemini_image_smoke`, with `error_code == SELECTOR_ERROR` instead of `NONE`.
- Likely cause: Gemini's image-generation page markup changed. Inspect the image-detection and completion logic in `app_wrapper/drivers/gemini_web.py` and `_web_common.py`.
- Do not mark the test skipped to get around it. Fix the selectors, or confirm it is a login problem (`AUTH_REQUIRED` is the legitimate skip).
- Afterwards confirm no Chrome is left running: `pgrep -af faraday-chrome-profile` must print nothing.

### 2. Finish Phase 4 hygiene and push
- `git diff --stat HEAD -- faraday_ops/rails.py` must be empty.
- `rm -rf .pytest_cache`
- `.venv/bin/python scripts/public_scan.py --summary` must report `hits: 0`.
- `git push public main`

### 3. Tasks page (Gemini/Copilot style) at `#/dashboard/tasks` — done, kept for reference

Checked against the code on 2026-12-14: `web/workbench/views/tasks.js` exists, `["tasks", "Tasks",
`list-check`]` is in `DASHBOARD_SECTIONS` (`views/dashboard.js:22`), `app-shell.js:913` routes the
section, `styles/controls.css` carries six `.fa-tasks-*` rules, and
`web/workbench/test/dashboard-tasks.test.mjs` passes (3 tests). The bullets below are what was
asked for, not work still to do.

- Add `["tasks", "Tasks", "list-check"]` to the primary `DASHBOARD_SECTIONS` in `web/workbench/views/dashboard.js`. Do not add it to `ADVANCED_SECTION_IDS`.
- Add the route in `app-shell.js` and state and handlers in `components/dashboard-workbench.js`. Add `"tasks"` to `handles()` and `loadSection()`.
- Create `web/workbench/views/tasks.js` with:
  - header and KPI strip (Scheduled, Active, Completed, Runs)
  - tabs Scheduled | Active | History, plus search
  - "+ New Task" composer with title, prompt, and schedule (`on_demand`, `hourly`, `daily HH:MM`, `weekly`, `every Nh` or `every Nm`) wired to `POST /v1/workbench/jobs/create`
  - task cards with **Run now** (`/v1/workbench/jobs/run`), **Mark done** (`/v1/workbench/jobs/done`), GPU toggle (`/v1/workbench/jobs/toggle-gpu`), and a run-history inspector
  - data from `GET /v1/workbench/jobs`, which returns `side_jobs`, `day_jobs`, `gpu_exempt` and `runs`
- Add `.fa-tasks-*` styles in `styles/controls.css`.
- Add `web/workbench/test/dashboard-tasks.test.mjs`.
- Every CSS class must be used in JS, or `tests/test_app_css_classes.py` fails.

### 4. Main page redesign (Copilot/Gemini feel, Nebula Dark colours) — done, kept for reference

Checked against the code on 2026-12-14: the live landing is `renderLandingStage` in
`web/workbench/app-shell.js` (the `fa-hero-wrap` block moved out of `app-chat.js`, which is no longer
the path a reader sees), `[data-action="starter-prompt"]` cards and `#build-prompt` are in place, the
classes are `.fa-hero-*` and `.fa-starter-*` shared by both renderers, and the follow-up chip test in
`web/workbench/test/wave5-regressions.test.mjs` passes. The narrow-screen overflow this section did
not cover is fixed in the commit "workbench: stop the last starter card sliding under the composer".

- Palette: background `#000c23`, primary `#e97425`, secondary `#f0d23b`. Use the existing `--fa-*` tokens, not hard-coded hex.
- The empty-state hero is in `renderBuildPanel` in `web/workbench/app-chat.js` (the `fa-hero-wrap` block). The composer is `renderComposerBox` in the same file. Styles are in `web/workbench/styles/layout.css` and the sibling chat styles.
- Target: centred greeting, an elevated centred composer card while `turns.length === 0`, and four quick-action cards underneath (Build or edit code, Research on the web, Generate an image `/img`, Create a recurring task). Once a conversation starts, return to the normal docked composer.
- Keep these existing hooks: `#build-prompt`, `[data-action="build-send"]`, `[data-action="add-context"]`, `[data-action="toggle-plan-first"]`, `[data-action="starter-prompt"]`.
- Also fix the follow-up chips showing `[object Object]`. A regression test already exists (`finished turn renders follow-up chip labels and prompts cleanly without [object Object]`), so check that the live path matches it.
- Run `tests/test_theme_contrast.py` after the colour changes.

### 5. Final verification and push
Run the full gate from the Rules section. Then restart `faraday-control.service` and confirm it is active. Push `public main` only if `public_scan.py` reports `hits: 0`.

## Useful facts
- Control API is a Unix socket at `/home/james/.faraday/state/control.sock`, with the token in `/home/james/.faraday/state/control.token`.
- Installed Ollama models: `qwen4:35b-a3b`, `gemma4:26b-a4b`, `gemma4:12b`, `gpt-oss:20b`, `deepseek-r1:14b`, `nomic-embed-text`.
- Known open owner decision in the daemon: goal `release_items_open` is 13 against a target of 0 (this is not part of this handoff).
