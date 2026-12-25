# Contributing

```bash
npm install
git config core.hooksPath .githooks
npm run check      # types, file sizes, placeholder scan, tests and the web build
```

The tests write only to temporary folders. They need `git` and bubblewrap. No model or network is needed.

`npm run smoke` drives the page in Chrome or Chromium with the Demo model. `npm run smoke:live` needs Ollama with `gemma4:12b`.

## Commits

Use an imperative subject, then one or two sentences on why the change is needed. No marketing language.

This repository carries no AI attribution: no `Co-Authored-By:`, no `Generated with ...`. The commit hook refuses it.

## Private details

`python3 tools/public_scan.py . --summary` looks for keys, email addresses, home folders and other private details. The push hook runs it before anything goes to the public repository. Put your own words to look for, one per line, in `~/.config/faraday/private-terms.txt`.

## Claims

Say only what was measured, and say what was not tested.
