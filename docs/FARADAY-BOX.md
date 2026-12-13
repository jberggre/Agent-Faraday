# Faraday Box — Design and Limits

**Status: [implemented]** — PR 0–11 are implemented (`check`, `explain`, `status`, `scan`, `snapshot`, `hook`, `show`, `snippet`, `install`, `uninstall`, `doctor`, `profile`, `prove`, `shim-status`). Coverage limits measured in the spike remain documented below.

## Overview

Faraday Box is a sandboxed file review and policy enforcement system that protects sensitive content from cloud AI tools. It classifies paths and text against policy rules, enforces boundaries via external agent CLI hooks, and provides deterministic local classification with a closed reason vocabulary.

## Limits and Coverage Gaps

### What Box Covers
- Path classification against globs, protected paths, private projects, and keywords
- Text classification for secrets and private keywords
- Hook enforcement on Claude Code 2.1.341 and Antigravity CLI (agy) 1.5.30
- Deterministic local classification with closed reason vocabulary (max 40 chars per reason)

### What Box Does NOT Cover
1. **Antigravity IDE/Desktop hooks**: Not measured in the spike; remains at Rung 1 (asked)
2. **Hook timeout on agy**: Timeout failures fail open; `wrap.sh` is mandatory to catch non-zero exits
3. **PostToolUse output replacement**: Claude Code does not replace Bash output via `updatedToolOutput`; rely on `PreToolUse` for enforcement
4. **@file expansion in client context**: Marked unmeasured; OAuth token rotation prevented follow-up testing
5. **PermissionDenied events**: Do not fire on `PreToolUse` deny; trigger eager review inside `PreToolUse` instead
6. **Hook enforcement on other AI tools**: Only Claude Code and agy measured; other tools untested

## Measured Hook Behavior

See `box/SPIKE.md` for the full 14-probe spike measuring hook behavior on:
- Claude Code (`claude`) 2.1.341
- Antigravity CLI (`agy`) 1.5.30

### Key Findings

#### Claude Code 2.1.341
- `PreToolUse` deny blocks reads and bash commands reliably
- `permissionDecision: "ask"` fails closed in headless `-p` mode (safe for unattended runs)
- `permissions.allow` rules do not bypass `PreToolUse` hooks
- `PostToolUse` `updatedToolOutput` does NOT replace Bash output; keep `PreToolUse` as the boundary
- `UserPromptSubmit` exit 2 blocks typed/pasted text before model
- `SessionStart` `additionalContext` and `FileChanged` work for upfront context and live file-watch scans

#### Antigravity CLI (agy) 1.5.30
- `PreToolUse` `decision: "deny"` blocks reads cleanly
- `decision: "ask"` FAILS OPEN (canary appears in stdout); must emit `decision: "deny"` for medium confidence
- Hook timeout, exit 1, and malformed stdout ALL FAIL OPEN; `wrap.sh` is mandatory
- Prompt-level hook event names (`PreInvocation`, `UserPromptSubmit`, `BeforeAgent`) do NOT fire in 1.5.30
- `PreToolUse` receives `lastUserInput` on every tool call

## Implemented Commands

### `faraday box check`

Classify paths or stdin text against box policy.

```bash
# Check a file path
faraday box check /path/to/file.txt

# Check multiple paths
faraday box check file1.txt file2.txt

# Check stdin text
echo "secret content" | faraday box check -

# JSON output
faraday box check --json /path/to/file.txt

# Specify workspace for path classification
faraday box check --workspace /project /path/to/file.txt
```

Returns:
- `boxed` with confidence and reason if the path/text matches policy
- `not boxed` with confidence and reason if no rule applies
- Exit code 0 on valid run, 1 on config error or invalid args

### `faraday box explain`

Explain which rule/config/category/trust-tier applies to a path.

```bash
# Explain a path
faraday box explain /path/to/file.txt

# JSON output
faraday box explain --json /path/to/file.txt

# Specify workspace
faraday box explain --workspace /project /path/to/file.txt
```

Never prints file content; only classification metadata.

### `faraday box status`

Print current enabled state, configured globs/projects/keywords count, and trust tier.

```bash
# Human-readable status
faraday box status

# JSON status
faraday box status --json
```

### `faraday box prove`

Run canary proof harness for claude or agy. Mechanically proves canary blocking, transcript absence, receipt creation, hook latency, and benign false-positive rate.

```bash
# Prove claude hooks (simulated mode)
faraday box prove claude

# Prove agy hooks with latency measurement
faraday box prove agy --latency

# Run against real CLI binary
faraday box prove claude --live

# JSON output
faraday box prove claude --json

# Specify output directory for proof markdown
faraday box prove claude --out /path/to/output
```

Returns:
- Exit code 0 if all canary probes pass and benign_denied == 0
- Exit code 1 if any probe fails
- Writes `PROOF-<tool>.md` to output directory
- Saves proof status to `<faraday_home>/box/proofs.json` for staleness detection

## Planned Commands

The following commands are planned but not yet implemented:

- `faraday box review` — eager review of flagged content
- `faraday box receipts` — view stored classification receipts
- `faraday box config` — interactive configuration wizard
- `faraday box test` — run policy tests against sample content

## Configuration

Box configuration lives in the `box:` section of the Faraday config file. See `faraday_ops/box/config.py` for the full schema and defaults.

### Key Settings

- `enabled`: Enable/disable box enforcement (default: false)
- `paths`: Glob patterns for files to scan (default: `.env`, `.env.*`, `**/secrets/**`, etc.)
- `except`: Glob patterns to exclude from scanning
- `projects_from_improve`: Use private projects from improve config (default: true)
- `keywords_from_seats`: Use private keywords from seats config (default: true)
- `content_scan`: Enable content scanning for secrets (default: true)
- `scan_secrets`: Enable secret pattern detection (default: true)
- `ocr`: OCR mode for image content (`auto`, `tesseract`, `vision`, `off`; default: `auto`)
- `ask_on_medium`: Ask user on medium confidence matches (default: true)
- `remember_allow`: How long to remember allow decisions (`session`, `once`, `project`; default: `session`)
- `eager_review`: Enable eager review of flagged content (default: true)
- `return`: What to return from blocked operations (`auto`, `findings`, `summary`, `answer`, `none`; default: `auto`)
- `show_paths`: Show paths in output (default: true)
- `bash`: Bash command scanning mode (`touching`, `all`, `off`; default: `touching`)
- `receipts_days`: Days to retain receipts (default: 90)
- `store_return`: Store return values on disk (default: false)
- `allow_unsandboxed`: Allow unsandboxed operations (default: false)
- `max_items`: Maximum items to scan (default: 20)
- `max_file_bytes`: Maximum file size to scan (default: 262144)
- `timeout_s`: Timeout in seconds (default: 180)
- `trusted_model_hosts`: List of trusted model hosts
- `project_file`: Enable project file tracking (default: true)

## Architecture

- `faraday_ops/box/config.py`: Configuration loader and validation
- `faraday_ops/box/policy.py`: Deterministic local classification with closed reason vocabulary
- `faraday_ops/box/cli.py`: CLI entrypoint for check, explain, status
- `box/SPIKE.md`: Measured hook behavior on claude 2.1.341 and agy 1.5.30
- `box/wrap.sh`: Wrapper script to catch hook failures on agy

## Reason Vocabulary

Box uses a closed vocabulary of reasons (max 40 chars each):

- `private project`: Path matches a private project from improve config
- `protected path`: Path is write-protected by safety.protected_paths
- `secrets file`: Path matches a box.paths glob
- `secret content`: Text contains high-severity secret patterns
- `private keyword`: Text contains a private keyword from seats
- `personal document`: Path or text matches personal document cues
- `unscanned private`: Content could not be scanned
- `disabled`: Box is disabled
- `outside workspace`: Path is outside the workspace
- `not boxed`: No rule applies
- `config error`: Configuration is invalid

## Confidence Levels

- `high`: Deterministic match (protected path, secret pattern, private project)
- `medium`: Heuristic match (personal document cues, medium-severity patterns)
- `low`: No match or disabled

## References

- `box/SPIKE.md`: Full spike results and observed hook payloads
- `faraday_ops/safety/patterns.py`: Secret pattern detection
- `faraday_ops/safety/protected_paths.py`: Protected path enforcement
- `faraday_ops/box/config.py`: Configuration schema and defaults
- `faraday_ops/box/policy.py`: Classification logic