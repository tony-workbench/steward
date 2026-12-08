"""The owner's own changes to a meeting Steward booked: move it to another day, or cancel it.

They come from the monitor page (drag a meeting to another day, or off the calendar) or the
API, never from an email. The API only writes a request file; the worker turns it into a plan
with the same code and the same guard as a change asked for by email, so the person it was
booked with gets one short note and the calendar changes, both through the undo window.

| Request | What Steward does |
|---|---|
| Move to a free weekday slot, same time of day, within working hours and the booking horizon | moves the event and tells the person it was booked with |
| Move to a busy, past, too far or out-of-hours time | changes nothing; the request is refused with the reason |
| Cancel | deletes the event (and no other) and tells the person |
| The meeting is no longer on the calendar, or Steward did not book it | changes nothing |
| Add a Plan Calendar suggestion (the email's working blocks) | puts the blocks still ahead and still free on your own calendar, no guests, nobody notified (planlink.py) |

Which event may change is decided by code from the ledger: only an active booking Steward
made, and the note goes only to the person it was booked with.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Settings
from .models import Action, Email
from .policy import BusyLookup, Plan, clean, fmt, signature, within_hours

PREFIX = "owner:"
OPS = ("move", "cancel", "add_blocks")  # add_blocks: a Plan Calendar suggestion, named by its id (planlink.py)
EVENT_ID = re.compile(r"[A-Za-z0-9_\-]{4,128}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _folder(settings: Settings) -> Path:
    return settings.state_dir / "owner_requests"


def _at(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace(" ", "T"))


def write_request(settings: Settings, event_id: str, op: str, day: str = "", source: str = "api") -> dict:
    """One request file. A second request for the same meeting while one waits is refused (FileExistsError)."""
    if op not in OPS or not EVENT_ID.fullmatch(event_id) or (op == "move" and not DAY.fullmatch(day or "")):
        raise ValueError("bad request")
    folder = _folder(settings)
    folder.mkdir(parents=True, exist_ok=True)
    if any(r["event_id"] == event_id for r in pending(settings)):
        raise FileExistsError(event_id)
    record = {"id": "r-" + uuid.uuid4().hex[:10], "event_id": event_id, "op": op, "day": day if op == "move" else "",
              "source": source, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": "pending"}
    fd = os.open(folder / f"{record['id']}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(record) + "\n")
    return record


def pending(settings: Settings) -> list[dict]:
    out = []
    for path in sorted(_folder(settings).glob("r-*.json")):
        try:
            out.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: r.get("at", ""))


def finish(settings: Settings, request: dict, status: str, detail: str = "") -> dict:
    """Move the request to done/ with its outcome. Only the worker calls this."""
    done = _folder(settings) / "done"
    done.mkdir(parents=True, exist_ok=True)
    record = {**request, "status": status, "detail": detail,
              "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    (done / f"{request['id']}.json").write_text(json.dumps(record) + "\n")
    (_folder(settings) / f"{request['id']}.json").unlink(missing_ok=True)
    return record


def recent(settings: Settings, limit: int = 50) -> list[dict]:
    """Waiting and finished requests, newest first, for the page."""
    out = [*pending(settings)]
    for path in (_folder(settings) / "done").glob("r-*.json"):
        try:
            out.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: r.get("at", ""), reverse=True)[:limit]


def view(request: dict, event_id: str, booking: dict) -> dict:
    """What the decision depends on (kept in the trace for replay)."""
    return {"request": request["id"], "op": request["op"], "day": request.get("day", ""), "event_id": event_id,
            "sender": booking.get("sender", ""), "start": str(booking.get("start", "")),
            "end": str(booking.get("end", "")), "subject": booking.get("subject", ""),
            "original_message_id": booking.get("original_message_id", ""),
            "reply_message_id": booking.get("reply_message_id", ""),
            "thread_ids": list(booking.get("thread_ids", [])), "gmail_thread": booking.get("gmail_thread", "")}


def owner_mail(v: dict) -> Email:
    """The booking's thread, rebuilt from the ledger, so the note lands in the same conversation."""
    last = (v.get("thread_ids") or [v.get("reply_message_id", "")])[-1]
    refs = " ".join(dict.fromkeys(x for x in (v.get("original_message_id"), *v.get("thread_ids", []),
                                               v.get("reply_message_id")) if x))
    return Email(id=PREFIX + v["event_id"], thread_id=v.get("gmail_thread") or "",
                 from_addr=v.get("sender", ""), from_name="", to=[], cc=[], reply_to=[],
                 subject=v.get("subject", ""), date=None, message_id=last, references=refs, body_text="")


def _subject(v: dict) -> str:
    subject = clean(v.get("subject", ""), 100) or "our meeting"
    return subject if subject.lower().startswith("re:") else "Re: " + subject


def plan_owner_change(v: dict, s: Settings, now: datetime, busy: BusyLookup) -> Plan:
    """The plan for one request. No actions means it was refused; the last reason says why."""
    tz = ZoneInfo(s.timezone)
    old_start, old_end = _at(v["start"]).astimezone(tz), _at(v["end"]).astimezone(tz)
    minutes = int((old_end - old_start).total_seconds() // 60)
    digest = {"from": v.get("sender", ""), "name": "", "subject": clean(v.get("subject", ""), 100),
              "summary": "", "lane": "meeting_change", "note": ""}
    to = v.get("sender", "")

    def reply(body: str) -> Action:
        return Action("send_reply", {"to": to, "subject": _subject(v), "body": body}, PREFIX + v["event_id"])

    if v["op"] == "cancel":
        body = ("Hi,\n\n" + f"{s.owner_email} can't make our meeting on {fmt(old_start)} after all, so I have "
                "cancelled it and taken it off the calendar. Sorry for the change. Reply here if you'd like a new time."
                + signature(s))
        digest.update(summary="You cancelled a meeting.", note=f"Cancelled the meeting on {fmt(old_start)}, as you asked.")
        return Plan("meeting_change", [Action("delete_event", {"event_id": v["event_id"]}, PREFIX + v["event_id"]),
                                       reply(body)], ["the owner cancelled it"], digest)

    try:
        day = date.fromisoformat(v.get("day", ""))
    except ValueError:
        return Plan("meeting_change", [], ["no day to move it to"], digest)
    start = datetime.combine(day, old_start.time(), tzinfo=tz)
    end = start + timedelta(minutes=minutes)
    if start == old_start:
        why = "it is already on that day"
    elif start <= now:
        why = f"{fmt(start)} is in the past"
    elif start > now + timedelta(days=s.booking_horizon_days):
        why = f"{fmt(start)} is too far ahead"
    elif not within_hours(start, minutes, s):
        why = f"{fmt(start)} is outside working hours"
    elif [b for b in busy(start, end) if not (b[0] == old_start and b[1] == old_end)]:
        why = f"{fmt(start)} is busy"
    else:
        why = ""
    if why:
        return Plan("meeting_change", [], [why], digest)
    body = ("Hi,\n\n" + f"{s.owner_email} needs to move our meeting from {fmt(old_start)} to {fmt(start)} "
            f"({minutes} minutes). I have changed the invitation. If the new time doesn't work, reply here "
            "and I'll find another." + signature(s))
    digest.update(summary="You moved a meeting.", note=f"Moved the meeting from {fmt(old_start)} to {fmt(start)}, as you asked.")
    return Plan("meeting_change", [
        Action("update_event", {"event_id": v["event_id"], "start": start, "end": end}, PREFIX + v["event_id"]),
        reply(body)], [f"the owner moved it to {fmt(start)}"], digest)
