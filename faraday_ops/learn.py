"""The ``faraday learn`` command.

Asks each connected assistant what it knows about the user, shows cleaned
facts, and saves only the ones the user approves.
"""

from __future__ import annotations

import argparse
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import learn_runs, offload, paths
from . import knowledge as knowledge_mod
from .knowledge import Knowledge
from .learn_clean import clean_reply
from .learn_interview import QUESTION, ConsentError, candidates, interview
from .learn_store import forget as _forget, save as _save


def run_learn(
    cfg: dict[str, Any],
    args: argparse.Namespace,
    *,
    ask: Callable[[str], str] = input,
    out: Callable[[object], None] = print,
    home: Path | None = None,
    kb: Knowledge | None = None,
    runner: Callable[..., dict[str, Any]] = offload.run,
) -> int:
    """Run the ``learn`` workflow.

    Returns 0 on success, 1 when an unknown provider is requested.
    """
    if home is None:
        home = paths.home()

    def answer(prompt: str = "") -> str:
        try:
            return ask(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):  # no terminal, or the user walked away: that is a no
            return ""

    if kb is None and (args.run is not None or args.forget or getattr(args, "runs", False) or not getattr(args, "list", False)):
        # Opened only when something will read or write it, and closed afterwards.
        with Knowledge(knowledge_mod.database_path()) as opened:
            return run_learn(cfg, args, ask=ask, out=out, home=home, kb=opened, runner=runner)

    # --list ---------------------------------------------------------------
    if getattr(args, "list", False):
        for cand in candidates(cfg):
            status = "locked" if cand.locked_down else "unlocked"
            out(f"{cand.name}: {status} ({cand.reason})")
        return 0

    # --forget -------------------------------------------------------------
    if args.forget:
        provider = args.forget
        if provider != learn_runs.SOURCE and provider not in offload.providers(cfg):
            out(f"[faraday] unknown provider {provider!r}")
            return 1
        result = _forget(provider, home=home, kb=kb)
        out(f"Forget {provider}: removed={result['removed']}, relabelled={result['relabelled']}")
        return 0

    # --runs ---------------------------------------------------------------
    if getattr(args, "runs", False):
        facts = learn_runs.propose(paths.workbench_db())
        if not facts:
            out("[faraday] not enough run history to see a pattern yet - nothing proposed")
            return 0
        out("From your own Faraday runs (counts only, nothing leaves this machine):")
        for i, fact in enumerate(facts, 1):
            out(f"  {i}. [{fact.category}] {fact.text}")
        out("Which to keep? (all/none/1,2,3 or press Enter for none)")
        choice = answer()
        if choice == "all":
            picked = list(range(1, len(facts) + 1))
        else:
            picked = [int(p) for p in choice.split(",") if p.strip().isdigit()]
        selected = [facts[i - 1] for i in picked if 0 < i <= len(facts)]
        if not selected:
            out("[faraday] no facts selected - nothing saved")
            return 0
        saved = _save(selected, home=home, kb=kb)
        out(f"Saved {saved['in_user_md']} fact(s) to USER.md ({saved['overflow']} overflow)")
        return 0

    # --run ----------------------------------------------------------------
    if args.run:
        providers_to_run = args.run
    else:
        # Default: every configured provider whose first command word is on PATH.
        providers_to_run = [
            name for name, prov in offload.providers(cfg).items()
            if shutil.which(prov.command[0]) is not None
        ]

    for provider in providers_to_run:
        known = offload.providers(cfg)
        if provider not in known:
            out(f"[faraday] unknown provider {provider!r}")
            return 1

        cand = next((c for c in candidates(cfg) if c.name == provider), None)
        locked = cand.locked_down if cand else False

        # First approval.
        out(QUESTION)
        out(f"Send this to {provider}? [y/N]")
        first = answer()
        if first != "y":
            out("[faraday] declined — nothing sent")
            continue

        # Second approval for unlocked providers.
        if not locked:
            out(f"[warning] {provider} cannot be locked down ({cand.reason if cand else 'unknown'})")
            out("Send anyway? [y/N]")
            second = answer()
            if second != "y":
                out("[faraday] declined — nothing sent")
                continue

        # Interview.
        try:
            reply = interview(cfg, provider, approved=True, extra_approved=not locked, runner=runner)
        except ConsentError as exc:
            out(f"[faraday] {exc}")
            continue
        except RuntimeError as exc:
            out(f"[faraday] interview failed: {exc}")
            continue

        # Clean.
        result = clean_reply(reply, provider)

        # Show removed lines.
        if result.removed:
            out(f"\nRemoved {len(result.removed)} line(s):")
            for line, reason in result.removed:
                out(f"  [removed: {reason}] {line}")

        # Show candidates and ask which to keep.
        if not result.facts:
            out("[faraday] no facts to save from this reply")
            continue

        out("\nCandidates:")
        for i, fact in enumerate(result.facts, 1):
            out(f"  {i}. [{fact.category}] {fact.text}")
        out("Which to keep? (all/none/1,2,3 or press Enter for none)")
        choice = answer()

        chosen: list[int] = []
        if choice == "all":
            chosen = list(range(1, len(result.facts) + 1))
        elif choice == "none" or choice == "":
            chosen = []
        else:
            for part in choice.split(","):
                part = part.strip()
                if part.isdigit():
                    chosen.append(int(part))

        selected = [result.facts[i - 1] for i in chosen if 0 < i <= len(result.facts)]

        # Save.
        if selected:
            result_save = _save(selected, home=home, kb=kb)
            out(f"\nSaved {result_save['in_user_md']} fact(s) to USER.md ({result_save['overflow']} overflow)")
        else:
            out("[faraday] no facts selected — nothing saved")

    return 0


def should_offer(cfg: dict, *, home: Path) -> bool:
    """True when at least one configured provider is installed and the offer was not made yet."""
    if (home / "learn_offered").exists():
        return False
    try:
        providers = list(offload.providers(cfg).values())
    except Exception:  # noqa: BLE001 - a broken config is the doctor's finding, not a crash here
        return False
    return any(p.command and shutil.which(p.command[0]) for p in providers)


def mark_offered(home: Path) -> None:
    """Create the flag file so ``should_offer`` stops returning True."""
    (home / "learn_offered").touch()
