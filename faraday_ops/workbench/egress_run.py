"""Site limits for a networked command: which sites, one proxy per command, and what it connected to.

Off unless the owner sets `workbench.egress.enabled: true`. Then a command that asks for the network names its
sites, the owner sees them before saying yes, and the command has no other network. Sites the owner listed in
`workbench.egress.sites` need no naming. A proxy that cannot start means no network, never the open one.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import paths
from . import egress_keys, egress_rules
from .egress_proxy import EgressProxy

TOOLS = frozenset({"shell_run", "proc_start"})
MAX_SITES = 10  # one command may ask for
MAX_SHOWN = 20
LOG_BYTES = 5_000_000
_LOG_LOCK = threading.Lock()


def enabled(cfg: Mapping[str, Any] | None) -> bool:
    return config_mod.get(dict(cfg or {}), "workbench", "egress", "enabled", default=False) is True


@dataclass(frozen=True)
class Sites:
    """The sites one command may reach: the owner's own list, and the ones it asked for beyond it."""

    listed: tuple[str, ...] = ()
    new: tuple[str, ...] = ()
    keys: tuple[egress_keys.Key, ...] = ()

    def words(self) -> str:
        names = [*self.new, *self.listed]
        more = f" and {len(names) - MAX_SHOWN} more" if len(names) > MAX_SHOWN else ""
        using = f"; using {'; '.join(key.words() for key in self.keys)}" if self.keys else ""
        return ", ".join(names[:MAX_SHOWN]) + more + using


def _shown(rule: egress_rules.Rule) -> str:
    return rule.host if rule.port == 443 else f"{rule.host}:{rule.port}"


def sites(cfg: Mapping[str, Any] | None, args: Mapping[str, Any]) -> Sites:
    """What this command may reach. Raises ValueError, with words for the model, when it cannot be told."""
    listed = config_mod.get(dict(cfg or {}), "workbench", "egress", "sites", default=[]) or []
    if not isinstance(listed, list):
        raise ValueError("workbench.egress.sites must be a list, so no command gets the network")
    own = egress_rules.policy([str(text) for text in listed], owner=True).rules
    asked = args.get("sites")
    if asked is None:
        asked = []
    if not isinstance(asked, list) or not all(isinstance(text, str) for text in asked) or len(asked) > MAX_SITES:
        raise ValueError(f"sites must be a list of at most {MAX_SITES} site names, such as [\"pypi.org\"]")
    wanted = egress_rules.policy(asked).rules
    covered = egress_rules.Policy(rules=own)
    with_key = egress_keys.parse(config_mod.get(dict(cfg or {}), "workbench", "egress", "keys", default=None))
    # A key is lent only when the command names its site, and the owner is asked each time: it is never "listed".
    keys = tuple(with_key[rule.host] for rule in wanted if rule.port == 443 and rule.host in with_key)
    lent = {key.host for key in keys}
    new = tuple(
        _shown(rule) for rule in wanted
        if (rule.port == 443 and rule.host in lent) or not covered.allows(rule.host, rule.port)[0]
    )
    if not own and not new:
        raise ValueError(
            'name the sites this command needs, for example sites=["pypi.org", "files.pythonhosted.org"]; '
            "it can reach no others"
        )
    return Sites(tuple(_shown(rule) for rule in own), new, keys)


def keyed_sites(cfg: Mapping[str, Any] | None) -> list[str]:
    """The sites that get a key, for the model's description of `sites`; none when they cannot be read."""
    try:
        return sorted(egress_keys.parse(config_mod.get(dict(cfg or {}), "workbench", "egress", "keys", default=None)))
    except ValueError:
        return []


def for_call(cfg: Mapping[str, Any] | None, name: str, args: Mapping[str, Any]) -> Sites | None:
    """The sites of a networked command, or None when site limits are off or it asks for no network."""
    if name not in TOOLS or not bool(args.get("network")) or not enabled(cfg):
        return None
    return sites(cfg, args)


def _record(entry: dict[str, Any]) -> None:
    """One line per connection: site, port, decision, sizes. Never what was sent or received."""
    with _LOG_LOCK, contextlib.suppress(OSError):
        path = paths.home() / "logs" / "egress.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_BYTES:
            path.replace(path.with_suffix(".jsonl.1"))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": datetime.now(UTC).isoformat(), **entry}) + "\n")


@dataclass
class Open:
    """A started proxy for one command."""

    proxy: EgressProxy
    folder: Path
    seen: list[dict[str, Any]] = field(default_factory=list)
    _closed: bool = False

    @property
    def socket(self) -> Path:
        return self.folder / "p" / "proxy.sock"

    def close(self) -> None:
        if self._closed:
            self.proxy.stop()  # another thread may still be closing it: wait for that
            return
        self._closed = True
        self.proxy.stop()
        with contextlib.suppress(OSError):
            self.folder.rmdir()

    def note(self) -> str:
        """What it connected to and what was refused, for the model and the owner."""
        went = dict.fromkeys(e["host"] for e in self.seen if e["decision"] == "allow")
        kept = dict.fromkeys(
            f"{e['host'] or 'a request'} ({e['reason']})" for e in self.seen if e["decision"] != "allow"
        )
        parts = []
        if went:
            parts.append("reached " + ", ".join(list(went)[:MAX_SHOWN]))
        if kept:
            parts.append(
                "refused " + "; ".join(list(kept)[:MAX_SHOWN])
                + ". Only the named sites are reachable: ask again with sites naming what is missing"
            )
        # A name or reason comes from the command: it must not end the note early or start a line of its own.
        said = re.sub(r"[\[\]\x00-\x1f\x7f]", " ", ". ".join(parts))[:2000]
        return f"\n[network: {said}]" if parts else ""


def start(found: Sites, run_id: str, cfg: Mapping[str, Any] | None = None) -> Open:
    """One proxy with a private socket. Raises ValueError when it cannot be started."""
    keys: dict[str, egress_keys.Key] = {}
    if found.keys:
        from .. import offload

        keys = egress_keys.loaded(found.keys, offload.read_secrets(dict(cfg or {})))
    policy = egress_rules.policy([*found.listed, *found.new], owner=True, limit=100)
    try:
        folder = Path(tempfile.mkdtemp(prefix="faraday-eg-"))
    except OSError as exc:
        raise ValueError(f"the network proxy could not be started, so there is no network: {exc}") from exc
    seen: list[dict[str, Any]] = []

    def log(entry: dict[str, Any]) -> None:
        if len(seen) < 200:
            seen.append(entry)
        _record(entry)

    proxy = EgressProxy(run_id or "run", policy, folder / "p", log=log, **({"keys": keys} if keys else {}))
    made = Open(proxy, folder, seen)
    try:
        proxy.start()
    except (OSError, ValueError, RuntimeError) as exc:
        made.close()
        raise ValueError(f"the network proxy could not be started, so there is no network: {exc}") from exc
    return made


@contextlib.contextmanager
def during(
    found: Sites | None, run_id: str, cfg: Mapping[str, Any] | None = None
) -> Iterator[Open | None]:
    if found is None:
        yield None
        return
    made = start(found, run_id, cfg)
    try:
        yield made
    finally:
        made.close()
