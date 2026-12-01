"""Read-only CalDAV queries with bounded XML parsing."""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime, timedelta
import re
from typing import Any
import xml.etree.ElementTree as ET

from . import ics, oauth, store
from .google import _clean, _local_date

_QUERY = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
 <d:prop><d:getetag/><c:calendar-data/></d:prop>
 <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="{kind}">{window}</c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""
MAX_XML = 2 * 1024 * 1024
MAX_TASKS = 5000


def parse_response(body: bytes) -> list[tuple[str, str]]:
    declarations = body.replace(b"\x00", b"")
    if len(body) > MAX_XML or re.search(rb"<!\s*(DOCTYPE|ENTITY)", declarations, re.I):
        raise oauth.NetworkError("CalDAV XML was rejected.")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise oauth.NetworkError("CalDAV returned unreadable data.") from None
    values = []
    for response in root.iter():
        if response.tag.endswith("}response"):
            href = next((child.text or "" for child in response.iter() if child.tag.endswith("}href")), "")
            data = next((child.text or "" for child in response.iter() if child.tag.endswith("}calendar-data")), "")
            status = next((child.text or "" for child in response.iter() if child.tag.endswith("}status")), "")
            if re.search(r"\s[45]\d\d(?:\s|$)", status):
                raise oauth.NetworkError("CalDAV denied access to a calendar resource.")
            if data:
                values.append((href, data))
    return values


def _report(secret: dict[str, Any], kind: str, now: datetime) -> list[str]:
    """One question per kind: a filter naming both matches nothing."""
    start = now.astimezone(UTC)
    window = (
        f'<c:time-range start="{start:%Y%m%dT%H%M%SZ}" end="{start + timedelta(days=7):%Y%m%dT%H%M%SZ}"/>'
        if kind == "VEVENT"
        else ""
    )
    status, _, body = oauth.request(
        str(secret["url"]),
        method="REPORT",
        headers={
            "Content-Type": "application/xml; charset=utf-8",
            "Depth": "1",
            "Authorization": _authorization(secret),
        },
        body=_QUERY.format(kind=kind, window=window).encode(),
        allow_local=bool(secret.get("allow_local")),
    )
    if status not in (200, 207):
        raise oauth.NetworkError(f"CalDAV returned HTTP {status}.")
    return [data for _, data in parse_response(body)]


def brief_account(account: dict[str, Any], now: datetime) -> dict[str, Any]:
    from .imap import validate_credential

    secret = store.get_secret(account["id"])
    validate_credential(str(secret.get("user", "")))
    validate_credential(str(secret.get("password", "")))
    out: dict[str, Any] = {
        part: {"ok": True, "items": [], "error": ""} for part in ("calendar", "tasks", "mail")
    }
    unread: list[dict[str, str]] = []
    try:
        for data in _report(secret, "VEVENT", now):
            try:
                parsed = ics.parse_ics(data, now=now)
            except ics.IcsError:
                unread.append({"title": "An event"})
                continue
            out["calendar"]["items"].extend(parsed["items"])
            unread.extend(parsed["not_understood"])
    except oauth.NetworkError as exc:
        out["calendar"] = {"ok": False, "items": [], "error": str(exc)}
    try:
        for data in _report(secret, "VTODO", now):
            out["tasks"]["items"].extend(_parse_todos(data, now))
    except oauth.NetworkError as exc:
        out["tasks"] = {"ok": False, "items": [], "error": str(exc)}
    out["tasks"]["items"] = out["tasks"]["items"][:20]
    return {"ok": all(out[p]["ok"] for p in out), **out, "not_understood": unread[: ics.MAX_NOTES]}


def _authorization(secret: dict[str, Any]) -> str:
    raw = f"{secret.get('user', '')}:{secret.get('password', '')}".encode()
    return "Basic " + base64.b64encode(raw).decode("ascii")


def probe(url: str, user: str, password: str, *, allow_local: bool = False) -> None:
    from .imap import validate_credential

    validate_credential(user)
    validate_credential(password)
    secret = {"url": url, "user": user, "password": password, "allow_local": allow_local}
    for kind in ("VEVENT", "VTODO"):
        _report(secret, kind, datetime.now().astimezone())


def _parse_todos(source: str, now: datetime) -> list[dict[str, Any]]:
    result = []
    text = "\n".join(ics._unfold_lines(source))
    # A reminder inside a task has its own title.
    text = re.sub(r"BEGIN:VALARM.*?END:VALARM\n?", "", text, flags=re.S | re.I)
    blocks = re.findall(r"BEGIN:VTODO(.*?)END:VTODO", text, re.S | re.I)
    if len(blocks) > MAX_TASKS:
        raise oauth.NetworkError("CalDAV task count exceeded the item limit.")
    for block in blocks:
        fields = {}
        for line in block.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.split(";", 1)[0].upper()] = value
        if fields.get("STATUS", "").upper() in {"COMPLETED", "CANCELLED"} or "COMPLETED" in fields:
            continue
        due_raw = fields.get("DUE", "")
        date_part = due_raw[:8]
        if re.fullmatch(r"\d{8}", date_part):
            due = f"{date_part[:4]}-{date_part[4:6]}-{date_part[6:8]}"
        else:
            due = due_raw[:10]
        try:
            if due:
                date.fromisoformat(due)
        except ValueError:
            due = ""
        result.append({
            "title": _clean(ics._unescape(fields.get("SUMMARY", "")), 200),
            "due": due if re.fullmatch(r"\d{4}-\d{2}-\d{2}", due) else "",
            "overdue": bool(due and due < _local_date(now).isoformat()),
        })
    return result
