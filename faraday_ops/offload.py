"""Offloading a stuck task to a free CLI agent, as a supervised subprocess.

The local roster is a queue on one 16 GB card: a 14B coder is cold for 20-60 s
and can still miss three times in a row. Free CLI agents are the pressure valve.
`opencode run "<prompt>"` is non-interactive and prints its reply, so the builder
can hand off what it cannot land and come back with text.

Three rules make that safe rather than magical:

1. **A child process, not a peer.** argv only (never a shell), stdin closed so a
   TUI cannot hang waiting for a terminal, a hard timeout that kills the process
   group, and a working directory restricted to roots the owner listed.
2. **A filtered environment.** The child gets PATH, HOME, locale and XDG paths.
   The Telegram token, payment secret, Sheets secret and Alpaca keys are not
   inherited, so a third-party agent cannot read Faraday's money channels by
   accident. The one credential a provider *is* given comes from the machine-local
   `offload.secrets_file`, and only under a name that provider lists.
3. **Output is not trusted.** `run()` returns `verified: None` and
   `requires_verification: true`. A diff from a CLI agent is more generated code
   and still has to pass `verifier_gate` before anything is delivered.

`freebuff` is an interactive TUI with no headless flag (CodebuffAI/freebuff#947),
so it runs in `mode: tty`: the agent is spawned on a pseudo-terminal, the prompt
is typed into it, and its output is watched until it prints a completion marker.
That is the same session a person would have, minus the screen. Completion is a
marker rather than an inference - a quiet pty means "quiet", not "done" - and a
run that goes idle without the marker is reported as partial, not as success.

One provider is a single point of failure: free tiers run out, a login expires, a
binary is missing on a fresh hub. `provider: auto` walks `offload.chain` and stops
at the first run that completes, so the builder always has somewhere to hand a
stuck task. Only free clients are in the default chain, and every batch
one runs read-only: the gate approves code, not the CLI.

A serial walk spends one provider's quota before learning the next one was free,
so `run_parallel()` puts the same brief to several agents at once.
`strategy: race` reports the first reply that completes and `gather` returns every
reply for comparison; both still count each run against the daily cap, and every
reply remains unverified text. The workers are joined before returning, so a
race costs the slowest provider's timeout rather than silently leaving an agent
writing into the working tree after the caller has moved on.
"""
from __future__ import annotations

import os  # noqa: F401 - re-export
import shutil  # noqa: F401 - tests patch offload.shutil
import subprocess  # noqa: F401 - tests patch offload.subprocess
import sys  # noqa: F401 - re-export

from . import config as config_mod  # noqa: F401
from .offload_brief import (  # noqa: F401
    BLOCKER_RE,
    _brief_cfg,
    _brief_enabled,
    _brief_keep,
    _brief_lines,
    _brief_subdir,
    _discard_brief,
    _paste_rules,
    _validate_prompt,
    brief_text,
    find_blocker,
    paste_text,
    rules_text,
    write_brief,
)
from .offload_config import (  # noqa: F401
    BRIEF_TOKEN,
    CANCEL_MODES,
    DEFAULT_COOLDOWN_S,
    DEFAULT_DONE_MARKER,
    DEFAULT_MAX_PROMPT_CHARS,
    DEFAULT_TIMEOUT_S,
    HANDOFFS,
    INSTRUCTION_TOKEN,
    KNOWN_TASKS,
    MODES,
    PROMPT_TOKEN,
    PROPOSALS,
    STRATEGIES,
    OffloadError,
    Provider,
    _compiles,
    _log_dir,
    _offload_cfg,
    _parallel_cfg,
    _policy_cfg,
    _task_list,
    enabled,
    parallel_enabled,
    parallel_settings,
    policy_enabled,
    policy_settings,
    providers,
)
from .offload_env import (  # noqa: F401
    BASE_ENV,
    DEFAULT_SECRETS_FILE,
    REPO_ROOT,
    _cwd_roots,
    missing_env,
    read_secrets,
    resolve_cwd,
    safe_env,
    secrets_path,
)
from .offload_exec import (  # noqa: F401
    _run_batch_streaming,
    _run_tty,
)
from .offload_parallel import run_parallel  # noqa: F401
from .offload_plan import (  # noqa: F401
    CWD_TOKEN,
    INSTALL_TIMEOUT_S,
    TOKEN_RE,
    _helper_state,
    _paced,
    apply_policy,
    child_env,
    doctor,
    helper_states,
    install_missing,
    plan,
    resolve_chain,
    scoreboard,
)
from .offload_proc import (  # noqa: F401
    ANSI_RE,
    BRIEF_INSTRUCTION,
    OSC_RE,
    STDERR_TAIL,
    STDOUT_HEAD,
    TRANSIENT_RE,
    _MODEL_GONE,
    _absorb_usage_file,
    _clean_tty,
    _complete_batch,
    _empty_result,
    _flatten,
    _giving_up,
    _is_transient,
    _is_windows,
    _kill,
    _pump_fd,
    _set_winsize,
    _transcript_stamp,
    _truncate,
    _tty_blocker,
    _tty_prompt,
    _write_transcript,
)
from .offload_report import (  # noqa: F401
    PROBE_TIMEOUT_S,
    _CONNECTOR_TARGETS,
    _allowance,
    _finish_watch,
    _normalise_reply,
    _probe,
    _share_connectors,
    _start_watch,
    _uncapped_names,
    _watch_data_dir,
    _watch_sink,
    compare_replies,
    usage,
)
from .offload_run import (  # noqa: F401
    _ATTEMPT,
    LOCAL_FAMILY,
    TRANSIENT_BACKOFF_S,
    TRANSIENT_NOTE,
    _apply_review_verdict,
    _local_provider,
    _log_result,
    _prompt_limit,
    _run_one,
    _run_one_retrying,
    _run_watching_files,
    run,
    run_chain,
    sensitive_values,
)
from .offload_state import (  # noqa: F401
    AUTH_PATTERNS,
    AUTH_SCAN_MAX_CHARS,
    AUTH_SECRET_RE,
    LOGIN_RETRY_S,
    QUOTA_RE,
    RETRY_IN_RE,
    RETRY_MS_RE,
    _auth_failure_line,
    _cooldown_remaining,
    _login_lapsed,
    _rest_siblings,
    _siblings,
    load_state,
    looks_rate_limited,
    provider_health,
    quota_retry_after_s,
    record_outcome,
    save_state,
    state_path,
)
