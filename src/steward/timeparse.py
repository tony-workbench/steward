"""Turn proposed meeting times into timezone-aware datetimes.

Two entry points:
- `from_iso` reads the ISO strings the model returns.
- `extract` is the no-model fallback used by the mock classifier: it finds
  phrases like "Tuesday Dec 2 at 2:30pm PT", "tomorrow at 10am" or
  "2026-12-02 14:00" with plain regular expressions.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
WEEKDAYS = {d: i for i, d in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"])}
ZONES = {
    "pt": "America/Los_Angeles", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
    "mt": "America/Denver", "mst": "America/Denver", "mdt": "America/Denver",
    "ct": "America/Chicago", "cst": "America/Chicago", "cdt": "America/Chicago",
    "et": "America/New_York", "est": "America/New_York", "edt": "America/New_York",
    "utc": "UTC", "gmt": "UTC", "bst": "Europe/London", "cet": "Europe/Berlin", "cest": "Europe/Berlin",
}

_WD = r"(?P<wd>mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?"
_MD = r"(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(?P<year>20\d\d))?"
_DM = r"(?P<day2>\d{1,2})(?:st|nd|rd|th)?\s+(?P<mon2>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_TM = r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?"
_TZ = r"(?:\s*\(?(?P<tz>pt|pst|pdt|mt|mst|mdt|ct|cst|cdt|et|est|edt|utc|gmt|bst|cet|cest)\)?)?"

PHRASE = re.compile(
    rf"(?ix)\b(?:"
    rf"(?P<iso>20\d\d-\d\d-\d\d)[ t](?P<isoh>\d{{1,2}}):(?P<isom>\d\d)"
    rf"|(?:{_WD}[,\s]+)?(?:(?:{_MD})|(?:{_DM}))?[,\s]*(?:at|@|from|,)?\s*{_TM}{_TZ}"
    rf"|(?P<rel>tomorrow|today)[,\s]+(?:at|@)?\s*(?P<rh>\d{{1,2}})(?::(?P<rm>\d{{2}}))?\s*(?P<rap>am|pm){_TZ.replace('tz>', 'rtz>')}"
    rf")"
)

NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ten": 10,
                "fifteen": 15, "twenty": 20, "forty-five": 45, "ninety": 90}
DURATION = re.compile(
    r"(?i)\b(?:(?P<n>\d{1,3}|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")\s*(?:-|\s)?"
    r"(?P<u>min(?:ute)?s?|hours?|hrs?|h)\b|(?P<half>half an hour|half-hour)|(?P<one>an hour|one hour))"
)


def _resolve_zone(abbrev: str | None, default: ZoneInfo) -> ZoneInfo:
    if abbrev and abbrev.lower() in ZONES:
        return ZoneInfo(ZONES[abbrev.lower()])
    return default


def _hour(h: int, ap: str | None) -> int | None:
    if ap:
        ap = ap.replace(".", "").lower()
        if not 1 <= h <= 12:
            return None
        if ap == "pm" and h != 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
    return h if 0 <= h <= 23 else None


def extract(text: str, reference: datetime, tz: ZoneInfo) -> list[datetime]:
    """Find concrete proposed times in free text. Needs a date-ish anchor and a clock time."""
    found: list[datetime] = []
    ref = reference.astimezone(tz)
    for m in PHRASE.finditer(text):
        g = m.groupdict()
        try:
            if g.get("iso"):
                d = date.fromisoformat(g["iso"])
                value = datetime.combine(d, time(int(g["isoh"]), int(g["isom"])), tz)
            elif g.get("rel"):
                h = _hour(int(g["rh"]), g["rap"])
                if h is None:
                    continue
                d = ref.date() + timedelta(days=1 if g["rel"].lower() == "tomorrow" else 0)
                zone = _resolve_zone(g.get("rtz"), tz)
                value = datetime.combine(d, time(h, int(g["rm"] or 0)), zone)
            else:
                has_date = g.get("mon") or g.get("mon2")
                if not (g.get("wd") or has_date):
                    continue  # a bare "3pm" is too vague to book
                if not g.get("ap") and not g.get("m"):
                    continue  # "Tuesday 3" is not a time
                h = _hour(int(g["h"]), g.get("ap"))
                if h is None:
                    continue
                zone = _resolve_zone(g.get("tz"), tz)
                if has_date:
                    mon = MONTHS[has_date[:3].lower()]
                    day = int(g.get("day") or g["day2"])
                    year = int(g["year"]) if g.get("year") else ref.year
                    d = date(year, mon, day)
                    if not g.get("year") and d < ref.date() - timedelta(days=7):
                        d = date(year + 1, mon, day)
                else:
                    target = WEEKDAYS[g["wd"][:3].lower()]
                    delta = (target - ref.weekday()) % 7
                    d = ref.date() + timedelta(days=delta or 7)
                value = datetime.combine(d, time(h, int(g.get("m") or 0)), zone)
        except (ValueError, KeyError, TypeError):
            continue
        value = value.astimezone(tz)
        if value not in found:
            found.append(value)
    return found


def preferred_days(text: str, reference: datetime, tz: ZoneInfo) -> list[str]:
    """ISO dates the sender prefers when no exact time is given ("Tuesday or Wednesday next week")."""
    low = text.lower()
    names = [n[:3] for n in re.findall(
        r"\b(monday|tuesday|wednesday|thursday|friday|mon|tues?|wed|thur?s?|fri)\b", low)]
    local = reference.astimezone(tz)
    start = local.date() + timedelta(days=1)
    if re.search(r"\bnext week\b", low):
        start = local.date() + timedelta(days=7 - local.weekday())
    if not names:
        return [(start + timedelta(days=i)).isoformat() for i in range(7)
                if (start + timedelta(days=i)).weekday() < 5][:5] if "next week" in low else []
    days = []
    for name in dict.fromkeys(names):
        offset = (WEEKDAYS[name] - start.weekday()) % 7
        days.append((start + timedelta(days=offset)).isoformat())
    return sorted(days)


def extract_minutes(text: str, default: int) -> int:
    m = DURATION.search(text)
    if not m:
        return default
    if m.group("half"):
        return 30
    if m.group("one"):
        return 60
    word = m.group("n").lower()
    n = NUMBER_WORDS[word] if word in NUMBER_WORDS else int(word)
    return n * 60 if m.group("u").lower().startswith("h") else n


# A span of clock times ("9am to 1pm", "2:00-3:30 PM"): the end's am/pm also stands for the start when only the
# end has one.
_SPAN = re.compile(r"(?i)\b(?P<h1>\d{1,2})(?::(?P<m1>\d{2}))?\s*(?P<a1>am|pm|a\.m\.|p\.m\.)?\s*(?:-|\u2013|\u2014|to|until|till)\s*"
                   r"(?P<h2>\d{1,2})(?::(?P<m2>\d{2}))?\s*(?P<a2>am|pm|a\.m\.|p\.m\.)")
# A length that is not the meeting's: a deadline, a notice period, a journey ("within 24 hours", "the flight is 3 hours").
_NOT_A_LENGTH = re.compile(r"(?i)\b(within|in|after|before|every|per|last|past|next|than)\s+$")
_NOT_A_LENGTH_NEAR = re.compile(r"(?i)\b(flight|drive|driving|trip|ride|commute|travel\w*|wait\w*|notice|turnaround|delay\w*)\b")
_NOT_A_LENGTH_AFTER = re.compile(r"(?i)^\W{0,2}\s*(notice|ago|before|after|from now|later|earlier|of notice|turnaround|response)")
# A span that is a window, not a meeting: when they are free, office hours, opening hours ("free 2-4pm", "Mon-Fri 9-5").
_WINDOW = re.compile(r"(?i)\b(free|available|availability|open|office|hours|between|anytime|any time|flexible)\b"
                     r"|\b(mon|tue|wed|thu|fri|sat|sun)\w*\.?\s*(-|\u2013|to)\s*(mon|tue|wed|thu|fri|sat|sun)")
# Where a signature starts: below it, times are the sender's hours, not the request.
_SIGNATURE = re.compile(r"(?m)^(--\s*$|-- |sent from my |best,?$|thanks,?$|regards,?$|cheers,?$)", re.I)


def _request_part(text: str) -> str:
    sig = _SIGNATURE.search(text)
    return text[:sig.start()] if sig else text


def stated_minutes(text: str) -> int:
    """The longest meeting length the request states in words or numbers ("45 minutes", "four hours"); 0 if none.
    Journeys, deadlines and anything below the signature do not count."""
    text, longest = _request_part(text), 0
    for m in DURATION.finditer(text):
        before = text[max(0, m.start() - 25):m.start()]
        if (_NOT_A_LENGTH.search(before[-12:]) or _NOT_A_LENGTH_NEAR.search(before)
                or _NOT_A_LENGTH_AFTER.search(text[m.end():m.end() + 20])):
            continue
        longest = max(longest, extract_minutes(m.group(0), 0))
    return longest


def written_minutes(text: str) -> int:
    """The longest meeting length the request states, as `stated_minutes` or as a span of clock times ("9am to
    1pm"); 0 if none. Code checks it against the length cap, so a request is never booked past the cap on the
    model's reading alone. Windows (free times, office hours) and anything below the signature do not count."""
    text = _request_part(text)
    longest = stated_minutes(text)
    for m in _SPAN.finditer(text):
        if _WINDOW.search(text[max(0, m.start() - 30):m.start()]):
            continue
        h1, h2 = int(m.group("h1")), int(m.group("h2"))
        a1 = (m.group("a1") or m.group("a2")).lower()[0]
        a2 = m.group("a2").lower()[0]
        if not (1 <= h1 <= 12 and 1 <= h2 <= 12):
            continue
        start = (h1 % 12 + (12 if a1 == "p" else 0)) * 60 + int(m.group("m1") or 0)
        end = (h2 % 12 + (12 if a2 == "p" else 0)) * 60 + int(m.group("m2") or 0)
        if not m.group("a1") and end - start < 0 and a2 == "p":
            start -= 12 * 60  # "11 - 1pm": 11 in the morning
        if 0 < end - start <= 12 * 60:
            longest = max(longest, end - start)
    return longest


def from_iso(value: str, tz: tzinfo | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def busy_block(block: dict, tz: tzinfo | None) -> tuple[datetime, datetime]:
    """One busy block as a calendar gives it ({"start": ISO, "end": ISO}). A block that cannot be read is an
    error, never a gap: a time is free only when the calendar said so."""
    start, end = from_iso(str(block["start"]), tz), from_iso(str(block["end"]), tz)
    if start is None or end is None:
        raise ValueError(f"a busy block the calendar gave cannot be read: {block.get('start')!r} to {block.get('end')!r}")
    return start, end


def utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
