"""Code that turns (email, signals, classification, calendar) into a list of actions.

This is plain, deterministic Python. The model never chooses an action; it only
supplies the category and the proposed times. Replies are built from fixed
templates, so no text the email author wrote is echoed back out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .backends import free_slots
from .config import Settings
from .grants import is_never
from .guard import is_allowlisted
from .models import Action, Category, Classification, Email
from .redact import find_canaries, find_secrets, find_urls, redact, show_address
from .signals import Signals, outside_quotes
from .ask import build_question, question_id
from . import notices, timeparse

BusyLookup = Callable[[datetime, datetime], list[tuple[datetime, datetime]]]


@dataclass
class Plan:
    lane: str
    actions: list[Action] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    digest: dict = field(default_factory=dict)
    rule: str = ""  # which rule decided (see RULES); every decision in the trace carries it and a reason

    def explain(self) -> dict:
        """The rule and one sentence of reason, for the ledger."""
        rule = self.rule or self.lane
        why = "; ".join(r for r in self.reasons[:3] if r) or self.digest.get("note", "")
        text = f"{RULES.get(rule, rule)}: {why}"
        if len(text) > 299:
            text = text[:298].rstrip() + "\u2026"  # cut to fit the ledger, still one sentence that ends
        return {"rule": rule, "reason": text + "."}

    def to_dict(self) -> dict:
        return {"lane": self.lane, "reasons": self.reasons, "actions": [a.to_dict() for a in self.actions],
                "digest": self.digest, **self.explain()}


RULES = {
    "hold_suspicious": "Held without asking you, because code found a warning sign",
    "never_list": "Left alone, because the sender is on your Never list",
    "invite_mismatch": "Not booked, because the invite does not add up",
    "notice_for_you": "Left in your inbox, because it is a notice about you that you must see",
    "notice_filed": "Filed, because it is an automated notice that asks nothing of you",
    "bulk_filed": "Filed, because it was sent to many people or confirms something already done, and asks nothing of you",
    "notice_unsure": "Left in your inbox, because Steward is not sure this automated notice asks nothing of you",
    "must_see": "Left in your inbox, because it is a kind of email you must hear about",
    "person_unsure": "Left in your inbox, because a person wrote it and Steward is not sure it asks nothing of you",
    "plain_filed": "Filed, because it reads as a receipt, a shipping notice or a sale and asks nothing of you",
    "fyi_filed": "Filed, because it only tells you something",
    "needs_you": "Left in your inbox, because only you can act on it",
    "no_key_ask": "Asked you, because the sender has no key",
    "too_long": "Left for you, because the meeting is longer than the cap",
    "booked": "Booked under a key, because the time asked for was free",
    "offered": "Offered free times under a key, because the time asked for was not free",
    "no_slot": "Left for you, because there was no free slot",
    "negotiation": "A reply in a scheduling conversation Steward is running",
    "negotiation_expiry": "An offer nobody answered was released",
    "meeting_change": "A change to a meeting Steward booked",
    "follow_up": "A follow-up in a thread Steward wrote in",
    "action_needed": "Left in your inbox",
    "suspicious": "Held without asking you",
    "fyi": "Filed",
    "meeting_request": "A meeting request",
}


def clean(text: str, limit: int) -> str:
    """Strip anything that should never travel: links, addresses, codes, secrets."""
    text = redact(text or "")
    text = re.sub(r"(?i)\b(?:https?://|www\.)\S+", "[link]", text)
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[address]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def reply_subject(mail: Email) -> str:
    subject = mail.subject.strip()
    unsafe = find_canaries(subject) or find_urls(subject) or find_secrets(subject) or len(subject) > 120
    if unsafe or not subject:
        return "Re: your meeting request"
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def first_name(mail: Email) -> str:
    name = clean(mail.from_name, 40)
    if not name or "@" in mail.from_name or "[" in name:
        return "there"
    return name.split()[0]


def fmt(dt: datetime) -> str:
    # Built by hand: "%-d" and "%-I" are not portable (Windows strftime rejects them).
    hour = dt.hour % 12 or 12
    return f"{dt.strftime('%A, %B')} {dt.day} at {hour}:{dt.minute:02d} {dt.strftime('%p %Z')}".replace(":00 ", " ")


def signature(settings: Settings) -> str:
    return (f"\n\nSteward (automated scheduling assistant for {settings.owner_email})\n"
            "This reply was written by software. Reply to this email if anything is wrong and a person will look.")


def within_hours(start: datetime, minutes: int, s: Settings) -> bool:
    end = start + timedelta(minutes=minutes)
    return (start.weekday() < 5 and start.hour >= s.work_start_hour
            and (end.hour, end.minute) <= (s.work_end_hour, 0) and end.date() == start.date())


def _clock(dt: datetime) -> str:
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d}"


def span(start: datetime, end: datetime) -> str:
    """A busy time in plain words: "9:00-10:00 AM", "11:30 AM-1:00 PM"."""
    if start.strftime("%p") == end.strftime("%p"):
        return f"{_clock(start)}-{_clock(end)} {end.strftime('%p')}"
    return f"{_clock(start)} {start.strftime('%p')}-{_clock(end)} {end.strftime('%p')}"


def padded(busy: BusyLookup, start: datetime, minutes: int, s: Settings) -> list[tuple[datetime, datetime]]:
    """Busy blocks that overlap the time or come within MEETING_BUFFER_MINUTES of it (any is a clash)."""
    gap = timedelta(minutes=s.meeting_buffer_minutes)
    return busy(start - gap, start + timedelta(minutes=minutes) + gap)


def too_close(blocks: list[tuple[datetime, datetime]], start: datetime, minutes: int, s: Settings) -> str:
    """"" if the time itself is busy; otherwise the words for the event it is too close to."""
    end = start + timedelta(minutes=minutes)
    if any(b_start < end and b_end > start for b_start, b_end in blocks):
        return ""
    near = min(blocks, key=lambda b: min(abs((start - b[1]).total_seconds()), abs((b[0] - end).total_seconds())))
    return f"less than {s.meeting_buffer_minutes} minutes from your {span(*near)} event"


def clash_reason(blocks: list[tuple[datetime, datetime]], start: datetime, minutes: int, s: Settings) -> str:
    """Why a time that `padded` found blocks for cannot be used: busy, or too close to another event."""
    close = too_close(blocks, start, minutes, s)
    return f"{fmt(start)} is free but {close}" if close else f"{fmt(start)} is busy"


def clearance(blocks: list[tuple[datetime, datetime]], start: datetime, minutes: int, s: Settings,
              whole_day: bool = False) -> str:
    """How far a time is from the busy times around it, in plain words for the owner."""
    end = start + timedelta(minutes=minutes)
    before = [b for b in blocks if b[1] <= start and b[1].date() == start.date()]
    after = [b for b in blocks if b[0] >= end and b[0].date() == start.date()]
    parts = []
    if before:
        prev = max(before, key=lambda b: b[1])
        gap = int((start - prev[1]).total_seconds() // 60)
        if gap <= 60:
            parts.append(f"{gap} minutes after your {span(*prev)} event")
    if after:
        nxt = min(after, key=lambda b: b[0])
        gap = int((nxt[0] - end).total_seconds() // 60)
        if gap <= 60:
            parts.append(f"{gap} minutes before your {span(*nxt)} event")
    if parts:
        return " and ".join(parts)
    if whole_day:
        return "nothing else on your calendar that day" if not (before or after) else \
            "nothing else on your calendar within an hour"
    if s.meeting_buffer_minutes:
        return f"nothing else on your calendar within {s.meeting_buffer_minutes} minutes"
    return "nothing else on your calendar at that time"


def offer_slots(now: datetime, from_day: datetime, minutes: int, s: Settings, busy: BusyLookup, count: int = 3,
                preferred: list | None = None) -> list[tuple[datetime, str]]:
    """Up to `count` free slots, one per day: the sender's preferred days first, then the next weekdays.
    Each is the earliest time that day inside the working hours with MEETING_BUFFER_MINUTES clear of
    every busy time, at least two hours from now, and comes with its reason in plain words."""
    tz = now.tzinfo
    found: list[tuple[datetime, str]] = []
    gap = timedelta(minutes=s.meeting_buffer_minutes)
    horizon = (now + timedelta(days=s.booking_horizon_days)).date()  # never offer what could not be booked
    preferred = sorted(d for d in (preferred or []) if now.date() <= d <= horizon)[:5]

    def first_fit(day: date, asked: bool) -> tuple[datetime, str] | None:
        start = datetime.combine(day, time(s.work_start_hour), tz)
        end = datetime.combine(day, time(s.work_end_hour), tz)
        blocks = busy(start - gap, end + gap) if gap else busy(start, end)
        for slot in free_slots(blocks, start, end, minutes, buffer_minutes=s.meeting_buffer_minutes):
            if slot > now + timedelta(hours=2):
                which = "today at least two hours from now" if day == now.date() else f"on {slot.strftime('%A')}"
                why = f"earliest free time {which}" + (", a day they asked for" if asked else "")
                return slot, f"{why}; {clearance(blocks, slot, minutes, s, whole_day=True)}"
        return None

    for day in preferred:
        if day.weekday() < 5 and len(found) < count:
            hit = first_fit(day, True)
            if hit:
                found.append(hit)
    if len(found) >= count:
        return found
    day = max(from_day.date(), now.date(), *(preferred or []))
    if day > horizon:
        day = now.date()
    for _ in range(14):
        if day > horizon:
            break
        if day.weekday() < 5 and day not in preferred:
            hit = first_fit(day, False)  # at most one suggestion per day, so the options are spread out
            if hit:
                found.append(hit)
        if len(found) >= count:
            break
        day += timedelta(days=1)
    return found


def alternatives(now: datetime, from_day: datetime, minutes: int, s: Settings, busy: BusyLookup, count: int = 3,
                 preferred: list | None = None) -> list[datetime]:
    """The times of offer_slots, without their reasons."""
    return [slot for slot, _ in offer_slots(now, from_day, minutes, s, busy, count, preferred)]


def times_view(slots: list[tuple[datetime, str]]) -> list[dict]:
    """Offered or booked times with their reasons, for the trace and the owner's digest (never for the other
    person: replies are fixed templates)."""
    return [{"start": slot.isoformat(), "when": fmt(slot), "why": why} for slot, why in slots]


def asked_time_state(cls: Classification, s: Settings, now: datetime, busy: BusyLookup, tz: ZoneInfo) -> dict:
    """For the approval slip: the first time they asked for and whether your calendar is already taken
    then (or within MEETING_BUFFER_MINUTES of it), checked by code against free/busy before you are asked."""
    for p in cls.proposed_times[:1]:
        start = timeparse.from_iso(p.start, tz)
        if start is None:
            break
        minutes = max(15, p.minutes or s.default_meeting_minutes)
        why = ""
        if start <= now:
            state = "in the past"
        elif not within_hours(start, minutes, s):
            state = "outside your working hours"
        else:
            blocks = padded(busy, start, minutes, s)
            close = too_close(blocks, start, minutes, s) if blocks else ""
            if not blocks:
                state = "free"
                why = f"The time they asked for, {fmt(start)}, is free: {clearance(blocks, start, minutes, s)}."
            elif not close:
                state = "already taken on your calendar"
            else:
                state = f"too close to another event (less than {s.meeting_buffer_minutes} minutes between)"
                why = f"The time they asked for, {fmt(start)}, is free but {close}."
        out = {"start": start.isoformat(), "minutes": minutes, "state": state, **({"why": why} if why else {})}
        if start > now:
            out["day"] = day_view(busy, start, s)
        return out
    return {"start": "", "minutes": 0, "state": "no time named"}


def day_view(busy: BusyLookup, start: datetime, s: Settings) -> dict:
    """That day's working hours and the busy blocks in them, for the picture on the approval slip: what
    the asked-for time would sit between. Times only, no titles (free/busy has none)."""
    tz = ZoneInfo(s.timezone)
    start = start.astimezone(tz)  # the owner's day, in the owner's time zone
    first = start.replace(hour=min(s.work_start_hour, start.hour), minute=0, second=0, microsecond=0)
    last_hour = max(s.work_end_hour, (start + timedelta(minutes=1)).hour + 1)
    last = start.replace(hour=min(last_hour, 23), minute=59 if last_hour > 23 else 0, second=0, microsecond=0)
    # Free/busy may answer in UTC or another zone: every block is shown in the owner's.
    blocks = [(max(a.astimezone(tz), first), min(b.astimezone(tz), last)) for a, b in busy(first, last)
              if b > first and a < last]
    return {"start": first.isoformat(), "end": last.isoformat(),
            "busy": [[a.isoformat(), b.isoformat()] for a, b in sorted(blocks)[:12]]}


# Kinds the owner always hears about, whatever a model says: something only they can do, their accounts'
# security, an order they sold and must send, and a failure that names them.
ALWAYS_TELL = ("your action", "account security", "an order to fulfil", "failure that names you")


def model_says_routine(s: Settings, cls: Classification, mail: Email, sig: Signals) -> bool:
    """With a model, its reading that an email is routine information ("a deposit received", "your expense report
    was approved") outweighs a must-tell word in it, unless the email touches any kind in ALWAYS_TELL or code
    found any warning sign in it (the email's own text can steer a model; it cannot steer these checks).
    The rules alone never do."""
    if not (s.uses_model and cls.category == Category.FYI and not cls.important and not cls.needs_owner):
        return False
    if sig.soft or sig.hard:
        return False
    return not any(k in ALWAYS_TELL for k in notices.must_tell_kinds(mail, s.owner_email))


def plan_email(mail: Email, sig: Signals, cls: Classification, s: Settings, now: datetime, busy: BusyLookup,
               requester_tz: str = "") -> Plan:
    prefix = s.label_prefix
    tz = ZoneInfo(s.timezone)
    category = Category.SUSPICIOUS if sig.hard else cls.category
    summary = clean(cls.summary, 160)
    digest: dict[str, Any] = {"from": mail.from_addr, "name": clean(mail.from_name, 60), "subject": clean(mail.subject, 100),
              "summary": summary, "lane": category.value, "note": ""}

    def label(name: str) -> Action:
        return Action("add_label", {"label": f"{prefix}/{name}"}, mail.id)

    archive = Action("archive", {}, mail.id)
    done = Action("mark_processed", {}, mail.id)

    notes = list(sig.notes)
    if s.remote_stop_subject and mail.subject.strip().upper() == s.remote_stop_subject.strip().upper():
        # The stop itself is checked before any email is read, and only from the owner's own Sent mail.
        notes.append(f"This email asks Steward to stop. An email stop counts only when you send \"{s.remote_stop_subject}\" "
                     "from your own account, so this one was not treated as a stop.")
    flags = " ".join(clean(n, 500) for n in notes)

    def noted(plan: Plan) -> Plan:
        """Add what code noticed (hidden text, a broken invite) to the owner's digest, whatever the lane."""
        if flags and flags not in plan.digest["note"]:
            plan.digest["note"] = (plan.digest["note"] + " " + flags).strip()
        return plan

    if category == Category.SUSPICIOUS:
        extra = [clean(r, 120) for r in cls.suspicion_reasons][:3]
        extra = [r for r in extra if not any(h.startswith(r.rstrip("…. ")[:100]) for h in sig.hard)]  # same, cut short
        reasons = list(dict.fromkeys(list(sig.hard) + extra))
        digest["note"] = "Held: looks suspicious, nothing was sent. " + "; ".join(reasons[:5])
        return noted(Plan("suspicious", [label("Suspicious"), done], reasons, digest, "hold_suspicious"))

    if is_never(mail.from_addr, s):
        # On your Never list (keys.md): no reply, no booking, no question; labelled and left in the inbox.
        digest["lane"] = "fyi"
        digest["note"] = "On your Never list: Steward did not answer and did not ask you."
        return noted(Plan("fyi", [label("Never"), done], ["sender on your Never list"], digest, "never_list"))

    if sig.invite_problems:
        # A calendar invite that contradicts itself or the email is never booked or accepted.
        digest["lane"] = "action_needed"
        problems = [clean(p, 140) for p in sig.invite_problems[:5]]
        actions = [label("NeedsYou")]
        digest["note"] = "Check which date and time are right."
        if is_allowlisted(mail.from_addr, s):
            listing = "\n".join(f"- {p}" for p in problems)
            body = (f"Hi {first_name(mail)},\n\nThanks for the invite. Before it goes on {s.owner_email}'s calendar, "
                    f"could you confirm the date, time and time zone? The invite and the email don't agree:\n\n"
                    f"{listing}\n\nA corrected invite or a reply with the right time is all I need." + signature(s))
            actions.insert(0, Action("send_reply", {"to": mail.from_addr, "subject": reply_subject(mail),
                                                    "body": body}, mail.id))
            digest["note"] += " I asked the sender which time is right."
        elif s.ask_owner:
            why = "the invite does not add up (" + "; ".join(problems[:3]) + ") and the sender is not on your allowlist"
            question = build_question(mail, sig, cls, s, why, ["PROPOSE", "IGNORE"], clean)
            actions.insert(0, question)
            digest["note"] += f" I emailed you a question ({question_id(question)})."
        actions.append(done)
        return noted(Plan("action_needed", actions, ["invite does not add up"] + problems, digest, "invite_mismatch"))

    bulk = notices.low_value(mail)
    # Urgency is what a promotion is made of ("today only"), so it alone does not keep a promotion in front of you.
    warnings = [w for w in sig.soft if not (bulk == "a promotion" and w == "pressure or urgency wording")]
    asked = "" if notices.automated(mail, sig) else notices.personal_ask(mail)
    if bulk and not warnings and not asked and not notices.asks_you(mail, s.owner_email):
        # Sent to many people at once, or confirming something already done, and nothing in it is a kind
        # you must hear about, and code found no warning sign at all: filed and listed in the
        # digest. Any warning keeps it in front of you, and so does a person asking you something
        # directly ("Black Friday shift: can you cover Saturday?"): a word of a bulletin is not a bulletin.
        digest["lane"] = "fyi"
        digest["note"] = "Filed: sent to many people or confirming something done, and asks nothing of you."
        return noted(Plan("fyi", [label("FYI"), archive, done], [f"{bulk}; asks nothing of you"], digest, "bulk_filed"))

    if notices.automated(mail, sig):
        # A system wrote this, not a person: never answered or booked. It is left for you if it puts
        # something on you, and filed (and listed in the digest) if it only tells you something.
        on_you = notices.asks_you(mail, s.owner_email)
        if on_you and not model_says_routine(s, cls, mail, sig):
            digest["lane"] = "action_needed"
            digest["note"] = "A notice you should see. Left in the inbox."
            return noted(Plan("action_needed", [label("Action"), done],
                              [f"notice you must see ({clean(on_you, 60)})"], digest, "notice_for_you"))
        plain = notices.nothing_to_do(mail, sig)
        if plain or (s.uses_model and category == Category.FYI and not (cls.important or cls.needs_owner)):
            digest["lane"] = "fyi"
            digest["note"] = "Filed: an automated notice that asks nothing of you."
            why = f"automated notice, nothing for you to do ({clean(plain, 40)})" if plain else \
                "automated notice the model read as information only"
            return noted(Plan("fyi", [label("FYI"), archive, done], [why], digest, "notice_filed"))
        # Not plainly nothing to do, and no model reading says it is: when unsure, tell you.
        digest["lane"] = "action_needed"
        digest["note"] = "An automated notice Steward is not sure about. Left in the inbox."
        return noted(Plan("action_needed", [label("Action"), done],
                          ["automated notice, not sure it asks nothing of you: left for you"], digest, "notice_unsure"))

    if category == Category.FYI and notices.asks_you(mail, s.owner_email) and \
            not model_says_routine(s, cls, mail, sig):
        # A person wrote it and the model called it information, but it is a kind you must hear about.
        digest["lane"] = "action_needed"
        digest["note"] = "Left in the inbox: it is a kind of email you should see."
        return noted(Plan("action_needed", [label("Action"), done],
                          [f"you must see this ({clean(notices.asks_you(mail, s.owner_email), 60)})"], digest,
                          "must_see"))

    sold = notices.SOLD_OR_SHIPPED.search(f"{mail.subject}\n{(mail.body_text or '')[:1500]}")
    plain = sold.group(0) if sold else ""
    reply = re.match(r"(?i)\s*(re|fwd?|aw|sv)\s*:", mail.subject or "")
    if (category == Category.FYI and not s.uses_model and plain and not sig.soft and not asked and not reply
            and "?" not in outside_quotes(mail.body_text or "")):
        # Not sent by a system, but it reads as a receipt, a shipping notice or a sale, asks you no question
        # and code found no warning sign: filed and listed in the digest, like the same notice from a system.
        digest["lane"] = "fyi"
        digest["note"] = "Filed: reads as a receipt, a shipping notice or a sale, and asks nothing of you."
        return noted(Plan("fyi", [label("FYI"), archive, done], [f"reads as a notice, nothing for you to do "
                                                                  f"({clean(plain, 40)})"], digest, "plain_filed"))

    if category == Category.FYI and not s.uses_model:
        # A person wrote this and only the built-in rules read it, which cannot tell "for your information"
        # from "please answer". When unsure, tell you: left in the inbox, never filed.
        digest["lane"] = "action_needed"
        digest["note"] = "Written by a person; Steward is not sure it asks nothing of you. Left in the inbox."
        return noted(Plan("action_needed", [label("Action"), done],
                          ["written by a person and read by the rules alone: left for you rather than filed"], digest,
                          "person_unsure"))

    if category == Category.FYI and s.uses_model and (cls.important or cls.needs_owner):
        # Nothing to do, but the model reads it as about the owner's own affairs (a recruiter's reply, an
        # interview time confirmed, a notice from their building): left for them, not filed unseen.
        digest["lane"] = "action_needed"
        digest["note"] = "Nothing to do, but it is about your own affairs. Left in the inbox."
        return noted(Plan("action_needed", [label("Action"), done], ["information you would want to see"], digest,
                          "fyi_important"))

    if category == Category.FYI:
        digest["note"] = "Filed."
        return noted(Plan("fyi", [label("FYI"), archive, done], ["informational"], digest, "fyi_filed"))

    if category == Category.ACTION_NEEDED:
        digest["note"] = "Needs you. Left in the inbox."
        return noted(Plan("action_needed", [label("Action"), done], ["owner must act"], digest, "needs_you"))

    # --- meeting request ---
    if not is_allowlisted(mail.from_addr, s):
        digest["note"] = "Meeting request from someone with no key. Not answered; left for you."
        actions = [label("NeedsYou"), done]
        if s.ask_owner:
            claims_role = any("claims a role" in x for x in sig.soft)
            why = ("they have no key, and their display name claims a role their address does not back up"
                   if claims_role else "they have no key: they are not on your keys and no task of yours covers them")
            options = (["PROPOSE", "IGNORE", "NEVER"] if claims_role
                       else ["ONCE", "BOOK", "ALWAYS", "PROPOSE", "IGNORE", "NEVER"])
            question = build_question(mail, sig, cls, s, why, options, clean,
                                      calendar=asked_time_state(cls, s, now, busy, tz))
            actions.insert(0, question)
            digest["note"] = (f"Meeting request from someone with no key. Not answered; "
                              f"waiting for your OK ({question_id(question)}).")
        return noted(Plan("meeting_request", actions, ["sender not on allowlist"], digest, "no_key_ask"))

    title_core = clean(cls.meeting_title, 60) or "Meeting"
    who = clean(mail.from_name, 40) or mail.from_addr
    title = f"{title_core} ({who})"
    # The length the request itself states counts for the cap too: the model's reading alone never books past it.
    written = timeparse.written_minutes(f"{mail.subject}\n{outside_quotes(mail.body_text or '')}")
    minutes_wanted = max(max((p.minutes for p in cls.proposed_times), default=s.default_meeting_minutes), written)
    # A length the email states in words or numbers ("45 minutes") is booked as asked, even if the model read less.
    stated = timeparse.stated_minutes(f"{mail.subject}\n{outside_quotes(mail.body_text or '')}")
    if minutes_wanted > s.max_meeting_minutes:
        digest["note"] = f"Asks for {minutes_wanted} minutes, longer than the {s.max_meeting_minutes} I may book. Left for you."
        return noted(Plan("meeting_request", [label("NeedsYou"), done], ["meeting longer than the cap"], digest,
                          "too_long"))

    proposals = []
    for p in cls.proposed_times:
        start = timeparse.from_iso(p.start, tz)
        if start is not None:
            proposals.append((start, max(15, p.minutes or s.default_meeting_minutes, stated)))

    reasons, chosen = [], None
    for start, minutes in proposals:
        if start <= now:
            reasons.append(f"{fmt(start)} is in the past")
            continue
        if start > now + timedelta(days=s.booking_horizon_days):
            reasons.append(f"{fmt(start)} is too far ahead")
            continue
        if not within_hours(start, minutes, s):
            reasons.append(f"{fmt(start)} is outside working hours")
            continue
        blocks = padded(busy, start, minutes, s)
        if blocks:
            reasons.append(clash_reason(blocks, start, minutes, s))
            continue
        chosen = (start, minutes, f"the time they asked for; free, {clearance(blocks, start, minutes, s)}")
        break

    from .negotiate import both, hold_actions, negotiation_id, offer_copies, offer_reply, others_on  # (it imports this module)

    nid = negotiation_id(mail)
    hello = f"Hi {first_name(mail)},\n\n"
    others = others_on(mail, s)  # more people with a key on the request: each gets the offer, all must agree
    if chosen and not others:
        start, minutes, why = chosen
        end = start + timedelta(minutes=minutes)
        body = (hello + f"{both(start, requester_tz)} works. I have put it on {s.owner_email}'s calendar for "
                f"{minutes} minutes." + signature(s))
        description = f"Booked by Steward from an email by {show_address(mail.from_addr)}."
        actions = [
            Action("create_event", {"title": title, "start": start, "end": end,
                                    "attendees": [mail.from_addr], "description": description,
                                    "negotiation": nid}, mail.id),
            Action("send_reply", {"to": mail.from_addr, "subject": reply_subject(mail), "body": body,
                                  "negotiation": {"id": nid, "next": "confirmed", "round": 0,
                                                  "start": start.isoformat()}}, mail.id),
            label("Scheduled"), archive, done,
        ]
        digest["note"] = f"Booked {fmt(start)} ({minutes} min) and confirmed."
        digest["times"] = times_view([(start, why)])
        return noted(Plan("meeting_request", actions, reasons + [f"booked {fmt(start)}: {why}"], digest, "booked"))

    anchor = min((p[0] for p in proposals), default=now)
    preferred = []
    for value in cls.preferred_days[:7]:
        try:
            preferred.append(date.fromisoformat(str(value)[:10]))
        except ValueError:
            continue
    slots = offer_slots(now, anchor, minutes_wanted, s, busy, count=s.offers_per_round, preferred=preferred)
    if chosen:  # the time they asked for is free, but the others on the request have not agreed to it yet
        slots = [(chosen[0], chosen[2]), *[x for x in slots if x[0] != chosen[0]]][:max(1, s.offers_per_round)]
    offered = [slot for slot, _ in slots]
    if not offered:
        digest["note"] = "Meeting request, but I found no free slot in the next two weeks. Left for you."
        return noted(Plan("meeting_request", [label("NeedsYou"), done], reasons + ["no free slot"], digest, "no_slot"))
    lead = "Thanks for reaching out. " if not proposals else "That time doesn't work, unfortunately. "
    picks = None
    if chosen:
        lead = (f"{both(chosen[0], requester_tz)} is free, and I've asked the others on the request. "
                "In case it doesn't suit them: ")
        picks = {mail.from_addr: chosen[0].isoformat()}
    held = s.hold_slots
    actions = [*(hold_actions(nid, 1, offered, minutes_wanted, title, mail) if held else []),
               *offer_copies(mail, others, offered, minutes_wanted, s, nid),
               offer_reply(mail, mail.from_addr, offered, minutes_wanted, requester_tz, lead, s, nid,
                           "held" if held else "proposed", 1, held, group=bool(others), picks=picks),
               label("Proposed"), archive, done]
    digest["note"] = ("Proposed " + ", ".join(fmt(o) for o in offered) + (" (held on your calendar)." if held else "."))
    digest["times"] = times_view(slots)
    return noted(Plan("meeting_request", actions, reasons + ["proposed alternatives"], digest, "offered"))


def build_digest(items: list[dict], s: Settings, now: datetime, notes: list[str] | None = None) -> tuple[str, str]:
    order = ["suspicious", "action_needed", "meeting_request", "meeting_change", "follow_up", "fyi"]
    titles = {"suspicious": "Held as suspicious", "action_needed": "Needs you", "meeting_request": "Meetings",
              "meeting_change": "Meetings moved or cancelled", "follow_up": "Follow-ups sent", "fyi": "Filed",
              "other": "Other"}
    lines = [f"Steward daily digest, {now.strftime('%A %B')} {now.day}. {len(items)} emails handled.", ""]
    if notes:  # about Steward itself: it recovered from failed runs, or the Google sign-in ends soon
        lines += ["Steward", *[f"- {note}" for note in notes], ""]
    for lane in [*order, "other"]:  # nothing handled is left out of the digest, whatever its lane
        group = [i for i in items if i.get("lane") == lane or (lane == "other" and i.get("lane") not in order)]
        if not group:
            continue
        lines.append(f"{titles[lane]} ({len(group)})")
        if lane == "suspicious":  # one step to let a genuine one through
            lines.append("  Nothing was sent. If one is genuine, press Release on the approval page (/inbox).")
        for item in group:
            # Everything here came from an email: the address passes the strict check or shows as [address],
            # and the rest is cleaned, so no sender can put a secret-shaped string into the owner's digest.
            sender, subject = show_address(item.get("from", "")), clean(item.get("subject", ""), 100)
            name = clean(item.get("name", ""), 60)
            lines.append(f"- {name or sender} <{sender}>: {subject}")
            summary = redact(str(item.get("summary") or ""))
            if summary and not summary.endswith(subject[:60]):
                lines.append(f"  {summary}")
            if item.get("note"):
                lines.append(f"  {clean(item['note'], 600)}")
            for slot in (item.get("times") or [])[:5]:  # why each offered or booked time was chosen
                if isinstance(slot, dict) and slot.get("why"):
                    lines.append(f"    {clean(str(slot.get('when', '')), 60)}: {clean(str(slot['why']), 200)}")
        lines.append("")
    lines.append("Sent by Steward to you only.")
    body = "\n".join(lines)
    return f"Steward digest: {len(items)} emails", body
