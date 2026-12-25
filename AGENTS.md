# Faraday: instructions for the agent

- **No AI attribution of any kind.** No `Co-Authored-By:`, no `Generated with ...`, no `Signed-off-by` for a tool. `.githooks/commit-msg` refuses it. Do not weaken or bypass that hook. If a tool adds a footer, strip it. Enable the hooks in a fresh clone: `git config core.hooksPath .githooks`.
- **Claims must be measured.** Do not describe something as working because it is designed. Say what was not tested.
- **Commit style:** an imperative subject, then one or two sentences on why.
- **Tests leave nothing behind.** They write only to temporary folders.
- **Small files.** `npm run lint:caps` has the limits.
- **Run `npm run check`** before proposing a change.
- New runnable scripts need the exec bit: `git update-index --chmod=+x path`.
