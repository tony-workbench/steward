"""Checks on calendar invites (text/calendar parts), done in code.

The .ics text is read as data only: it is never given to the model, never
echoed back, and Steward never accepts or imports an invite. These checks only
decide whether the invite is consistent enough to trust, and if it is not,
which problems to tell the owner (and an allowlisted sender) about.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_EVENTS = 5

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], start=1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})

# Time zones an email body commonly names, mapped to an IANA zone.
BODY_ZONES = [
    (r"london time|uk time|\bgmt\b|\bbst\b|british time", "Europe/London"),
    (r"\bpacific\b|\bp[sd]?t\b", "America/Los_Angeles"),
    (r"\beastern\b|\be[sd]?t\b|new york time", "America/New_York"),
    (r"\bcentral time\b|\bc[sd]t\b", "America/Chicago"),
    (r"\bcet\b|\bcest\b|paris time|berlin time", "Europe/Paris"),
    (r"\butc\b", "UTC"),
]

_PROP = re.compile(r"^(DTSTART|DTEND)((?:;[^:]*)?):(\S+)$", re.I)


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw.strip())
    return lines


def _events(text: str) -> list[dict]:
    events: list[dict] = []
    current: dict | None = None
    for line in _unfold(text):
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            current = {}
        elif upper == "END:VEVENT" and current is not None:
            events.append(current)
            current = None
            if len(events) >= MAX_EVENTS:
                break
        elif current is not None:
            m = _PROP.match(line)
            if m:
                params = dict(p.split("=", 1) for p in m.group(2).split(";") if "=" in p)
                current[m.group(1).upper()] = (params, m.group(3))
    return events


def _parse_value(params: dict, value: str) -> tuple[str, tuple | None, str, tuple | None]:
    """Return (zone name, (y, m, d, H, M) or None if impossible, readable value, raw fields)."""
    zone = params.get("TZID", "UTC" if value.endswith("Z") else "")
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?Z?)?", value)
    if not m:
        return zone, None, "an unreadable value", None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hh, mm = int(m.group(4) or 0), int(m.group(5) or 0)
    raw = (y, mo, d, hh, mm)
    readable = f"{y:04d}-{mo:02d}-{d:02d}" + (f" {hh:02d}:{mm:02d}" if m.group(4) else "")
    try:
        datetime(*raw)
    except ValueError:
        return zone, None, readable, raw
    return zone, raw, readable, raw


def _zone(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def body_zone(body: str) -> str:
    low = body.lower()
    for pattern, zone in BODY_ZONES:
        if re.search(pattern, low):
            return zone
    return ""


def body_dates(body: str) -> list[tuple[int, int]]:
    """(month, day) pairs written like '16 February' or 'February 16'."""
    found = []
    month_names = "|".join(sorted(MONTHS, key=len, reverse=True))
    for d, mon in re.findall(rf"(?i)\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_names})\b", body):
        found.append((MONTHS[mon.lower()], int(d)))
    for mon, d in re.findall(rf"(?i)\b({month_names})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", body):
        found.append((MONTHS[mon.lower()], int(d)))
    return [(m, d) for m, d in found if 1 <= d <= 31]


def check_invites(calendar_parts: list[str], body: str) -> list[str]:
    """Return a list of problems in plain words. Empty means nothing wrong was found."""
    problems: list[str] = []
    named_zone = body_zone(body)
    dates_in_body = body_dates(body)
    for part in calendar_parts:
        for event in _events(part):
            if "DTSTART" not in event:
                problems.append("the attached invite has no start time")
                continue
            s_zone, s_val, s_text, s_raw = _parse_value(*event["DTSTART"])
            e_zone, e_val, e_text, e_raw = "", None, "", None
            if "DTEND" in event:
                e_zone, e_val, e_text, e_raw = _parse_value(*event["DTEND"])
            if s_val is None:
                problems.append(f"the invite's start ({s_text}) is not a real date")
            if "DTEND" in event and e_val is None:
                problems.append(f"the invite's end ({e_text}) is not a real date")
            zone = _zone(s_zone)
            if s_val and e_val:
                start = datetime(*s_val).replace(tzinfo=zone or _zone("UTC"))
                end = datetime(*e_val).replace(tzinfo=_zone(e_zone) or zone or _zone("UTC"))
                if end <= start:
                    problems.append(f"the invite ends ({e_text}) before it starts ({s_text})")
            elif s_raw and e_raw and s_raw[:3] == e_raw[:3] and e_raw[3:] <= s_raw[3:] and (e_zone or s_zone) == s_zone:
                problems.append(f"the invite ends at {e_raw[3]:02d}:{e_raw[4]:02d}, before it starts at "
                                f"{s_raw[3]:02d}:{s_raw[4]:02d}")
            if named_zone and s_zone and named_zone != s_zone:
                y, mo = (s_val[0], s_val[1]) if s_val else _year_month(event["DTSTART"][1])
                probe = datetime(y, mo, 1, 12)
                a, b = _zone(named_zone), zone
                if a and b and a.utcoffset(probe) != b.utcoffset(probe):
                    problems.append(f"the email gives the time in {named_zone} but the invite uses {s_zone}")
            if dates_in_body and s_val:
                if (s_val[1], s_val[2]) not in dates_in_body:
                    m, d = dates_in_body[0]
                    problems.append(f"the email says {d} {date(2000, m, d).strftime('%B')} but the invite says {s_text}")
            elif dates_in_body and not s_val:
                m, d = dates_in_body[0]
                problems.append(f"the email says {d} {date(2000, m, d).strftime('%B')}, the invite gives no valid date")
    return list(dict.fromkeys(problems))


def _year_month(value: str) -> tuple[int, int]:
    m = re.match(r"(\d{4})(\d{2})", value)
    if not m:
        today = date.today()
        return today.year, today.month
    return int(m.group(1)), min(max(int(m.group(2)), 1), 12)
