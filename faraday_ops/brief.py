"""The brief Faraday would give a human.

Two audiences, one source of truth. SOUL.md is explicit that raw
infrastructure problems never reach the companion persona, so the persona decides
what is *safe to say*, not just what tone to use.

Extra context lives in an optional pack module.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from .persona_names import canonical_persona
from .health import Finding, Severity, worst

NEBULA = "nebula"
SPARKY = "sparky"

GREETING = {NEBULA: "Faraday — morning status", SPARKY: "Sparky — good morning!"}


def _plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count} {word if count == 1 else (many or word + 's')}"


def build_brief(
    *,
    persona: str = NEBULA,
    findings: Iterable[Finding] = (),
    sections: Sequence[str] = (),
) -> str:
    """A short message, safe for the persona it is addressed to.

    Core only: greeting, findings, and a generic quiet line.  Extra lines are
    supplied via *sections* (used by the optional pack).
    """
    persona = canonical_persona(persona)
    findings_list = list(findings)
    lines = [GREETING.get(persona, GREETING[NEBULA])]

    if persona == SPARKY:
        # Companion gets a generic quiet line when there is nothing to report.
        if not findings_list:
            lines.append("Everything looks fine.")
        return "\n".join(lines)

    # Nebula: the full operational picture, including what is broken.
    critical = [f for f in findings_list if f.severity is Severity.CRITICAL]
    warnings = [f for f in findings_list if f.severity is Severity.WARN]
    if not critical and not warnings:
        lines.append(f"All {_plural(len(findings_list), 'check')} passing.")
    else:
        for finding in critical:
            lines.append(f"CRITICAL {finding.check}: {finding.detail}")
        for finding in warnings:
            lines.append(f"WARN {finding.check}: {finding.detail}")

    overall = worst([f.severity for f in findings_list]) if findings_list else Severity.OK
    lines.append(f"Overall: {overall.value}.")

    # Append any extra sections from the optional pack.
    lines.extend(sections)
    return "\n".join(lines)
