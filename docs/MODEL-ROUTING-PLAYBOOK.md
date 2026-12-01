# Model Routing & Delegation Playbook

This document captures the exact decision process Faraday uses (via `seats:`, `faraday_ops/router.py`, and `faraday_ops/quota_pools.py`) to match **each task** to the **right concrete model** while conserving GPU minutes and paid frontier quotas.

---

## 1. The 5-Step Decision Thought Process

Before dispatching any prompt or delegating any build, evaluate these five gates in order:

1. **Privacy Gate (`private: true` or PII/shop/financial data):**
   - **Rule:** Never leave the machine. Route exclusively to local loopback models (`gemma4:12b`, `qwen3.6:35b-a3b`, `deepseek-r1:14b`, `qwen2.5-vl`, `nomic-embed-text`). Disable `delegate` and network tools.
2. **Task-Type & Complexity Classification:**
   - **Routine / boilerplate / packaging / unit tests:** Low ambiguity, clear spec → **Free Cloud (`$0.00`)** first (`opencode-zen` → `opencode/deepseek-v4.1-flash-free`), then `copilot` (`mai-code-2-flash` / Copilot CLI).
   - **Full-stack multi-file implementation (backend + UI + tests):** Medium complexity → **Coding Subscription (`copilot`)** or **Local Builder (`qwen3.6:35b-a3b`)** when offline.
   - **Cross-surface architecture / memory unification / complex refactoring:** High ambiguity, touches multiple subsystems → **Frontier Sonnet (`claude` / `antigravity-sonnet` → `claude-sonnet-4-6`)** or **Hydrogen (`antigravity-hydrogen` → `gemini-4-hydrogen-high`)**.
   - **Blind diff review / UX & security audit:**
     - Routine review → **Fast Flash (`antigravity` → `gemini-4-hydrogen-low`)** or **`copilot-review`** (read-only).
     - High-importance / release-gate audit → **`antigravity-sonnet`** (`claude-sonnet-4-6`) or **`antigravity-opus`** (`claude-opus-4-6-thinking`).
   - **Large-context research / synthesis:** **`antigravity-hydrogen`** (`gemini-4-hydrogen-high`) or **`gemini`** (`gemini-3-flash-preview`).
3. **Quota-Pool & Burn-Window Check (`quota_pools.py`):**
   - Check resetting pools (`copilot`, `antigravity_claude`, `antigravity_gemini`, `ai_studio_monthly`).
   - If a pool is inside its `burn_window_hours` with `>= burn_min_remaining_pct` unused, promote it for read-only sweeps (`review` / `research`) so expiring quota is never wasted.
   - Otherwise, preserve high-burn frontier pools (`claude-sonnet-4-6`, `claude-opus-4-6-thinking`, `gemini-4-hydrogen-high`) for `importance="high"` tasks.
4. **Disjoint-File Parallelism:**
   - When delegating multiple tasks concurrently (`claude` + `copilot` + `opencode-zen`), partition target files so no two workers edit the same file simultaneously.
5. **Local Verification Gate (Never Trust a Delegate Blindly):**
   - Every delegated change is verified locally by running targeted `pytest`, `node --test`, and `ruff check` before committing.

---

> 2026-11-30: `agy models` lists only `gemini-4-hydrogen-{low,medium,high,xhigh}` on this account. The `antigravity-sonnet`, `antigravity-opus` and `antigravity-gpt` entries are blocked in config until their models are listed again.

## 2. Concrete Model-to-Provider-to-Task Map

| Concrete Model | Faraday Provider / Seat | Cost / Pool | Best-Fit Tasks |
|---|---|---|---|
| `gemma4:12b` | `dispatcher` (Ollama local) | Local GPU | Fast local routing, Private mode, PII/receipts, everyday chat |
| `qwen3.6:35b-a3b` | `local-builder` (Ollama local) | Local GPU | Offline/private multi-file coding & refactoring |
| `deepseek-r1:14b` | `local-architect` (Ollama local) | Local GPU | Local deep planning & reasoning |
| `qwen2.5-vl` | `vision` (Ollama local) | Local GPU | Screenshot & image inspection (`fs_view_image`) |
| `nomic-embed-text` | `embedder` (Ollama local) | Local GPU | `knowledge.db` FTS5/vector RAG indexing |
| `opencode/deepseek-v4.1-flash-free` | `opencode-zen` | `$0.00` (zero-retention) | Standalone modules, packaging, `install.sh`, unit tests |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | `free-cloud-nemotron` | `$0.00` (OpenRouter free) | Non-private cloud chat failover |
| `google/gemma-4-31b-it:free` | `free-cloud-gemma4` | `$0.00` (OpenRouter free) | Non-private lightweight cloud failover |
| GitHub Copilot CLI (`mai-code-2-flash` / Copilot) | `copilot` / `copilot-review` | `copilot` monthly pool | Full-stack feature builds (backend + UI + tests), fast read-only reviews |
| `claude-sonnet-4-6` | `claude` / `antigravity-sonnet` | `antigravity_claude` weekly pool | Cross-surface architecture, memory/session glue, UI refactors, high-importance reviews |
| `claude-opus-4-6-thinking` | `antigravity-opus` | `antigravity_claude` weekly pool | Hardest architectural deadlocks & release-gate audits |
| `gemini-4-hydrogen-low` | `antigravity` | `antigravity_gemini` weekly pool | Routine blind diff reviews & visual/UX checks (cheapest on quota) |
| `gemini-4-hydrogen-high` | `antigravity-hydrogen` | `antigravity_gemini` weekly pool | Deep research, multi-doc synthesis, complex planning |
| `gpt-oss-120b-medium` | `antigravity-gpt` | `antigravity_gemini` weekly pool | Open-weight reasoning & secondary review |
| `gemini-3-flash-preview` | `gemini` | `ai_studio_monthly` pool | Fast read-only CLI research (`--approval-mode plan`) |
