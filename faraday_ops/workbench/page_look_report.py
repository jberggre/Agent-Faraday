"""Turn a headless-browser check into a short, plain-text report for a model."""
from __future__ import annotations

from typing import Any

MAX_PROBLEMS = 12
MAX_ITEM_TEXT = 100
MAX_PROBLEM_CHARS = 260


def _hidden_elements(items: Any) -> set[str]:
    return {
        str(item.get("el", ""))
        for item in (items or [])
        if isinstance(item, dict)
    }


def _item(item: dict[str, Any]) -> str:
    why = ", ".join(str(reason) for reason in (item.get("why") or []))
    return f"{item.get('el', '')} ({str(item.get('text', ''))[:MAX_ITEM_TEXT]})" + (f": {why}" if why else "")


def _problems_for_width(width: str, view: dict[str, Any]) -> list[str]:
    problems: list[str] = []

    after_scroll = view.get("hidden_after_scroll") or []
    at_load = view.get("hidden_at_load") or []
    after_scroll_els = _hidden_elements(after_scroll)

    for item in after_scroll:
        if not isinstance(item, dict):
            continue
        problems.append(f"{width} still hidden after scrolling: {_item(item)}")

    revealed = [
        item
        for item in at_load
        if isinstance(item, dict) and str(item.get("el", "")) not in after_scroll_els
    ]
    if revealed:
        # A fade-in on scroll hides dozens of items; one line each would bury the real problems.
        examples = "; ".join(_item(item) for item in revealed[:3])
        problems.append(
            f"{width} {len(revealed)} hidden at load, shown after scrolling (fine if a fade-in effect): {examples}"
        )

    overflow = view.get("overflow")
    if overflow:
        widest = ", ".join(
            f"{o.get('el', '')} {o.get('right', '?')}"
            for o in (overflow.get("offenders") or [])[:4]
            if isinstance(o, dict)
        )
        problems.append(
            f"{width} sideways overflow at {width}: page is {overflow.get('scroll_width', '?')} wide"
            + (f" (reaching furthest: {widest})" if widest else "")
        )

    for band in view.get("blank_bands") or []:
        if not isinstance(band, dict):
            continue
        problems.append(
            f"{width} blank band {band.get('from', '?')}-{band.get('to', '?')}px "
            "with no text or image"
        )

    for error in view.get("console") or []:
        problems.append(f"{width} console error: {error}")

    for failed in view.get("failed") or []:
        if not isinstance(failed, dict):
            continue
        problems.append(
            f"{width} failed load: {failed.get('url', '')} ({failed.get('why', '')})"
        )

    if view.get("no_viewport_meta"):
        problems.append(f"{width} missing viewport meta")

    return problems


def format_report(data: dict, limit: int = 6000) -> str:
    """Convert a headless-browser check result into a bounded plain-text report."""
    data = data or {}
    views = data.get("views") or {}
    screenshots = data.get("screenshots") or {}

    text_width = "1400" if "1400" in views else next(iter(views), "1400")
    text_view = views.get(text_width) or {}

    head = [
        f"page_look: {data.get('file', '')} (title: {data.get('title', '')})",
    ]
    problems: list[str] = []
    for width, view in views.items():
        if isinstance(view, dict):
            problems.extend(_problems_for_width(str(width), view))

    tail = ["problems:"]
    if problems:
        for problem in problems[:MAX_PROBLEMS]:
            tail.append(problem[:MAX_PROBLEM_CHARS])
        extra = len(problems) - MAX_PROBLEMS
        if extra > 0:
            tail.append(f"... and {extra} more")
    else:
        tail.append("no problems found (contrast on gradients or images is not measured)")
    paths = " ".join(str(path) for path in screenshots.values() if path)
    tail.append(f"screenshots saved for the owner: {paths}".rstrip())

    # The text is what gives way when the report is too long: the findings and the screenshot line stay.
    room = max(0, limit - len("\n".join([*head, *tail])) - len(f"visible text at {text_width} wide:\n") - 2)
    body: list[str] = []
    used = 0
    for text_line in text_view.get("text") or []:
        text_line = str(text_line)
        if used + len(text_line) + 1 > room:
            body.append("... (more text not shown)")
            break
        body.append(text_line)
        used += len(text_line) + 1
    lines = [*head, f"visible text at {text_width} wide:", *body, *tail]
    return "\n".join(lines)[:limit]
