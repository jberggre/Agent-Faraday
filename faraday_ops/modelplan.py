"""Which local models fit this machine, and what needs a hosted model instead.

The fit rule is arithmetic and says so: weights + context memory + 1 GB overhead
must stay within 90% of GPU memory. Only mixture-of-experts models are allowed to
spill into RAM (dense ones slow to a crawl), and only when free RAM covers the
spill. An entry measured on a card this size overrides the arithmetic, and every
entry is labelled `measured` or `claimed` so an estimate never reads as a result.
Nothing here downloads anything.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .hardware import Hardware

SHIPPED = Path(__file__).resolve().parent.parent / "config" / "model_catalog.yaml"
USER = Path("~/.faraday/model_catalog.yaml").expanduser()
OVERHEAD_GB = 1.0
GPU_SHARE = 0.90  # of VRAM
OS_RESERVE_GB = 6.0
SPILL_RAM_SHARE = 0.60  # of the free RAM
CPU_RAM_SHARE = 0.60  # of total RAM, with no GPU
GPU_PCT_FOR_GPU = 80  # a measured model at least this much on the GPU counts as "gpu"
LEVEL_RANK = {"gpu": 0, "offload": 1, "cpu": 2}
# The shortest context a role is useful at. An agent that must hold files and tool
# output in context is poor below 16k, so a model that only fits below that is not
# recommended for the role, however well it loads.
ROLE_MIN_CONTEXT = {"worker": 16384, "reasoner": 8192, "router": 4096, "vision": 4096, "embedder": 2048}
CONTEXT_LADDER = (32768, 16384, 8192, 4096)


@dataclass(frozen=True)
class Entry:
    id: str
    roles: dict[str, int]
    weights_gb: float
    context_gb_32k: float
    moe: bool
    tools: bool
    vision: bool
    license: str
    measured_fit: dict[str, Any] | None
    evidence: dict[str, Any]


@dataclass(frozen=True)
class Catalog:
    models: list[Entry]
    roles: dict[str, str]
    hosted: dict[str, list[dict[str, str]]]
    updated: str


@dataclass(frozen=True)
class Fit:
    level: str  # gpu | offload | cpu | no
    need_gb: float
    offload_pct: int
    reason: str
    context: int = 0  # the context this fit was computed for


@dataclass(frozen=True)
class Pick:
    entry: Entry
    fit: Fit


@dataclass
class Plan:
    hardware: Hardware
    context: int
    picks: dict[str, Pick | None]
    stretch: dict[str, Pick] = field(default_factory=dict)
    hosted: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    roles: dict[str, str] = field(default_factory=dict)


def _entry(raw: dict[str, Any]) -> Entry:
    return Entry(
        id=str(raw["id"]), roles={str(k): int(v) for k, v in raw["roles"].items()},
        weights_gb=float(raw["weights_gb"]), context_gb_32k=float(raw.get("context_gb_32k", 0)),
        moe=bool(raw.get("moe")), tools=bool(raw.get("tools")), vision=bool(raw.get("vision")),
        license=str(raw.get("license", "")), measured_fit=raw.get("measured_fit"), evidence=dict(raw["evidence"]),
    )


def load_catalog(path: Path | None = None, user_path: Path | None = None) -> Catalog:
    base = yaml.safe_load((path or SHIPPED).read_text(encoding="utf-8"))
    models = {str(m["id"]): m for m in base["models"]}
    extra = user_path if user_path is not None else USER
    if extra.is_file():
        for m in (yaml.safe_load(extra.read_text(encoding="utf-8")) or {}).get("models") or []:
            models[str(m["id"])] = m  # the owner's entry replaces a shipped one
    return Catalog(
        models=[_entry(m) for m in models.values()], roles=dict(base["roles"]),
        hosted=dict(base.get("hosted") or {}), updated=str(base.get("updated", "")),
    )


def fit(entry: Entry, hw: Hardware, context: int = 32768) -> Fit:
    result = _fit(entry, hw, context)
    return Fit(result.level, result.need_gb, result.offload_pct, result.reason, context)


def _fit(entry: Entry, hw: Hardware, context: int) -> Fit:
    need = entry.weights_gb + entry.context_gb_32k * (context / 32768) + OVERHEAD_GB
    if hw.disk_free_gb < entry.weights_gb * 1.2:
        return Fit("no", need, 0, f"needs {entry.weights_gb:g} GB of disk to download; {hw.disk_free_gb} GB free")
    measured = entry.measured_fit
    if measured and hw.best_gpu_mb >= measured["card_vram_mb"] * 0.97 and context <= measured["context"]:
        pct = int(measured["gpu_pct"])
        level = "gpu" if pct >= GPU_PCT_FOR_GPU else "offload"
        return Fit(level, need, 100 - pct, f"measured on a {round(measured['card_vram_mb'] / 1024)} GB card: {pct}% on the GPU at {measured['context']} tokens")
    vram = hw.best_gpu_mb / 1024
    ram = hw.ram_mb / 1024
    if vram > 0:
        if need <= GPU_SHARE * vram:
            return Fit("gpu", need, 0, f"about {need:.1f} GB of {vram:.1f} GB (estimate)")
        if entry.moe:
            spill = need - GPU_SHARE * vram
            if spill <= SPILL_RAM_SHARE * max(0.0, ram - OS_RESERVE_GB):
                return Fit("offload", need, round(100 * spill / need), f"about {spill:.1f} GB spills to RAM, slower (estimate)")
            return Fit("no", need, 0, f"needs about {need:.1f} GB; {vram:.1f} GB of VRAM and the free RAM cannot hold it")
        return Fit("no", need, 0, f"needs about {need:.1f} GB; a dense model would not fit {vram:.1f} GB of VRAM")
    if need <= CPU_RAM_SHARE * ram:
        return Fit("cpu", need, 100, f"no GPU: runs on the CPU from {ram:.0f} GB of RAM, slowly (estimate)")
    return Fit("no", need, 0, f"needs about {need:.1f} GB and there is no GPU; {ram:.0f} GB of RAM is not enough")


def recommend(hw: Hardware, catalog: Catalog, context: int = 32768) -> Plan:
    plan = Plan(hw, context, {}, hosted=dict(catalog.hosted), roles=dict(catalog.roles))
    for role in catalog.roles:
        floor = ROLE_MIN_CONTEXT.get(role, 4096)
        ladder = [c for c in CONTEXT_LADDER if floor <= c <= context] or [context]
        scored = []
        for m in catalog.models:
            if role not in m.roles:
                continue
            # The longest context on the ladder at which this model still fits.
            chosen = next((f for f in (fit(m, hw, c) for c in ladder) if f.level != "no"), fit(m, hw, ladder[-1]))
            scored.append(Pick(m, chosen))
        usable = [p for p in scored if p.fit.level != "no"]
        usable.sort(key=lambda p: (LEVEL_RANK[p.fit.level], -p.entry.roles[role]))
        pick = usable[0] if usable else None
        plan.picks[role] = pick
        if pick is not None:
            better = [p for p in usable if LEVEL_RANK[p.fit.level] > LEVEL_RANK[pick.fit.level] and p.entry.roles[role] > pick.entry.roles[role]]
            if better:
                plan.stretch[role] = max(better, key=lambda p: p.entry.roles[role])
    return plan


def _gb(mb: int) -> str:
    return f"{mb / 1024:.1f} GB"


def render(plan: Plan) -> str:
    hw = plan.hardware
    gpu = "; ".join(f"{g.name} {_gb(g.vram_mb)}{' (unified memory)' if g.kind == 'unified' else ''}" for g in hw.gpus) or "no GPU found"
    lines = [
        f"Faraday found: {hw.os} {hw.arch} · {hw.cpu or 'unknown CPU'} ({hw.cores} threads) · {_gb(hw.ram_mb)} RAM · {gpu} · {hw.disk_free_gb} GB free · Ollama {hw.ollama}",
        f"Fit is estimated for a {plan.context}-token context. `measured` means it was run on a card this size; `claimed` means it was not: verify with `faraday probe`.",
        "",
    ]
    needs: list[str] = []
    for role, desc in plan.roles.items():
        pick = plan.picks.get(role)
        lines.append(f"{role} — {desc}")
        if pick is None:
            lines.append("  no local model fits this role on this machine")
            needs.append(role)
        else:
            e, f = pick.entry, pick.fit
            lines.append(f"  recommended: {e.id}  [{e.evidence['status']}]  fit: {f.level} at {f.context} tokens of context  ({f.reason})")
            lines.append(f"  download: {e.weights_gb:g} GB   ollama pull {e.id}")
        stretch = plan.stretch.get(role)
        if stretch:
            lines.append(f"  stretch (stronger, slower, spills to RAM): {stretch.entry.id} [{stretch.entry.evidence['status']}]  ollama pull {stretch.entry.id}")
        lines.append("")
    for role in needs:
        lines.append(f"Needs a login or API for {role}:")
        for option in plan.hosted.get(role, []):
            lines.append(f"  - {option['provider']}: {option['needs']}  (then `{option['setup']}`)")
        lines.append("")
    upgrades = [r for r in ("worker", "reasoner") if plan.picks.get(r) is not None and plan.hosted.get(r)]
    if upgrades:
        lines.append("For judgment-heavy work (reviews, planning) a hosted model is stronger than any local one that fits; options:")
        for option in plan.hosted["worker"]:
            lines.append(f"  - {option['provider']}: {option['needs']}")
        lines.append("")
    lines.append("Nothing was downloaded and nothing left this machine. Run a pull command only if you agree to the download size.")
    return "\n".join(lines)


def as_dict(plan: Plan, catalog_updated: str = "") -> dict[str, Any]:
    """The plan as plain data, for `--json`."""
    hw = plan.hardware

    def pick(p: Pick | None) -> dict[str, Any] | None:
        if p is None:
            return None
        return {
            "id": p.entry.id, "level": p.fit.level, "context": p.fit.context, "reason": p.fit.reason,
            "offload_pct": p.fit.offload_pct, "weights_gb": p.entry.weights_gb, "evidence": p.entry.evidence["status"],
            "evidence_note": p.entry.evidence["note"], "license": p.entry.license, "pull": f"ollama pull {p.entry.id}",
        }

    return {
        "hardware": {
            "os": hw.os, "arch": hw.arch, "cpu": hw.cpu, "cores": hw.cores, "ram_mb": hw.ram_mb,
            "disk_free_gb": hw.disk_free_gb, "ollama": hw.ollama,
            "gpus": [{"name": g.name, "vendor": g.vendor, "vram_mb": g.vram_mb, "kind": g.kind} for g in hw.gpus],
        },
        "context": plan.context,
        "picks": {role: pick(p) for role, p in plan.picks.items()},
        "stretch": {role: pick(p) for role, p in plan.stretch.items()},
        "hosted": plan.hosted,
        "catalog_updated": catalog_updated,
    }


def render_catalog(catalog: Catalog) -> str:
    lines = [f"Model catalog (updated {catalog.updated}); `measured` entries were run, `claimed` were not:", ""]
    for m in sorted(catalog.models, key=lambda m: (-max(m.roles.values()), m.id)):
        roles = ", ".join(f"{r} {q}" for r, q in sorted(m.roles.items(), key=lambda kv: -kv[1]))
        lines.append(f"{m.id:24} {m.weights_gb:>5g} GB  [{m.evidence['status']}]  {roles}")
        lines.append(f"{'':24} {m.evidence['note']}")
    return "\n".join(lines)
