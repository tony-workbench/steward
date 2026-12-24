"""Same-thread follow-ups: moving or cancelling a meeting Steward booked, and one gentle nudge.

| Situation | What Steward does |
|---|---|
| A reply in the thread of a meeting Steward booked asks to cancel it | deletes that event (and no other) and confirms |
| The reply asks to move it and names a free time | moves that event and confirms |
| The reply asks to move it but names no free time | offers free times; the event stays where it is until they pick one |
| The person is not on the allowlist (the owner had approved the booking) | changes nothing; left for the owner |
| Times Steward offered got no answer for `FOLLOW_UP_HOURS` | one short follow-up to the same person, in the same thread, never a second one (each new round of offers may get its own) |

Which event a reply may change is decided by code, from the ledger: the reply must be in the
thread Steward wrote in (In-Reply-To/References or the Gmail thread) and from the person the
meeting was booked with. The model only says "move", "cancel" or "none", and the guard checks
the event id against the ledger again before the calendar is touched.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .guard import is_allowlisted
from .models import Action, Category, Classification, Email
from .policy import (BusyLookup, Plan, clash_reason, clean, clearance, first_name, fmt, offer_slots, padded,
                     reply_subject, signature, times_view, within_hours)
from .signals import Signals
from . import timeparse

FOLLOW_UP_PREFIX = "follow-up:"


def change_view(kind: str, key: str, record: dict) -> dict:
    """What of a ledger record the change decision depends on (kept in the trace for replay)."""
    return {"kind": kind, "key": key, "sender": record.get("sender", ""), "start": record.get("start", ""),
            "end": record.get("end", ""), "pending_move": bool(record.get("pending_move"))}


def plan_change(mail: Email, sig: Signals, cls: Classification, change: dict, s: Settings, now: datetime,
                busy: BusyLookup) -> Plan | None:
    """A plan for a move or cancel of a meeting Steward booked, or None to plan the email as usual."""
    if change.get("kind") != "bookings" or sig.hard or cls.category == Category.SUSPICIOUS:
        return None
    wanted = cls.meeting_change
    if wanted == "none" and change.get("pending_move") and cls.proposed_times:
        wanted = "move"  # they are answering the times Steward offered for the move
    if wanted not in ("move", "cancel"):
        return None
    tz = ZoneInfo(s.timezone)
    event_id = change["key"]
    old_start = datetime.fromisoformat(change["start"]).astimezone(tz)
    old_end = datetime.fromisoformat(change["end"]).astimezone(tz)
    minutes = int((old_end - old_start).total_seconds() // 60)
    prefix = s.label_prefix
    digest: dict[str, Any] = {"from": mail.from_addr, "name": clean(mail.from_name, 60), "subject": clean(mail.subject, 100),
              "summary": clean(cls.summary, 160), "lane": "meeting_change", "note": ""}

    def label(name: str) -> Action:
        return Action("add_label", {"label": f"{prefix}/{name}"}, mail.id)

    tail = [label("Scheduled"), Action("archive", {}, mail.id), Action("mark_processed", {}, mail.id)]
    if not is_allowlisted(mail.from_addr, s):
        digest["lane"] = "action_needed"
        digest["note"] = (f"Asks to {wanted} the meeting on {fmt(old_start)} that you approved. "
                          "They are not on your allowlist, so I changed nothing; left for you.")
        return Plan("action_needed", [label("NeedsYou"), Action("mark_processed", {}, mail.id)],
                    [f"{wanted} request from a sender not on the allowlist"], digest)

    hello = f"Hi {first_name(mail)},\n\n"
    if wanted == "cancel":
        body = (hello + f"No problem. I have cancelled the meeting on {fmt(old_start)} and taken it off "
                f"{s.owner_email}'s calendar." + signature(s))
        digest["note"] = f"Cancelled the meeting on {fmt(old_start)} at their request."
        return Plan("meeting_change", [Action("delete_event", {"event_id": event_id}, mail.id),
                                       Action("send_reply", {"to": mail.from_addr, "subject": reply_subject(mail),
                                                             "body": body}, mail.id), *tail],
                    ["cancel requested in the booking's thread"], digest)

    def busy_except_own(start: datetime, end: datetime):
        return [b for b in busy(start, end) if not (b[0] == old_start and b[1] == old_end)]

    reasons, chosen = [], None
    for p in cls.proposed_times:
        start = timeparse.from_iso(p.start, tz)
        if start is None:
            continue
        if start <= now:
            reasons.append(f"{fmt(start)} is in the past")
        elif start > now + timedelta(days=s.booking_horizon_days):
            reasons.append(f"{fmt(start)} is too far ahead")
        elif not within_hours(start, minutes, s):
            reasons.append(f"{fmt(start)} is outside working hours")
        elif padded(busy_except_own, start, minutes, s):
            reasons.append(clash_reason(padded(busy_except_own, start, minutes, s), start, minutes, s))
        else:
            chosen = start
            break
    if chosen:
        body = (hello + f"Done: I have moved the meeting from {fmt(old_start)} to {fmt(chosen)} "
                f"({minutes} minutes)." + signature(s))
        digest["note"] = f"Moved the meeting from {fmt(old_start)} to {fmt(chosen)} at their request."
        digest["times"] = times_view([(chosen, f"the time they asked to move to; free, "
                                               f"{clearance([], chosen, minutes, s)}")])
        return Plan("meeting_change", [
            Action("update_event", {"event_id": event_id, "start": chosen, "end": chosen + timedelta(minutes=minutes)},
                   mail.id),
            Action("send_reply", {"to": mail.from_addr, "subject": reply_subject(mail), "body": body}, mail.id),
            *tail], reasons + [f"moved to {fmt(chosen)}"], digest)

    slots = [(o, why) for o, why in offer_slots(now, now, minutes, s, busy) if o != old_start]
    options = [o for o, _ in slots]
    if not options:
        digest["note"] = f"Asks to move the meeting on {fmt(old_start)}; I found no free time. Left for you."
        return Plan("meeting_change", [label("NeedsYou"), Action("mark_processed", {}, mail.id)],
                    reasons + ["no free slot to move to"], digest)
    listing = "\n".join(f"- {fmt(o)}" for o in options)
    lead = "That time doesn't work, unfortunately. " if cls.proposed_times else "Happy to move it. "
    body = (hello + lead + f"These times are free for {minutes} minutes:\n\n{listing}\n\n"
            f"Reply with the one that suits you and I'll move the meeting. Until then it stays on {fmt(old_start)}."
            + signature(s))
    digest["note"] = f"Asked to move the meeting on {fmt(old_start)}; offered " + ", ".join(fmt(o) for o in options) + "."
    digest["times"] = times_view(slots)
    return Plan("meeting_change", [Action("send_reply", {"to": mail.from_addr, "subject": reply_subject(mail),
                                                         "body": body}, mail.id), *tail],
                reasons + ["offered times to move to"], digest)


def due_follow_ups(negotiations: dict, now_utc: datetime, hours: int) -> list[tuple[str, dict]]:
    due = []
    for key, record in negotiations.items():
        if (record.get("state") not in ("proposed", "held") or record.get("follow_ups", 0) >= 1
                or record.get("no_follow_up") or hours <= 0):
            continue
        try:
            at = datetime.fromisoformat(record.get("offered_at") or record.get("at", ""))
        except ValueError:
            continue
        if now_utc - at >= timedelta(hours=hours):
            due.append((key, record))
    return due


def follow_up_mail(key: str, record: dict) -> Email:
    """The thread to nudge, rebuilt from the ledger (no text from the original email is reused)."""
    last = (record.get("thread_ids") or [record.get("reply_message_id", "")])[-1]
    refs = " ".join(dict.fromkeys(x for x in (record.get("original_message_id"), *record.get("thread_ids", []),
                                               record.get("reply_message_id")) if x))
    return Email(id=FOLLOW_UP_PREFIX + key, thread_id=record.get("gmail_thread") or FOLLOW_UP_PREFIX + key,
                 from_addr=record.get("sender", ""), from_name="", to=[], cc=[], reply_to=[],
                 subject=record.get("subject", ""), date=None, message_id=last,
                 references=refs, body_text="")


def plan_follow_up(key: str, record: dict, s: Settings) -> Plan:
    from .negotiate import both

    mail = follow_up_mail(key, record)
    tz = ZoneInfo(s.timezone)
    offered = []
    for value in record.get("offers", []):  # the same times, in the same order, so "the first one" still means it
        try:
            when = timeparse.from_iso(value, tz)
        except (TypeError, ValueError):
            continue
        if when is not None:
            offered.append(both(when, record.get("requester_tz", "")))
    listing = ("Here they are again:\n\n" + "\n".join(f"- {o}" for o in offered) + "\n\n") if offered else ""
    body = ("Hi,\n\nJust checking whether one of the times I suggested works for you. " + listing
            + "If none of them do any more, reply with a time that suits you and I'll look again. "
            "This is the only reminder I'll send." + signature(s))
    digest: dict[str, Any] = {"from": mail.from_addr, "name": "", "subject": clean(mail.subject, 100),
              "summary": "No answer to the times I proposed.", "lane": "follow_up",
              "note": "Sent one follow-up; I won't send another."}
    return Plan("follow_up", [Action("send_reply", {"to": mail.from_addr, "subject": reply_subject(mail),
                                                    "body": body}, mail.id)],
                [f"no answer for {s.follow_up_hours} hours"], digest)
