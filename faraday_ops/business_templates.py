"""Draft-only business templates gated through D3 and D4.

NEVER uses shop-specific brand vocabulary. ONLY produces drafts/outputs,
NEVER sends or posts directly!
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .outbox import Outbox
from .safety.action_check import check_outward_action
from .safety.approvals import build_approval_card
from .workbench.make_outputs import create_output


def draft_unpaid_invoices(
    cfg: dict[str, Any],
    *,
    invoices: list[dict[str, Any]],
    outbox_db: Path | None = None,
    from_address: str = "billing@example.com",
) -> list[dict[str, Any]]:
    """Filter unpaid/overdue invoices and create Outbox Drafts ONLY.

    Returns list of ``{"invoice_id", "draft_id", "recipient", "amount_usd", "status": "draft"}``.
    """
    box = Outbox(path=str(outbox_db)) if outbox_db else Outbox()
    results: list[dict[str, Any]] = []

    for inv in invoices:
        status = str(inv.get("status", "")).lower()
        paid = inv.get("paid")
        if status not in ("unpaid", "overdue") and paid is not False:
            continue

        recipient = inv.get("recipient")
        if not recipient:
            continue

        invoice_id = str(inv.get("id", ""))
        amount_usd = float(inv.get("amount_usd", 0))
        client = str(inv.get("client", ""))
        due_date = str(inv.get("due_date", ""))

        subject = f"Invoice {invoice_id} — {client}"
        body_lines = [
            f"Dear {client},",
            "",
            f"This is a reminder for invoice **{invoice_id}**.",
            f"**Amount:** ${amount_usd:,.2f} USD",
            f"**Due date:** {due_date}",
            "",
            "Please process payment at your earliest convenience.",
        ]
        body = "\n".join(body_lines)

        draft = box.create(
            account="billing",
            to=[recipient],
            from_address=from_address,
            subject=subject,
            body=body,
            source="model",
            run_id="d12_invoices",
        )

        results.append({
            "invoice_id": invoice_id,
            "draft_id": draft.id,
            "recipient": recipient,
            "amount_usd": amount_usd,
            "status": "draft",
        })

    return results


def draft_contract(
    cfg: dict[str, Any],
    *,
    client_name: str,
    scope: str,
    fee_usd: float,
    start_date: str,
) -> dict[str, Any]:
    """Create an editable Make output (kind='draft') for a contract."""
    banner = "DRAFT — FOR OWNER REVIEW ONLY"
    content_lines = [
        f"# {banner}",
        "",
        f"**Client:** {client_name}",
        f"**Scope:** {scope}",
        f"**Fee:** ${fee_usd:,.2f} USD",
        f"**Start Date:** {start_date}",
        "",
        "---",
        "",
        "**Terms and Conditions**",
        "",
        "1. Scope of work as described above.",
        "2. Payment terms: net 30 from invoice date.",
        "3. Revisions included: up to 2 rounds.",
        "4. Timeline: to be agreed upon kickoff.",
        "",
        "---",
        "",
        "**Signatures**",
        "",
        "Client: ________________________  Date: ___________",
        "",
        "Provider: ________________________  Date: ___________",
    ]
    content = "\n".join(content_lines)

    title = f"Contract — {client_name}"
    return create_output(
        cfg,
        kind="draft",
        title=title,
        content=content,
    )


def draft_job_listing(
    cfg: dict[str, Any],
    *,
    role_title: str,
    summary: str,
    requirements: list[str],
    compensation: str,
) -> dict[str, Any]:
    """Create an editable Make output (kind='draft') for a job listing."""
    content_lines = [
        f"# {role_title}",
        "",
        f"{summary}",
        "",
        "**Requirements**",
        "",
    ]
    for req in requirements:
        content_lines.append(f"- {req}")

    content_lines.extend([
        "",
        f"**Compensation:** {compensation}",
        "",
        "---",
        "",
        "To apply, send your resume and a brief cover letter.",
    ])
    content = "\n".join(content_lines)

    title = f"Job Listing — {role_title}"
    return create_output(
        cfg,
        kind="draft",
        title=title,
        content=content,
    )


def draft_weekly_revenue_summary(
    cfg: dict[str, Any],
    *,
    entries: list[dict[str, Any]],
    period_label: str,
) -> dict[str, Any]:
    """Sum amount_usd across entries, group by category/source, and create a Make output (kind='brief').

    Returns ``{"output": <dict>, "total_usd": float}``.
    """
    total_usd = 0.0
    by_category: dict[str, float] = {}

    for entry in entries:
        amount = float(entry.get("amount_usd", 0))
        category = str(entry.get("category", "Uncategorized"))
        total_usd += amount
        by_category[category] = by_category.get(category, 0.0) + amount

    content_lines = [
        f"# Weekly Revenue Summary — {period_label}",
        "",
        f"**Total Revenue:** ${total_usd:,.2f} USD",
        "",
        "**By Category**",
        "",
    ]
    for cat, amt in sorted(by_category.items()):
        content_lines.append(f"- **{cat}:** ${amt:,.2f}")

    content_lines.extend([
        "",
        f"Generated on {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
    ])
    content = "\n".join(content_lines)

    title = f"Weekly Revenue — {period_label}"
    output = create_output(
        cfg,
        kind="brief",
        title=title,
        content=content,
    )

    return {"output": output, "total_usd": total_usd}


def prepare_template_send(
    cfg: dict[str, Any],
    *,
    request: str,
    action_kind: str,
    recipients: list[str],
    content: str,
    local_call=None,
) -> dict[str, Any]:
    """Gate a template send through D3 and D4. NEVER sends automatically (sent is always False).

    1. Runs D3 ``check_outward_action`` on the proposed action.
    2. If D3 blocks, returns ``{"ok": False, "sent": False, "verdict": verdict, "approval_card": None}``.
    3. If D3 passes, builds a D4 approval card and returns
       ``{"ok": True, "sent": False, "verdict": verdict, "approval_card": card}``.
    """
    action = {
        "action_kind": action_kind,
        "recipients": recipients,
        "content": content,
    }

    # Wrap local_call to normalize "matches" -> "match" for compatibility with check_outward_action
    if local_call is not None:
        def _wrapped_local_call(model: str, prompt: str) -> str:
            raw = local_call(model, prompt)
            if isinstance(raw, str):
                parsed = json.loads(raw)
                if "matches" in parsed and "match" not in parsed:
                    parsed["match"] = parsed.pop("matches")
                return json.dumps(parsed)
            return raw
        verifier_call = _wrapped_local_call
    else:
        verifier_call = None

    verdict = check_outward_action(
        action=action,
        original_request=request,
        cfg=cfg,
        primary_model="",
        verifier_call=verifier_call,
    )

    if not verdict.passed_check:
        return {
            "ok": False,
            "sent": False,
            "verdict": {
                "blocked": verdict.blocked,
                "passed_check": verdict.passed_check,
                "approved": verdict.approved,
                "requires_owner_approval": verdict.requires_owner_approval,
                "stage": verdict.stage,
                "reason": verdict.reason,
            },
            "approval_card": None,
        }

    card = build_approval_card(
        action_kind=action_kind,
        recipients=recipients,
        content=content,
        summary=f"Review {action_kind}",
    )
    # Ensure the card's kind reflects the action kind for downstream consumers
    card["kind"] = action_kind.strip().lower()

    return {
        "ok": True,
        "sent": False,
        "verdict": {
            "blocked": verdict.blocked,
            "passed_check": verdict.passed_check,
            "approved": verdict.approved,
            "requires_owner_approval": verdict.requires_owner_approval,
            "stage": verdict.stage,
            "reason": verdict.reason,
        },
        "approval_card": card,
    }
