# Faraday Quickstart

## Install

From a source checkout on Linux:

```bash
./bootstrap.sh                   # creates .venv, installs pinned dependencies, links `faraday` into ~/.local/bin; no sudo
./install.sh --dry-run           # preview what it would do (the default)
./install.sh --yes               # uses sudo to install uv, Python 3.12, bubblewrap and nodejs, then runs bootstrap.sh --dev
```

`./bootstrap.sh` is the main path: it creates `.venv`, installs the pinned Python dependencies into it, and links `faraday` into `~/.local/bin`. It does not use sudo or install system packages.

`./install.sh` is a contributor tool. By default (or with `--dry-run`) it only prints what it would do and changes nothing. With `--yes` it uses sudo to install uv, Python 3.12, bubblewrap and nodejs, then runs `bootstrap.sh --dev`, which also installs developer tools and sets git hooks. It is meant for contributors, not for a first-time user who just wants to run Faraday.

## First-Run Setup

Run the interactive setup wizard and health check:

```bash
faraday init
faraday doctor
```

`faraday init` checks for `bwrap` (bubblewrap), local Ollama models, optional cloud API keys (stored in `~/.config/faraday/secrets.env` with mode `0600`), and monthly spend caps.

## Launch the App

```bash
faraday                  # opens the Build & Dashboard App in your browser
faraday /path/to/project # opens a specific project directly
faraday dashboard --textual  # terminal UI
```
