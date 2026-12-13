# Faraday Box

Faraday Box is a sandboxed file review and policy enforcement system for protecting sensitive content from cloud AI tools.

## Status

**[planned]** — This document describes the intended design. The CLI commands `faraday box check`, `faraday box explain`, and `faraday box status` are implemented in PR 1. All other features (hook integration, automatic scanning, receipt storage) remain planned.

## Limits and Coverage Gaps

Before using Faraday Box, understand what it does and does not cover:

### What Box Does
- Classifies paths and text against policy rules (globs, protected paths, private projects, keywords)
- Enforces boundaries via external agent CLI hooks (`PreToolUse`, `UserPromptSubmit`)
- Provides deterministic local classification with a closed reason vocabulary
- Works with Claude Code 2.1.341 and Antigravity CLI (agy) 1.5.30

### What Box Does NOT Cover
- **Antigravity IDE/Desktop hooks**: Not measured in the spike; remains at Rung 1 (asked)
- **Hook timeout on agy**: Timeout failures fail open; `wrap.sh` is mandatory to catch non-zero exits
- **PostToolUse output replacement**: Claude Code does not replace Bash output via `updatedToolOutput`; rely on `PreToolUse` for enforcement
- **@file expansion in client context**: Marked unmeasured; OAuth token rotation prevented follow-up testing
- **PermissionDenied events**: Do not fire on `PreToolUse` deny; trigger eager review inside `PreToolUse` instead

## Measured Hook Behavior

See `box/SPIKE.md` for the full 14-probe spike measuring hook behavior on:
- Claude Code (`claude`) 2.1.341
- Antigravity CLI (`agy`) 1.5.30

Key findings:
- `PreToolUse` deny blocks reads and bash commands reliably on both tools
- `decision: "ask"` fails open on agy; must emit `decision: "deny"` for medium confidence
- Hook timeout and exit 1 fail open on agy; `wrap.sh` is mandatory
- `UserPromptSubmit` exit 2 blocks typed/pasted text before model on Claude Code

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

Key settings:
- `enabled`: Enable/disable box enforcement (default: false)
- `paths`: Glob patterns for files to scan (default: `.env`, `.env.*`, `**/secrets/**`, etc.)
- `projects_from_improve`: Use private projects from improve config
- `keywords_from_seats`: Use private keywords from seats config
- `content_scan`: Enable content scanning for secrets
- `scan_secrets`: Enable secret pattern detection

## Architecture

- `faraday_ops/box/config.py`: Configuration loader and validation
- `faraday_ops/box/policy.py`: Deterministic local classification with closed reason vocabulary
- `faraday_ops/box/cli.py`: CLI entrypoint for check, explain, status
- `box/SPIKE.md`: Measured hook behavior on claude 2.1.341 and agy 1.5.30

## References

- `box/SPIKE.md`: Full spike results and observed hook payloads
- `faraday_ops/safety/patterns.py`: Secret pattern detection
- `faraday_ops/safety/protected_paths.py`: Protected path enforcement