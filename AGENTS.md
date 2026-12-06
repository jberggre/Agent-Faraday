# Faraday — instructions for the agent

## No co-authoring, ever

This repository carries **no AI attribution of any kind**. Commit messages end at
their own last line:

- no `Co-Authored-By:` trailer, including for models or assistants
- no `Generated with ...` / `🤖` lines
- no `Signed-off-by` for a tool

This is enforced mechanically by `.githooks/commit-msg`, which rejects the commit.
Do not weaken or bypass that hook. If a tool adds a footer by default, strip it
before committing.

Enable the hook in any fresh clone:

```bash
git config core.hooksPath .githooks
```

## Claims must be measured

Every statement in `docs`, `README`, `ARCHITECTURE` and `SOUL` either has a
measurement behind it or is labelled `[planned]` / "not run". Do not describe a
module as working because it is designed.

## What exists vs what is designed

`README.md` marks design-target modules `[planned]`. Keep that honest as modules
land.

## New scripts need the exec bit in the index

Windows git does not record file modes, so a new file with a shebang lands as
`100644` and ruff's `EXE001` fails CI on Linux. After adding a runnable script:

```bash
git update-index --chmod=+x mcp_servers/your_server.py
```

This has already broken the build twice.

## Commit style

Imperative subject, then one or two sentences on *why* the change was needed.
No marketing language.

## Keep files small

No new code in a Python file that is over 2,000 lines. Put it in a new module and
import it.

## Tests leave nothing behind

A test writes only under pytest's `tmp_path` (or `tmp_path_factory`), never into the
repository, and it must pass when the same test file is run twice in a row. Run a new
test file twice and then `git status` before you commit: any new untracked file means
the test is not hermetic.
