"""Calendar text (RFC 5545), read with strict limits.

One event this cannot read is listed as not understood; it never hides the others, and it is
never dropped without a word. Only the coming week is expanded, so an event that began decades
ago costs no more than a new one.
"""

from __future__ import annotations

import calendar as month_tables
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import oauth, store
from .google import _clean

MAX_BYTES = 2 * 1024 * 1024
MAX_EVENTS = 5000
MAX_STEPS = 200_000  # days walked for counted rules, in one calendar
MAX_LINE = 16_384
MAX_LENGTH = timedelta(days=366)
WINDOW = timedelta(days=7)
MAX_NOTES = 50
_DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_RULE_PARTS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTHDAY", "BYMONTH", "WKST"}
# The names Outlook writes, for the zones most people are in.
_WINDOWS_ZONES = {
    "Pacific Standard Time": "America/Los_Angeles", "US Mountain Standard Time": "Etc/GMT+7",
    "Mountain Standard Time": "America/Denver", "Central Standard Time": "America/Chicago",
    "Eastern Standard Time": "America/New_York", "US Eastern Standard Time": "America/Indiana/Indianapolis",
    "Atlantic Standard Time": "America/Halifax", "Newfoundland Standard Time": "America/St_Johns",
    "Alaskan Standard Time": "America/Anchorage", "Hawaiian Standard Time": "Pacific/Honolulu",
    "Central Standard Time (Mexico)": "America/Mexico_City", "E. South America Standard Time": "America/Sao_Paulo",
    "Argentina Standard Time": "America/Argentina/Buenos_Aires", "SA Pacific Standard Time": "America/Bogota",
    "UTC": "UTC", "GMT Standard Time": "Europe/London", "Greenwich Standard Time": "Atlantic/Reykjavik",
    "W. Europe Standard Time": "Europe/Berlin", "Romance Standard Time": "Europe/Paris",
    "Central Europe Standard Time": "Europe/Budapest", "Central European Standard Time": "Europe/Warsaw",
    "E. Europe Standard Time": "Europe/Chisinau", "FLE Standard Time": "Europe/Kyiv",
    "GTB Standard Time": "Europe/Bucharest", "Russian Standard Time": "Europe/Moscow",
    "Turkey Standard Time": "Europe/Istanbul", "Israel Standard Time": "Asia/Jerusalem",
    "South Africa Standard Time": "Africa/Johannesburg", "Arab Standard Time": "Asia/Riyadh",
    "Arabian Standard Time": "Asia/Dubai", "India Standard Time": "Asia/Kolkata",
    "SE Asia Standard Time": "Asia/Bangkok", "Singapore Standard Time": "Asia/Singapore",
    "China Standard Time": "Asia/Shanghai", "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul", "AUS Eastern Standard Time": "Australia/Sydney",
    "E. Australia Standard Time": "Australia/Brisbane", "W. Australia Standard Time": "Australia/Perth",
    "New Zealand Standard Time": "Pacific/Auckland",
}


class IcsError(ValueError):
    """A safe calendar parsing error."""


def _unescape(value: str) -> str:
    return re.sub(r"\\([\\,;nN])", lambda m: " " if m[1].lower() == "n" else m[1], value)


def _unfold_lines(text: str) -> list[str]:
    unfolded: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return [line for line in unfolded if line.strip()]


Properties = dict[str, list[tuple[dict[str, str], str]]]


def _properties(block: list[str]) -> Properties:
    """The event's own lines. An alarm inside it has a title and a length of its own."""
    result: Properties = {}
    depth = 0
    for line in block:
        upper = line.upper()
        if upper.startswith("BEGIN:"):
            depth += 1
        elif upper.startswith("END:"):
            depth -= 1
        elif depth == 0 and len(line) <= MAX_LINE:
            # A colon inside a quoted parameter does not end the name.
            match = re.match(r'((?:[^":]|"[^"]*")*):(.*)', line, re.S)
            if match:
                name, *segments = re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', match[1])
                params = {k.upper(): v.strip('"') for k, _, v in (s.partition("=") for s in segments)}
                result.setdefault(name.upper(), []).append((params, match[2]))
    return result


def _zone(name: str) -> tzinfo:
    known = _WINDOWS_ZONES.get(name, name)
    for candidate in (known, "/".join(known.strip("/").split("/")[-2:])):
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            continue
    raise IcsError("unknown timezone")


def _when(value: str, params: dict[str, str], local: tzinfo) -> tuple[datetime, bool]:
    """(moment, is it a whole day). A day, and a time with no zone, are the owner's own."""
    if re.fullmatch(r"\d{8}", value):
        day = datetime.strptime(value, "%Y%m%d")
        return day.replace(tzinfo=local), True
    moment = datetime.strptime(value.removesuffix("Z"), "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return moment.replace(tzinfo=UTC), False
    return moment.replace(tzinfo=_zone(params["TZID"]) if params.get("TZID") else local), False


def _length(value: str) -> timedelta:
    match = re.fullmatch(r"\+?P(?:(\d{1,3})W)?(?:(\d{1,4})D)?(?:T(?:(\d{1,4})H)?(?:(\d{1,5})M)?(?:(\d{1,6})S)?)?", value)
    if not match or not any(match.groups()):
        raise IcsError("unreadable length")
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)


def _numbers(value: str, low: int, high: int) -> set[int]:
    found = {int(part) for part in value.split(",")}
    if not all(low <= abs(n) <= high for n in found):
        raise IcsError("unreadable rule")
    return found


def _rule(value: str, local: tzinfo) -> dict[str, Any]:
    fields = dict(part.upper().split("=", 1) for part in value.strip(";").split(";"))
    freq = fields.get("FREQ")
    if set(fields) - _RULE_PARTS or freq not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        raise IcsError("unsupported rule")
    byday = []
    for part in fields["BYDAY"].split(",") if "BYDAY" in fields else []:
        match = re.fullmatch(r"([+-]?[1-5])?(MO|TU|WE|TH|FR|SA|SU)", part)
        if not match:
            raise IcsError("unsupported rule")
        byday.append((int(match[1]) if match[1] else None, _DAYS[match[2]]))
    if any(n for n, _ in byday) and freq in {"DAILY", "WEEKLY"}:
        raise IcsError("unsupported rule")
    if freq == "YEARLY" and byday and "BYMONTH" not in fields:
        raise IcsError("unsupported rule")
    interval, count = int(fields.get("INTERVAL", 1)), int(fields["COUNT"]) if "COUNT" in fields else None
    if not 1 <= interval <= 10_000 or (count is not None and not 1 <= count <= 100_000):
        raise IcsError("unsupported rule")
    until = None
    if "UNTIL" in fields:
        until, whole = _when(fields["UNTIL"], {}, local)
        if whole:
            until += timedelta(days=1, microseconds=-1)
    return {
        "freq": freq, "interval": interval, "count": count, "until": until, "byday": byday,
        "bymonthday": _numbers(fields["BYMONTHDAY"], 1, 31) if "BYMONTHDAY" in fields else set(),
        "bymonth": _numbers(fields["BYMONTH"], 1, 12) if "BYMONTH" in fields else set(),
        "wkst": _DAYS[fields.get("WKST", "MO")],
    }


def _falls_on(day: date, first: date, rule: dict[str, Any]) -> bool:
    freq, interval, byday = rule["freq"], rule["interval"], rule["byday"]
    if rule["bymonth"] and day.month not in rule["bymonth"]:
        return False
    length = month_tables.monthrange(day.year, day.month)[1]
    if rule["bymonthday"] and not {day.day, day.day - length - 1} & rule["bymonthday"]:
        return False
    if byday:
        from_start, from_end = (day.day - 1) // 7 + 1, -((length - day.day) // 7 + 1)
        if not any(w == day.weekday() and n in (None, from_start, from_end) for n, w in byday):
            return False
    if freq == "DAILY":
        return (day - first).days % interval == 0
    if freq == "WEEKLY":
        week = first - timedelta(days=(first.weekday() - rule["wkst"]) % 7)
        return (day - week).days // 7 % interval == 0 and bool(byday or day.weekday() == first.weekday())
    if freq == "MONTHLY":
        months = (day.year - first.year) * 12 + day.month - first.month
        return months % interval == 0 and bool(byday or rule["bymonthday"] or day.day == first.day)
    if (day.year - first.year) % interval:
        return False
    if not rule["bymonth"] and not rule["bymonthday"] and not byday:
        return (day.month, day.day) == (first.month, first.day)
    return (bool(rule["bymonth"]) or day.month == first.month) and bool(
        byday or rule["bymonthday"] or day.day == first.day
    )


def _occurrences(
    start: datetime, rule: dict[str, Any] | None, low: datetime, high: datetime, budget: list[int]
) -> Iterator[datetime]:
    if rule is None:
        yield start
        return
    first = start.date()
    # A counted rule has to be counted from its first day; any other can begin at the window.
    day = first if rule["count"] else max(first, low.astimezone(start.tzinfo).date() - timedelta(days=1))
    last = high.astimezone(start.tzinfo).date() + timedelta(days=1)
    seen = 0
    while day <= last:
        budget[0] -= 1
        if budget[0] < 0:
            raise IcsError("too many days to count")
        if day == first or _falls_on(day, first, rule):
            seen += 1
            moment = datetime.combine(day, start.timetz())
            if (rule["until"] and moment > rule["until"]) or (rule["count"] and seen > rule["count"]):
                return
            yield moment
        day += timedelta(days=1)


def _event(props: Properties, local: tzinfo) -> dict[str, Any]:
    params, value = props["DTSTART"][0]
    start, whole = _when(value, params, local)
    if "DTEND" in props:
        end = _when(props["DTEND"][0][1], props["DTEND"][0][0], local)[0]
        length = (end.replace(tzinfo=None) - start.replace(tzinfo=None)) if whole else end - start
    elif "DURATION" in props:
        length = _length(props["DURATION"][0][1])
    else:
        length = timedelta(days=1) if whole else timedelta()
    if not timedelta() <= length <= MAX_LENGTH:
        raise IcsError("unreadable length")
    text = lambda name: _clean(_unescape(props.get(name, [({}, "")])[0][1]), 200)  # noqa: E731
    return {
        "start": start, "length": length, "all_day": whole, "title": text("SUMMARY"),
        "location": text("LOCATION"),
        "cancelled": props.get("STATUS", [({}, "")])[0][1].strip().upper() == "CANCELLED",
    }


def _item(event: dict[str, Any], start: datetime) -> dict[str, Any]:
    # Whole days are days, not hours: a clock change does not move them.
    end = (
        datetime.combine(start.date() + timedelta(days=event["length"].days), time(), start.tzinfo)
        if event["all_day"]
        else (start.astimezone(UTC) + event["length"]).astimezone(start.tzinfo)
    )
    show = (lambda m: m.date().isoformat()) if event["all_day"] else (lambda m: m.isoformat())
    return {
        "title": event["title"], "start": show(start), "end": show(end), "all_day": event["all_day"],
        "location": event["location"], "link": "", "_from": start, "_to": end,
    }


def _blocks(source: str | bytes) -> list[list[str]]:
    raw = source.encode("utf-8") if isinstance(source, str) else source
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise IcsError("Calendar exceeded the size limit.")
    try:
        lines = _unfold_lines(raw.decode("utf-8-sig"))
    except UnicodeError:
        raise IcsError("Calendar text is not UTF-8.") from None
    upper = [line.strip().upper() for line in lines]
    if (
        not upper
        or (upper[0], upper[-1]) != ("BEGIN:VCALENDAR", "END:VCALENDAR")
        or upper.count("BEGIN:VCALENDAR") != 1
        or upper.count("END:VCALENDAR") != 1
    ):
        raise IcsError("Calendar structure is invalid.")
    blocks: list[list[str]] = []
    active: list[str] | None = None
    for line, name in zip(lines, upper, strict=True):
        if name == "BEGIN:VEVENT":
            if active is not None:
                raise IcsError("Calendar event structure is invalid.")
            active = []
        elif name == "END:VEVENT":
            if active is None:
                raise IcsError("Calendar event structure is invalid.")
            blocks.append(active)
            active = None
        elif active is not None:
            active.append(line)
    if active is not None or len(blocks) > MAX_EVENTS:
        raise IcsError("Calendar exceeded the event limit.")
    return blocks


def parse_ics(source: str | bytes, *, now: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now().astimezone()
    local = moment.tzinfo or UTC
    low, high = moment, moment + WINDOW
    budget = [MAX_STEPS]
    notes: list[dict[str, str]] = []
    masters: list[tuple[str, dict[str, Any], Properties]] = []
    moved: dict[tuple[str, datetime], dict[str, Any]] = {}
    for index, block in enumerate(_blocks(source)):
        props = _properties(block)
        title = _clean(_unescape(props.get("SUMMARY", [({}, "")])[0][1]), 200) or "An event"
        uid = props.get("UID", [({}, f"event-{index}")])[0][1]
        try:
            event = _event(props, local)
            if "RECURRENCE-ID" in props:
                params, value = props["RECURRENCE-ID"][0]
                moved[(uid, _when(value, params, local)[0].astimezone(UTC))] = event
            else:
                masters.append((uid, event, props))
        except (KeyError, ValueError, OverflowError):
            notes.append({"title": title})
    items: list[dict[str, Any]] = []
    for uid, event, props in masters:
        if event["cancelled"]:
            continue
        try:
            rules = props.get("RRULE", [])
            if len(rules) > 1 or "RDATE" in props:
                raise IcsError("unsupported rule")
            rule = _rule(rules[0][1], local) if rules else None
            skipped = {
                _when(one, params, local)[0].astimezone(UTC)
                for params, value in props.get("EXDATE", [])
                for one in value.split(",")
            }
            found = [
                _item(event, start)
                for start in _occurrences(event["start"], rule, low - event["length"], high, budget)
                if start.astimezone(UTC) not in skipped and (uid, start.astimezone(UTC)) not in moved
            ]
        except (KeyError, ValueError, OverflowError):
            notes.append({"title": event["title"] or "An event"})
            continue
        items.extend(found)
    items.extend(_item(event, event["start"]) for event in moved.values() if not event["cancelled"])
    shown = [i for i in items if i["_from"] < high and (i["_to"] > low or i["_from"] == i["_to"] >= low)]
    shown.sort(key=lambda item: (item["_from"], item["title"]))
    for item in shown:
        del item["_from"], item["_to"]
    return {"ok": True, "items": shown[:MAX_EVENTS], "not_understood": notes[:MAX_NOTES], "error": ""}


def brief_account(account: dict[str, Any], now: datetime) -> dict[str, Any]:
    secret = store.get_secret(account["id"])
    url = secret.get("url")
    parsed = urlsplit(url) if isinstance(url, str) else None
    if parsed is None or parsed.scheme != "https" or not parsed.hostname:
        raise oauth.NetworkError("Calendar address must use HTTPS.")
    status, _, body = oauth.request(url, allow_local=bool(secret.get("allow_local")))
    if status < 200 or status >= 300:
        raise oauth.NetworkError(f"Calendar service returned HTTP {status}.")
    try:
        result = parse_ics(body, now=now)
    except IcsError as exc:
        raise oauth.NetworkError(str(exc)) from None
    return {
        "ok": True, "calendar": {"ok": True, "items": result["items"], "error": ""},
        "tasks": {"ok": True, "items": [], "error": ""},
        "mail": {"ok": True, "items": [], "error": ""},
        "not_understood": result["not_understood"],
    }
