# Contributing

## Development checkout

Make a local checkout and work from its root. For the Linux workstation:

```bash
./bootstrap.sh --dev
```

Bootstrap creates `.venv`, installs the pinned dependencies, links `bin/faraday` into `~/.local/bin` and enables the commit hook. An editable install is also supported:

```bash
pip install -e .
```

The wheel alone does not carry `config/`, `skills/`, `mcp_servers/` or `web/workbench/`; work from the checkout.

## Checks

Run the checks CI runs before proposing a change:

```bash
ruff check mcp_servers faraday_ops tests
python -m pytest tests -q
node --test web/workbench/test/*.test.mjs
```

## Commits

Use an imperative subject, then one or two sentences on why the change is needed. No marketing language.

This repository carries no AI attribution of any kind: no `Co-Authored-By:`, no `Generated with ...` or `🤖` line, no `Signed-off-by` for a tool. `.githooks/commit-msg` rejects commits with a footer. Enable it in a fresh clone:

```bash
git config core.hooksPath .githooks
```

If a tool adds a footer by default, strip it before committing.

## New scripts

Windows git does not record file modes, so a new file with a shebang lands as `100644` and ruff's `EXE001` fails CI on Linux. After adding a runnable script:

```bash
git update-index --chmod=+x mcp_servers/your_server.py
```

## Claims

Every statement in `docs`, `README`, `ARCHITECTURE` and `SOUL` must have a measurement behind it or be labelled `[planned]` / "not run". Do not describe a module as working because it is designed; keep `[planned]` markers honest as modules land.
