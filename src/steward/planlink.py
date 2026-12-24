"""Plan Calendar link: time to work on an email that is due, suggested, and added to your calendar only when you ask.

When Steward leaves an email for you and it names a due date ("return the signed lease by the 20th"), it can
ask a Plan Calendar server running on this machine (`PLAN_CALENDAR_URL`, loopback only) to back-plan working
blocks before that date around your calendar. The blocks are listed with the email in your digest. Nothing is
added to your calendar until you ask, and no email is sent.

What leaves Steward, to this machine only: one sentence built in code from the email's subject line and its
due-date words, and your busy times for the next three weeks as plain "Busy" blocks (no event titles, no
attendees, no other email text). With a Gemini key, Plan Calendar sends that sentence (never the busy times) to
Gemini to read it. The blocks' names are written here in code, never taken from the answer. Plan Calendar plans
in UTC between 08:00 and 22:00, so times go out shifted to your local wall clock and come back shifted the
other way.

Adding them is one click. Each suggestion is kept in the state folder (`plan_suggestions/`). On the monitor
page (Mail, the email) or through the API (`POST /api/v1/plan-suggestions/<id>/add`) you ask for it to be added;
the next run checks each block again (still ahead, still free) and puts the free ones on your own calendar
with the `add_work_block` step: no guests, nobody notified, through the same guard as every other step. A block
that is taken by then is skipped and named in the outcome.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.client import HTTPResponse
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from zoneinfo import ZoneInfo

from .models import Action, Email
from .llm import unquoted

if TYPE_CHECKING:
    from .policy import BusyLookup

PREFIX = "plan:"  # the made-up email an add request runs under: the owner's own request, never an email
PLAN_ID = re.compile(r"^P-[0-9a-f]{16}$")

_DAY = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b\.?"
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
_ORD = r"(?:st|nd|rd|th)?\b"
_DATE = (rf"(?:(?:this |next )?{_DAY}(?:,? {_MONTH} \d{{1,2}}{_ORD})?|{_MONTH} \d{{1,2}}{_ORD}|\d{{1,2}}{_ORD} {_MONTH}"
         rf"|the \d{{1,2}}(?:st|nd|rd|th)\b|(?P<slash>\d{{1,2}}/\d{{1,2}})(?![/\d]| of\b)|(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})\b"
         rf"|tomorrow\b|today\b|tonight\b|eod\b|(?:the )?end of (?:the |this |next )?(?:day|week|month)\b)")
DUE = re.compile(rf"(?i)\b(?:due(?: date)?:?|deadline(?: is|:)?|by|before|no later than|submit(?:ted)? by|return(?:ed)? by)\s+"
                 rf"(?:on\s+)?(?P<date>{_DATE})(?:\s+at\s+\d{{1,2}}(?::\d{{2}})?\s*(?:am|pm)\b)?")


def _real(m: re.Match) -> bool:
    """A slash or ISO date that is a real day (US order for slashes): "3/4 of the team" and "2/31" are not."""
    try:
        if m.group("slash"):
            month, day = (int(x) for x in m.group("slash").split("/"))
            return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(2026, month)[1]
        if m.group("iso"):
            datetime.strptime(m.group("iso"), "%Y-%m-%d")
    except ValueError:
        return False
    return True


def due_phrase(mail: Email) -> str:
    """The due-date words in the email ("by the 20th", "due Friday at 3 pm"), or "" if it names none."""
    text = f"{mail.subject or ''}\n{unquoted(mail.body_text or '')[:2000]}"
    m = next((m for m in DUE.finditer(text) if _real(m)), None)
    return re.sub(r"\s+", " ", m.group(0)).strip(" .") if m else ""


_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]


def _spell(due: str) -> str:
    """Due words as Plan Calendar reads them best: "Dec 15", "15 December", "12/15" and "2026-12-15" become
    "December 15"; "EOD" becomes "end of day"."""
    due = re.sub(r"(?i)^(due( date)?:?|deadline( is|:)?|submit(ted)? by|return(ed)? by)\s+", "", due).strip()
    due = re.sub(r"\b\d{4}-(\d{2})-(\d{2})\b", lambda m: f"{int(m.group(1))}/{int(m.group(2))}", due)
    due = re.sub(r"\b(\d{1,2})/(\d{1,2})\b", lambda m: f"{_MONTHS[int(m.group(1)) - 1].title()} {int(m.group(2))}"
                 if 1 <= int(m.group(1)) <= 12 else m.group(0), due)
    due = re.sub(r"(?i)\b(\d{1,2})(?:st|nd|rd|th)? (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?",
                 lambda m: f"{m.group(2)} {m.group(1)}", due)
    due = re.sub(r"(?i)\beod\b", "end of day", due)
    return re.sub(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?(?= \d)",
                  lambda m: next(x for x in _MONTHS if x.startswith(m.group(1).lower()[:3])).title(), due)


def request_for(mail: Email, due: str) -> str:
    """The sentence sent to Plan Calendar: the subject as the task and the due words, as a person would say
    it ("Signed lease is due by the 20th"). No body text beyond the due words."""
    task = re.sub(r"(?i)^\s*((re|fwd?|aw|sv)\s*:\s*)+", "", mail.subject or "")
    task = re.sub(r"\s+", " ", re.sub(r"[\r\n\"]+", " ", task)).strip(" .:-")
    if len(task) > 60:
        task = task[:60].rsplit(" ", 1)[0]
    return f"{task or 'This'} is due {_spell(due)}"


def loopback(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and host in ("127.0.0.1", "localhost", "::1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # an answer that points elsewhere is not followed


# No proxy (HTTP_PROXY would carry the request off this machine) and no redirects.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _wall(t: datetime, tz: ZoneInfo) -> str:
    """A time as the owner's local wall clock written as if it were UTC, which is how Plan Calendar plans."""
    return t.astimezone(tz).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _back(value: str, tz: ZoneInfo) -> datetime:
    """A wall-clock time from Plan Calendar (written as UTC) as the owner's local time. Any other offset is refused."""
    t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if t.utcoffset() != timedelta(0):
        raise ValueError("not a UTC time")
    return t.replace(tzinfo=tz)


def suggest(url: str, mail: Email, busy: list[tuple[datetime, datetime]], now: datetime, tz: ZoneInfo,
            opener: Callable[..., HTTPResponse] | None = None, timeout: float = 5.0) -> dict:
    """Ask Plan Calendar for working blocks before the email's due date. Returns {"request", "blocks", "model",
    "error"}; "blocks" is empty when the email names no due date, the server is not on this machine, or it
    could not plan. Never raises."""
    due = due_phrase(mail)
    out: dict[str, Any] = {"request": "", "blocks": [], "model": "", "error": ""}
    if not due:
        return out
    if not loopback(url):
        out["error"] = "PLAN_CALENDAR_URL must be on this machine (127.0.0.1 or localhost)"
        return out
    out["request"] = request_for(mail, due)
    body = {"request": out["request"], "now": _wall(now, tz),
            "events": [{"id": f"busy{i}", "title": "Busy", "start": _wall(s, tz), "end": _wall(e, tz)}
                       for i, (s, e) in enumerate(busy)]}
    req = urllib.request.Request(url.rstrip("/") + "/api/plan", data=json.dumps(body).encode("utf-8"),
                                 headers={"content-type": "application/json"}, method="POST")
    try:
        with (opener or _OPENER.open)(req, timeout=timeout) as res:
            answer = json.loads(res.read().decode("utf-8"))
    except Exception as err:  # noqa: BLE001 (the link is a suggestion: a failure costs the suggestion, never the run)
        out["error"] = f"Plan Calendar did not answer ({type(err).__name__})"
        return out
    plan = answer.get("plan") or {}
    out["model"] = str(answer.get("model") or "")
    if (plan.get("meta") or {}).get("kind") != "deadline":
        return out
    times = []
    for block in plan.get("blocks") or []:
        try:
            start, end = _back(block["start"], tz), _back(block["end"], tz)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if end > start > now:
            times.append((start, end))
    # The names are written here: the answer's own titles come from a model that read the sender's subject.
    out["blocks"] = [{"title": f"Step {i} of {len(times)}", "start": s.isoformat(), "end": e.isoformat()}
                     for i, (s, e) in enumerate(times, 1)]
    return out


def describe(blocks: list[dict], can_add: bool = True) -> str:
    """One line for the digest: the suggested blocks in the owner's time."""
    def one(b: dict) -> str:
        s, e = datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])
        return f"{b['title']} {s.strftime('%a %b')} {s.day}, {s.strftime('%H:%M')}-{e.strftime('%H:%M')}"
    return ("Plan Calendar suggests time to work on it before it is due: " + "; ".join(one(b) for b in blocks)
            + ". Nothing was added to your calendar" + ("; Add to my calendar on this email in the monitor page adds them."
                                                       if can_add else "."))


def window(now: datetime) -> tuple[datetime, datetime]:
    """The span of busy times sent along: from now, three weeks ahead."""
    return now, now + timedelta(days=21)


# ---- keeping a suggestion, and adding it when the owner asks

def plan_id(mail: Email) -> str:
    return "P-" + hashlib.sha256(mail.id.encode()).hexdigest()[:16]


def _folder(state_dir: Path) -> Path:
    return state_dir / "plan_suggestions"


def save(state_dir: Path, mail: Email, out: dict, now: datetime) -> str:
    """Keep one email's suggestion for the add button. A suggestion already added is never replaced."""
    pid = plan_id(mail)
    folder = _folder(state_dir)
    folder.mkdir(parents=True, exist_ok=True)
    old = load(state_dir, pid)
    if old and old.get("status") != "suggested":
        return pid
    subject = re.sub(r"\s+", " ", re.sub(r"[\r\n]+", " ", mail.subject or "")).strip()[:100]
    record = {"id": pid, "email_id": mail.id, "subject": subject, "request": out["request"],
              "blocks": out["blocks"], "at": now.isoformat(), "status": "suggested"}
    _write(folder / f"{pid}.json", record)
    return pid


def _write(path, record: dict) -> None:
    """Whole or not at all: the API reads these files while a run writes them."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load(state_dir: Path, pid: str) -> dict | None:
    if not PLAN_ID.fullmatch(pid or ""):
        return None
    try:
        return json.loads((_folder(state_dir) / f"{pid}.json").read_text())
    except (OSError, ValueError):
        return None


def suggestions(state_dir: Path, email_id: str = "", limit: int = 100) -> list[dict]:
    out = []
    for path in _folder(state_dir).glob("P-*.json"):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not email_id or record.get("email_id") == email_id:
            out.append(record)
    return sorted(out, key=lambda r: r.get("at", ""), reverse=True)[:limit]


def mark(state_dir: Path, pid: str, status: str, detail: str = "", added: list | None = None) -> None:
    record = load(state_dir, pid)
    if record is None:
        return
    record.update(status=status, detail=detail, added=added or [],
                  finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    _write(_folder(state_dir) / f"{pid}.json", record)


def request_mail(record: dict, owner_email: str) -> Email:
    """The made-up email an add request runs under: from the owner, with the suggestion's subject."""
    return Email(id=PREFIX + record["id"], thread_id="", from_addr=owner_email, from_name="", to=[], cc=[],
                 reply_to=[], subject=record.get("subject", ""), date=None, message_id="", references="", body_text="")


def work_key(pid: str, start: datetime) -> str:
    """The key a block's event id comes from (journal.calendar_key for add_work_block)."""
    return f"{pid}|{start.isoformat()}"


def work_actions(record: dict, now: datetime, busy: BusyLookup,
                 landed: Callable[[datetime], bool] = lambda start: False,
                 ) -> tuple[list[Action], list[str], list[dict]]:
    """The add_work_block steps for the blocks that are still ahead and still free, why any other was skipped,
    and the blocks already on the calendar from an earlier try (a run stopped before it wrote its outcome).
    `busy(start, end)` is the calendar's answer now; `landed(start)` says whether this block's own event exists."""
    subject = (record.get("subject") or "the email that is due")[:60]
    actions, skipped, already, taken = [], [], [], []
    for block in record.get("blocks") or []:
        try:
            start, end = datetime.fromisoformat(block["start"]), datetime.fromisoformat(block["end"])
        except (KeyError, TypeError, ValueError):
            continue
        label = f"{block.get('title', '')} {start.strftime('%a %b')} {start.day}, {start.strftime('%H:%M')}"
        if landed(start):
            already.append({"start": start.isoformat(), "end": end.isoformat()})
            taken.append((start, end))
        elif start <= now:
            skipped.append(f"{label} has passed")
        elif any(s < end and e > start for s, e in taken) or [
                b for b in busy(start, end) if (b[0], b[1]) not in taken]:
            skipped.append(f"{label} is no longer free")
        else:
            taken.append((start, end))
            actions.append(Action("add_work_block", {"plan": record["id"], "start": start, "end": end,
                                                     "title": f"Work on: {subject} ({block.get('title', '')})",
                                                     "attendees": []}, PREFIX + record["id"]))
    return actions, skipped, already
