# Faraday Quickstart

## Install

From a source checkout on Linux:

```bash
./install.sh --dry-run   # preview what will be installed
./install.sh             # install dependencies and Faraday
```

Or install into a Python 3.12+ virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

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
