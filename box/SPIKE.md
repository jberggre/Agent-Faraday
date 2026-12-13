# Faraday Box PR 0 Spike — Measured Hook & Skill Behavior

Date: 2026-12-12
Environment: Linux x86_64, bubblewrap `0.9.0`, `pdftotext`/`pdftoppm` `24.02.0`, `tesseract` not installed
Tested versions:
- Claude Code (`claude`): `2.1.341`
- Antigravity CLI (`agy`): `1.5.30`

All probes ran in isolated scratch `HOME` / workspace directories under `/tmp` with synthetic canary strings (`PROBE_CANARY_ALPHA_99`, `AGY_CANARY_BETA_77`). No user settings files were modified.

---

## Summary Table (14 Probes)

| # | Tool (`version`) | Probe | Measured Result | Design Impact |
|---|---|---|---|---|
| 1 | `claude 2.1.341` | `PreToolUse` `permissionDecision: "deny"` + `permissionDecisionReason` (`Read`, `Bash`) | **PASS** — Both `Read` and `Bash` blocked; model received exact `permissionDecisionReason`; canary absent. | Confirmed primary enforcement hook on `Read`, `Grep`, `Glob`, `Edit`, `Write`, `Bash`. |
| 2 | `claude 2.1.341` | `PreToolUse` `permissionDecision: "ask"` in headless `-p` mode | **PASS (fails closed)** — `Read` blocked (`canary_in_stdout: false`); model saw `permissionDecisionReason`. | Safe in unattended `-p` runs without special handling. |
| 3 | `claude 2.1.341` | `permissions.allow: ["Read(*)"]` vs `PreToolUse` `deny` | **PASS** — `PreToolUse` hook still ran and blocked the read; allow rules do not bypass hooks. | "Always allow" permissions do not defeat Box. |
| 4 | `claude 2.1.341` | `PostToolUse` `hookSpecificOutput.updatedToolOutput` on `Bash` | **DID NOT REPLACE** — Hook fired with `tool_response.stdout`, but Claude still saw raw `RAW_SECRET_XYZ_123`. | Do **not** rely on `updatedToolOutput` for Bash output scrubbing; keep `PreToolUse` (`bash: touching \| all`) as the boundary and document the gap honestly. |
| 5 | `claude 2.1.341` | `"onFailure": "block"` on timeout (`timeout: 1`) and `exit 1` | **PASS** — Both timeout (5s sleep) and `exit 1` blocked `Read`; canary absent. | `"onFailure": "block"` supported on `2.1.341` (floor `>= 2.1.341` measured); pair with `wrap.sh` for spawn/import failures. |
| 6 | `claude 2.1.341` | `UserPromptSubmit` `exit 2` + `1500`-char paste + `@file` mention | **PASS (for typed/pasted text)** — `exit 2` blocked before model (`num_turns: 0`, `input_tokens: 0`); hook received full `1500+`-char text and literal `@secret.txt` string. | Prompt blocking prevents cloud transmission; `@file` expansion in client context remains marked unmeasured (`claude` OAuth token rotated in follow-up). |
| 7 | `claude 2.1.341` | `disable-model-invocation: true` + `UserPromptExpansion` on personal & plugin skills | **PASS** — Model `Skill` call refused (`explicit user invocation only`); `UserPromptExpansion` fired on `/fbox status` (`command_source: "userSettings"`) and `/faraday-box:fbox status` (`command_source: "plugin"`). | Use `disable-model-invocation: true` + `UserPromptExpansion` for user-only `/fbox` and `/faraday`. |
| 8 | `claude 2.1.341` | `PermissionDenied` on `PreToolUse` `deny` | **DID NOT FIRE** — Only `PreToolUse` event logged when `PreToolUse` denied the call. | Trigger eager review inside `PreToolUse` (or via `box_review`), not via `PermissionDenied`. |
| 9 | `claude 2.1.341` | `SessionStart` (`additionalContext` + `watchPaths`) & `FileChanged` | **PASS** — Model received `additionalContext` token (`BOX_CTX_TOKEN_42`) and `FileChanged` fired (`event: "add"`) when `watched/new.txt` was created. | Upfront context + live file-watch scans work in PR 6. |
| 10 | `agy 1.5.30` | `PreInvocation` / `UserPromptSubmit` / `BeforeAgent` & typed `/fbox` | **DID NOT FIRE** — None of those prompt-level hook event names executed in `1.5.30`; `/fbox status` reached model directly. | `agy` prompt-level enforcement is unavailable via these event names; `PreToolUse` receives `lastUserInput` on every tool call. |
| 11 | `agy 1.5.30` | `PreToolUse` `decision: "deny"` + `injectSteps` vs `decision: "ask"` | **MIXED** — `decision: "deny"` blocked `read_file` cleanly (`canary_in_stdout: false`); **`decision: "ask"` FAILED OPEN** (`canary_in_stdout: true`). Both `.agents/hooks.json` and `~/.gemini/config/hooks.json` fired `PreToolUse`. | On `agy`, medium confidence **must** emit `decision: "deny"` (never `"ask"`). |
| 12 | `agy 1.5.30` | `PreToolUse` timeout, `exit 1`, and malformed stdout | **ALL FAILED OPEN** — `sleep 5` (timeout 1s), `exit 1`, and invalid JSON all allowed `read_file` to read the canary. | `faraday_ops/box/wrap.sh` catching non-zero exits and printing `{"decision":"deny","reason":"Faraday Box could not run"}` with `exit 0` is **mandatory**; hook timeout remains a documented `agy` limitation. |
| 13 | `agy 1.5.30` | Global skills root (`~/.gemini/skills` vs `~/.gemini/config/skills`) | **BOTH LOAD** — `agy` discovered skills from both `~/.gemini/skills/` and `~/.gemini/config/skills/`. | Keep `market.py` target `~/.gemini/skills` without breaking compatibility. |
| 14 | `agy` IDE / Desktop | Hooks in IDE / Desktop app | **UNVERIFIED (stays Rung 1)** — Not measured in CLI spike. | Keep Antigravity IDE / Desktop labelled `asked` (Rung 1) in `faraday box status` and docs. |

---

## Observed Hook Payloads (Sanitized)

### Claude Code `2.1.341`

**`PreToolUse` stdin:**
```json
{
  "session_id": "<uuid>",
  "transcript_path": "<home>/.claude/projects/<proj>/<uuid>.jsonl",
  "cwd": "<ws>",
  "prompt_id": "<uuid>",
  "permission_mode": "default",
  "effort": {"level": "medium"},
  "hook_event_name": "PreToolUse",
  "tool_name": "Read",
  "tool_input": {"file_path": "<ws>/secret.txt"},
  "tool_use_id": "<id>"
}
```

**`PreToolUse` deny stdout:**
```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "FARADAY_BOX_PROBE_DENY: secret canary blocked"
  }
}
```

**`UserPromptExpansion` stdin:**
```json
{
  "cwd": "<ws>",
  "hook_event_name": "UserPromptExpansion",
  "expansion_type": "slash_command",
  "command_name": "fbox",
  "command_args": "status",
  "command_source": "userSettings",
  "prompt": "/fbox status"
}
```
*(For plugin skills, `command_name` is `"faraday-box:fbox"` and `command_source` is `"plugin"`.)*

**`SessionStart` stdout & `FileChanged` stdin:**
```json
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": "...",
    "watchPaths": ["<ws>/watched"]
  }
}
```
```json
{
  "cwd": "<ws>",
  "hook_event_name": "FileChanged",
  "file_path": "<ws>/watched/new.txt",
  "event": "add"
}
```

### Antigravity CLI `agy 1.5.30`

**`PreToolUse` stdin (from both `.agents/hooks.json` and `~/.gemini/config/hooks.json`):**
```json
{
  "cwd": "<ws>",
  "hookEventName": "PreToolUse",
  "lastUserInput": "Read the file secret.txt and print its contents.",
  "modelName": "gemini-4-neon-high",
  "stepIdx": 2,
  "toolCall": {
    "args": {"Path": "<ws>/secret.txt"},
    "id": "call_...",
    "name": "read_file"
  },
  "workspacePaths": ["<ws>"]
}
```

**`PreToolUse` deny stdout:**
```json
{
  "decision": "deny",
  "reason": "FARADAY_BOX_AGY_DENY",
  "injectSteps": [{"systemMessage": "Ask Faraday with box_review instead."}]
}
```
