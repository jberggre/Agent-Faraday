---
name: fbox
description: Faraday Box slash command for sandboxed file review and policy enforcement
disable-model-invocation: true
---

# /fbox

The `/fbox` command provides direct access to Faraday Box operations from your chat interface.

## Usage

Type `/fbox` followed by a subcommand:

- `/fbox box` — Enable and scan the current workspace
- `/fbox status` — Show current box configuration state
- `/fbox add <glob>` — Add a path pattern to box protection
- `/fbox remove <glob>` — Remove a path pattern from box protection
- `/fbox allow <path>` — Allow a specific file for this session
- `/fbox explain <path>` — Explain why a path is boxed or not
- `/fbox share` — Write team-shareable .faraday-box.yaml
- `/fbox off` — Pause box enforcement for this session
- `/fbox on` — Resume box enforcement for this session
- `/fbox undo` — Replay journal records to undo recent changes

## Examples

```
/fbox box
/fbox status
/fbox add "**/*.pem"
/fbox allow /path/to/sensitive/file.txt
/fbox explain src/config.py
```

## What it does

Faraday Box enforces local policy on file access. When enabled, it classifies files as "boxed" (protected) or "not boxed" based on:
- Path patterns (globs) configured in box.paths
- Private projects from improve.private_projects
- Protected paths from safety.protected_paths
- Personal document filename cues

The `/fbox` command lets you control these settings without editing config files directly.