"""Scheduling negotiated to closure: one state machine per meeting request.

Every meeting request Steward answers gets a record in the ledger (`negotiations`) that lives
until the request is settled, across as many runs as it takes:

    new -> proposed -> held -> confirmed -> closed
                   \\-> declined | expired | cancelled

| From | Event | To | What Steward does |
|---|---|---|---|
| new | the proposed time is free | confirmed | books it, confirms |
| new | no free time proposed | held | offers free times and holds each one on the calendar (tentative, no guests) |
| held | they pick a held time ("the second one", or the time itself) | confirmed | turns that hold into the meeting, releases the other holds |
| held | they counter with a free time | confirmed | releases the holds, books their time |
| held | "none of those work", or their time is busy | held (next round) | releases the holds, holds new times, offers them |
| held | the round cap is reached | closed (handed to the owner) | releases the holds, tells them the owner will be in touch |
| held | they no longer want to meet | declined | releases the holds, says thanks |
| held | no answer for `FOLLOW_UP_HOURS` | held | one follow-up, never a second |
| held | no answer for `HOLD_EXPIRY_HOURS` | expired | releases the holds |
| confirmed | they ask to move or cancel (same thread) | confirmed / cancelled | moves or cancels that event only |
| confirmed | the meeting has ended | closed | nothing to send |

Several people: when others on the request (To or Cc) hold a key in their own name (not a domain key, so a
mailing list or an alias never qualifies), each gets the offer
in a message of their own, with no one else's name or address in it. Each pick is noted in `picks`; the time
is booked, and everyone invited, only once every one of them has picked the same time. A free time one of
them names becomes one more offered time, and the others are asked about it.

Code decides every transition. The model says only which offered time they picked (if any),
which exact times they named, and whether "none work" or they decline. A hold is an event on
the owner's calendar that invites no one and is marked as Steward's own, so the guard lets
Steward confirm or release it and nothing else on the calendar. Holds are placed with
`sendUpdates=none`; the only thing the other person ever receives is the guarded reply.

`HOLD_SLOTS=false` offers times without holding them (state `proposed`); everything else is the same.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from . import timeparse
from .backends import event_id_for
from .config import Settings
from .guard import has_personal_key, is_allowlisted
from .models import Action, Category, Classification, Email
from .policy import (BusyLookup, Plan, clash_reason, clean, clearance, first_name, fmt, offer_slots, padded,
                     reply_subject, signature, times_view, within_hours)
from .signals import Signals

if TYPE_CHECKING:
    from .ledger import Ledger

OPEN = ("new", "proposed", "held")
TERMINAL = ("closed", "declined", "expired", "cancelled")

# Time zones the requester's email can name, and what common UTC offsets most likely mean.
ZONE_WORDS = [
    (r"\b(ET|EST|EDT|Eastern)\b", "America/New_York"), (r"\b(CT|CST|CDT|Central)\b", "America/Chicago"),
    (r"\b(MT|MST|MDT|Mountain)\b", "America/Denver"), (r"\b(PT|PST|PDT|Pacific)\b", "America/Los_Angeles"),
    (r"\b(GMT|BST|UK time|London)\b", "Europe/London"), (r"\b(CET|CEST|Berlin|Paris)\b", "Europe/Berlin"),
    (r"\b(IST|India)\b", "Asia/Kolkata"), (r"\b(SGT|Singapore)\b", "Asia/Singapore"),
    (r"\b(JST|Tokyo)\b", "Asia/Tokyo"), (r"\b(AEST|AEDT|Sydney)\b", "Australia/Sydney"),
]
OFFSET_ZONES = {-300: "America/New_York", -240: "America/New_York", -360: "America/Chicago",
                -420: "America/Denver", -480: "America/Los_Angeles", 0: "Europe/London", 60: "Europe/Berlin",
                120: "Europe/Berlin", 330: "Asia/Kolkata", 480: "Asia/Singapore", 540: "Asia/Tokyo",
                600: "Australia/Sydney", 660: "Australia/Sydney"}


def negotiation_id(mail: Email) -> str:
    return "n-" + event_id_for("negotiation|" + (mail.message_id or mail.id))[:16]


def requester_zone(mail: Email, owner_tz: str) -> str:
    """The time zone the requester most likely lives in, or "" if it is the owner's or unknown.
    Named zones in their own words win over the offset in the Date header."""
    from .llm import unquoted

    text = unquoted(mail.body_text or "")[:2000]
    zone = ""
    for pattern, name in ZONE_WORDS:
        if re.search(pattern, text):
            zone = name
            break
    offset = mail.date.utcoffset() if mail.date is not None else None
    if not zone and offset is not None:
        zone = OFFSET_ZONES.get(int(offset.total_seconds() // 60), "")
    if not zone:
        return ""
    probe = datetime(2026, 1, 15, 12, tzinfo=ZoneInfo(owner_tz))
    same = all(probe.replace(month=m).astimezone(ZoneInfo(zone)).utcoffset()
               == probe.replace(month=m).utcoffset() for m in (1, 7))
    return "" if same else zone


def both(dt: datetime, zone: str) -> str:
    """The time in the owner's zone, and in the requester's when it differs."""
    if not zone:
        return fmt(dt)
    other = dt.astimezone(ZoneInfo(zone))
    hour = other.hour % 12 or 12
    day = "" if other.date() == dt.date() else f"{other.strftime('%a')} "
    return f"{fmt(dt)} ({day}{hour}:{other.minute:02d} {other.strftime('%p %Z')} for you)".replace(":00 ", " ")


def participants(mail: Email, s: Settings) -> list[str]:
    """Who may answer in this negotiation: the sender, plus allowlisted people on the request."""
    people = [mail.from_addr]
    for address in [*mail.to, *mail.cc]:
        address = address.lower().strip()
        if address and address != s.owner_email and address not in people and is_allowlisted(address, s):
            people.append(address)
    return people[:5]


def hold_title(title: str) -> str:
    return f"Hold: {title} (Steward, tentative)"


def hold_actions(nid: str, round_no: int, options: list[datetime], minutes: int, title: str,
                 mail: Email) -> list[Action]:
    return [Action("place_hold", {"negotiation": nid, "round": round_no, "start": o,
                                  "end": o + timedelta(minutes=minutes), "title": hold_title(title)}, mail.id)
            for o in options]


GROUP_CLOSE = "and I'll book it once everyone on the request has picked the same time."


def offer_reply(mail: Email, to: str, options: list[datetime], minutes: int, zone: str, lead: str, s: Settings,
                nid: str, next_state: str, round_no: int, held: bool, group: bool = False,
                picks: dict | None = None) -> Action:
    listing = "\n".join(f"- {both(o, zone)}" for o in options)
    hold_line = "I'm holding these on the calendar for you. " if held else ""
    close = GROUP_CLOSE if group else "and I'll book it."
    body = (f"Hi {first_name(mail)},\n\n{lead}Here are some times that are free for {minutes} minutes:\n\n"
            f"{listing}\n\n{hold_line}Reply with the one that suits you (\"the second one works\" is fine) "
            f"{close}" + signature(s))
    return Action("send_reply", {"to": to, "subject": reply_subject(mail), "body": body,
                                 "negotiation": {"id": nid, "next": next_state, "round": round_no,
                                                 "offers": [o.isoformat() for o in options],
                                                 "minutes": minutes, **({"picks": dict(picks or {})} if group else {})}}, mail.id)


def others_on(mail: Email, s: Settings) -> list[str]:
    """The other people on a request who hold a key of their own: they get the same offer as the sender."""
    return [p for p in participants(mail, s)[1:] if has_personal_key(p, s)]


def copy_to(mail: Email, to: str, text: str, s: Settings, nid: str) -> Action:
    """The same news for another person on the request. No addresses of the others go in it."""
    return Action("send_reply", {"to": to, "subject": reply_subject(mail), "body": f"Hi,\n\n{text}" + signature(s),
                                 "negotiation": {"id": nid, "copy": True}}, mail.id)


def offer_copies(mail: Email, people: list[str], options: list[datetime], minutes: int, s: Settings,
                 nid: str) -> list[Action]:
    listing = "\n".join(f"- {both(o, '')}" for o in options)
    text = (f"You are on a request to meet for {minutes} minutes. These times are free:\n\n{listing}\n\n"
            f"Reply with the one that suits you {GROUP_CLOSE}")
    return [copy_to(mail, p, text, s, nid) for p in people]


def view(key: str, record: dict) -> dict:
    """What of a negotiation the next decision depends on (kept in the trace, so replay can check it)."""
    return {"id": key, "state": record.get("state", ""), "sender": record.get("sender", ""),
            "participants": list(record.get("participants", [])), "approved": list(record.get("approved", [])),
            "title": record.get("title", "Meeting"), "minutes": int(record.get("minutes", 30)),
            "round": int(record.get("round", 1)), "offers": list(record.get("offers", [])),
            "holds": [dict(h) for h in record.get("holds", [])], "requester_tz": record.get("requester_tz", ""),
            **({"picks": dict(record["picks"])} if record.get("picks") else {})}


def _busy_except(busy: BusyLookup, spans: set[tuple[str, str]]) -> BusyLookup:
    def lookup(start: datetime, end: datetime):
        return [b for b in busy(start, end) if (b[0].isoformat(), b[1].isoformat()) not in spans]
    return lookup


def plan_negotiation(mail: Email, sig: Signals, cls: Classification, v: dict, s: Settings, now: datetime,
                     busy: BusyLookup) -> Plan | None:
    """A reply in the thread of an open negotiation. None means: plan the email as usual."""
    if v.get("state") not in ("proposed", "held") or sig.hard or cls.category == Category.SUSPICIOUS:
        return None  # suspicious replies are held; the holds stay until they expire
    tz = ZoneInfo(s.timezone)
    nid, minutes, zone, round_no = v["id"], v["minutes"], v.get("requester_tz", ""), v["round"]
    holds = v["holds"]
    who = mail.from_addr
    prefix = s.label_prefix
    digest: dict[str, Any] = {"from": who, "name": clean(mail.from_name, 60), "subject": clean(mail.subject, 100),
              "summary": clean(cls.summary, 160), "lane": "negotiation", "note": ""}

    def label(name: str) -> Action:
        return Action("add_label", {"label": f"{prefix}/{name}"}, mail.id)

    def reply(body: str, next_state: str, **extra) -> Action:
        return Action("send_reply", {"to": who, "subject": reply_subject(mail), "body": body,
                                     "negotiation": {"id": nid, "next": next_state, "round": round_no, **extra}},
                      mail.id)

    def release(reason: str, keep: str = "") -> list[Action]:
        return [Action("release_hold", {"negotiation": nid, "event_id": h["event_id"], "reason": reason}, mail.id)
                for h in holds if h["event_id"] != keep]

    archive, done = Action("archive", {}, mail.id), Action("mark_processed", {}, mail.id)
    hello = f"Hi {first_name(mail)},\n\n"
    may_answer = who in v["participants"] and (is_allowlisted(who, s) or who in v.get("approved", []))
    if not may_answer:
        digest["lane"] = "action_needed"
        digest["note"] = "Replied in a scheduling thread but may not settle it; changed nothing. Left for you."
        return Plan("action_needed", [label("NeedsYou"), done], ["reply from someone who may not settle it"], digest)
    attendees = [p for p in v["participants"] if is_allowlisted(p, s) or p in v.get("approved", [])]
    owner_title = f"{v['title']}"
    description = f"Booked by Steward from an email thread with {', '.join(attendees)}."
    # More than one person with a key on the request: everyone gets the news, and a time is booked only
    # once every one of them has picked it.
    deciders = [p for p in attendees if p == v.get("sender") or has_personal_key(p, s)]
    if who not in deciders:
        deciders.append(who)
    others = [p for p in deciders if p != who]
    group = bool(others)
    picks = {p: t for p, t in dict(v.get("picks") or {}).items() if p in deciders}
    name = first_name(mail)
    name = "Someone on the request" if name == "there" else name

    def tell(text: str) -> list[Action]:
        return [copy_to(mail, p, text, s, nid) for p in others]

    # 1. They no longer want to meet.
    if cls.reply_intent == "decline" or cls.meeting_change == "cancel":
        body = hello + "No problem, thanks for letting me know. I've released the times I was holding." + signature(s)
        digest["note"] = "They no longer need the meeting; released the held times."
        return Plan("negotiation", [*release("declined"), *tell(f"{name} no longer needs this meeting, so I've "
                                                                 "released the times I was holding."),
                                    reply(body, "declined"), label("Scheduled"), archive, done],
                    ["declined"], digest)

    offers = [t for t in (timeparse.from_iso(o, tz) for o in v["offers"]) if t is not None]
    named = [t for t in (timeparse.from_iso(p.start, tz) for p in cls.proposed_times) if t is not None]
    pick = None
    if cls.picked_option == 9 and offers:
        pick = offers[-1]
    elif 1 <= cls.picked_option <= len(offers):
        pick = offers[cls.picked_option - 1]
    else:
        pick = next((t for t in named if t in offers), None)
    reasons: list[str] = []
    if pick is not None and pick <= now + timedelta(minutes=5):
        reasons.append(f"{fmt(pick)} has already passed")
        pick = None

    # 2a. Several people must agree: note this person's pick and wait until every pick is the same time.
    if pick is not None and group:
        picks[who] = pick.isoformat()
        waiting = [p for p in deciders if picks.get(p) != pick.isoformat()]
        if waiting:
            body = (hello + f"Noted: {both(pick, zone)} works for you. I'll book it once everyone on the request "
                    "has picked it too." + signature(s))
            digest["note"] = (f"{len(deciders) - len(waiting)} of {len(deciders)} picked {fmt(pick)}; "
                              "waiting for the rest before booking.")
            asks = [copy_to(mail, p, f"{name} picked {both(pick, '')}. Does that time work for you too? Reply "
                                      "with that time, or with another one from the list.", s, nid) for p in waiting]
            return Plan("negotiation", [*asks, reply(body, v["state"], picks=picks), label("Proposed"), archive, done],
                        reasons + [f"{who} picked {fmt(pick)}; waiting for {len(waiting)} more"], digest)

    # 2. They picked one of the offered times (and so has everyone else who has to).
    if pick is not None:
        end = pick + timedelta(minutes=minutes)
        hold = next((h for h in holds if h["start"] == pick.isoformat()), None)
        body = (hello + f"Booked: {both(pick, zone)} for {minutes} minutes. It's on {s.owner_email}'s calendar"
                + (" and I've released the other times." if len(holds) > 1 else ".") + signature(s))
        digest["note"] = f"Booked {fmt(pick)} ({minutes} min), the time they picked (round {round_no})."
        digest["times"] = times_view([(pick, "the time they picked from the ones offered (held for them until now)"
                                       if hold else "the time they picked from the ones offered")])
        if hold:
            book = Action("confirm_hold", {"negotiation": nid, "event_id": hold["event_id"], "start": pick, "end": end,
                                           "title": owner_title, "attendees": attendees,
                                           "description": description}, mail.id)
            steps = [book, *release("picked another", keep=hold["event_id"])]
        else:
            steps = [Action("create_event", {"title": owner_title, "start": pick, "end": end, "attendees": attendees,
                                             "description": description, "negotiation": nid}, mail.id)]
        booked = tell(f"Booked: {both(pick, '')} for {minutes} minutes. Everyone on the request picked it.")
        return Plan("negotiation", [*steps, *booked,
                                    reply(body, "confirmed", start=pick.isoformat(), end=end.isoformat()),
                                    label("Scheduled"), archive, done], reasons + [f"picked {fmt(pick)}"], digest)

    # 3. They countered with a time of their own.
    own = {(h["start"], h["end"]) for h in holds}
    free = _busy_except(busy, own)
    for start in named:
        if start <= now:
            reasons.append(f"{fmt(start)} is in the past")
        elif start > now + timedelta(days=s.booking_horizon_days):
            reasons.append(f"{fmt(start)} is too far ahead")
        elif not within_hours(start, minutes, s):
            reasons.append(f"{fmt(start)} is outside working hours")
        elif padded(free, start, minutes, s):
            reasons.append(clash_reason(padded(free, start, minutes, s), start, minutes, s))
        elif group and round_no >= s.max_rounds:
            reasons.append(f"{fmt(start)} is free, but this is round {round_no} of {s.max_rounds}")
        elif group:  # a free time of their own becomes one more offered time, and their pick; the rest are asked
            picks[who] = start.isoformat()
            body = (hello + f"{both(start, zone)} is free. I've asked the others on the request and will book it "
                    "once everyone has picked it." + signature(s))
            digest["note"] = f"They suggested {fmt(start)}; it is free, so I asked the others (round {round_no})."
            asks = tell(f"{name} suggests {both(start, '')}, and it is free. Does that time work for you? Reply "
                        "with that time, or with another one from the list.")
            keep = (hold_actions(nid, round_no + 1, [start], minutes, v.get("title") or clean(mail.subject, 80), mail)
                    if s.hold_slots else [])
            return Plan("negotiation", [*keep, *asks, reply(body, v["state"], picks=picks, add_offer=start.isoformat(),
                                                             round=round_no + 1), label("Proposed"), archive, done],
                        reasons + [f"counter-offer {fmt(start)}: asked the others"], digest)
        else:
            end = start + timedelta(minutes=minutes)
            body = (hello + f"{both(start, zone)} works. I've booked it for {minutes} minutes and released the "
                    "other times." + signature(s))
            digest["note"] = f"They suggested {fmt(start)} instead; it was free, so I booked it (round {round_no})."
            digest["times"] = times_view([(start, f"the time they named; free, {clearance([], start, minutes, s)}")])
            return Plan("negotiation", [*release("they named another time"),
                                        Action("create_event", {"title": owner_title, "start": start, "end": end,
                                                                "attendees": attendees, "description": description,
                                                                "negotiation": nid}, mail.id),
                                        reply(body, "confirmed", start=start.isoformat(), end=end.isoformat()),
                                        label("Scheduled"), archive, done],
                        reasons + [f"counter-offer {fmt(start)} booked"], digest)

    # 4. Nothing settled. A plain "thanks, I'll check" changes nothing.
    if not named and cls.reply_intent != "none_work":
        digest["note"] = "Replied without picking a time; the offered times are still held."
        noted = Action("mark_processed", {"negotiation": {"id": nid, "next": v["state"], "replied": True}}, mail.id)
        return Plan("negotiation", [label("Proposed"), noted], ["reply without a choice"], digest)

    # 5. None of the times work, or their time is busy: another round, unless the cap is reached.
    preferred = []
    for value in cls.preferred_days[:7]:
        try:
            preferred.append(date.fromisoformat(str(value)[:10]))
        except ValueError:
            continue
    anchor = max(named, default=max(offers, default=now))
    slots = [] if round_no >= s.max_rounds else offer_slots(now, anchor, minutes, s, busy,
                                                            count=s.offers_per_round, preferred=preferred)
    options = [slot for slot, _ in slots]
    if not options:
        why = (f"after {round_no} rounds" if round_no >= s.max_rounds else "and I found no other free time")
        body = (hello + f"Sorry we haven't found a time yet. I'll ask {s.owner_email} to reach out to you directly "
                "to set it up." + signature(s))
        digest["lane"] = "action_needed"
        digest["note"] = f"No time agreed {why}; released the holds and told them you'll reach out. Over to you."
        return Plan("negotiation", [*release("handed to the owner"),
                                    *tell(f"We haven't found a time that suits everyone. {s.owner_email} will reach "
                                          "out directly to set it up."),
                                    reply(body, "closed", outcome="handed to the owner"),
                                    label("NeedsYou"), done], reasons + [f"no agreement {why}"], digest)
    lead = "That time is taken, unfortunately. " if named else "No problem. "
    held = s.hold_slots
    steps = [*release("new round")] + (hold_actions(nid, round_no + 1, options, minutes, v["title"], mail) if held else [])
    digest["note"] = (f"Round {round_no + 1}: offered " + ", ".join(fmt(o) for o in options) + ".")
    digest["times"] = times_view(slots)
    return Plan("negotiation", [*steps, *offer_copies(mail, others, options, minutes, s, nid),
                                offer_reply(mail, who, options, minutes, zone, lead, s, nid,
                                            "held" if held else "proposed", round_no + 1, held, group=group),
                                label("Proposed"), archive, done], reasons + [f"round {round_no + 1}"], digest)


# --- bookkeeping after the sends really went out ------------------------------------------------
def transition(record: dict, to: str, at: str, **info: object) -> None:
    if record.get("state") != to:
        record["state"] = to
        record.setdefault("history", []).append({"state": to, "at": at, **info})


def new_record(mail: Email, s: Settings, at: str, zone: str, approved: list[str]) -> dict:
    return {"state": "new", "history": [{"state": "new", "at": at}], "sender": mail.from_addr,
            "participants": participants(mail, s), "approved": approved,
            "original_message_id": mail.message_id, "reply_message_id": "", "thread_ids": [],
            "gmail_thread": mail.thread_id if mail.thread_id != mail.id else "", "email_id": mail.id,
            "subject": reply_subject(mail), "title": "Meeting", "minutes": s.default_meeting_minutes,
            "round": 0, "offers": [], "holds": [], "follow_ups": 0, "requester_tz": zone, "at": at}


def apply(ledger: Ledger, actions: list[Action], mail: Email, lane: str, at: str, s: Settings, zone: str = "",
          approved: list[str] | None = None) -> None:
    """Update the negotiation from what really happened (only `done` steps count)."""
    done = [a for a in actions if a.status == "done"]
    touched = [a for a in actions if isinstance(a.args.get("negotiation"), (str, dict))]
    if not touched:
        return
    first = touched[0].args["negotiation"]
    nid = first["id"] if isinstance(first, dict) else first
    record = ledger.negotiations.get(nid)
    if record is None:
        if not done:
            return
        record = ledger.negotiations[nid] = new_record(mail, s, at, zone, approved or [])
    for a in done:
        if a.tool == "place_hold":
            event_id = (a.result or {}).get("event_id", "")
            record["holds"].append({"event_id": event_id, "start": a.args["start"].isoformat(),
                                    "end": a.args["end"].isoformat()})
            record["title"] = a.args["title"].removeprefix("Hold: ").removesuffix(" (Steward, tentative)")
        elif a.tool == "release_hold":
            record["holds"] = [h for h in record["holds"] if h["event_id"] != a.args["event_id"]]
            record.setdefault("released", []).append({"event_id": a.args["event_id"], "reason": a.args.get("reason", ""),
                                                      "at": at})
        elif a.tool in ("confirm_hold", "create_event"):
            event_id = (a.result or {}).get("event_id", "") or a.args.get("event_id", "")
            record["event_id"] = event_id
            record["holds"] = [h for h in record["holds"] if h["event_id"] != event_id]
            if a.tool == "create_event":
                record["title"] = a.args["title"]
            ledger.bookings[event_id] = {"sender": record["sender"], "negotiation": nid, "status": "active",
                                         "start": a.args["start"].isoformat(), "end": a.args["end"].isoformat(),
                                         "original_message_id": record["original_message_id"],
                                         "reply_message_id": "", "thread_ids": [],
                                         "gmail_thread": record.get("gmail_thread", ""),
                                         "email_id": record.get("email_id", ""), "subject": record["subject"],
                                         "at": at}
    reply = next((a for a in done if a.tool == "send_reply" and isinstance(a.args.get("negotiation"), dict)
                  and not a.args["negotiation"].get("copy")), None)
    if reply is not None:
        info = reply.args["negotiation"]
        if "picks" in info:  # several people must agree: who has picked which time so far
            record["picks"] = dict(info["picks"])
        if info.get("add_offer") and info["add_offer"] not in record.get("offers", []):
            record.setdefault("offers", []).append(info["add_offer"])
            record["round"] = max(int(record.get("round", 1)), int(info.get("round", 1)))  # a counter-offer is a round
        reply_id = (reply.result or {}).get("message_id", "")
        if not record.get("reply_message_id"):
            record["reply_message_id"] = reply_id
        if reply_id:
            record.setdefault("thread_ids", []).append(reply_id)
        if lane == "negotiation" and mail.id != record.get("email_id"):
            record.setdefault("answered_by", []).append({"from": mail.from_addr, "email": mail.id, "at": at})
        if "offers" in info:
            record.update(offers=info["offers"], round=info["round"], minutes=info["minutes"], offered_at=at,
                          follow_ups=0)
            if record.get("state") in ("held", "proposed") and info["next"] in ("held", "proposed"):
                record.setdefault("history", []).append({"state": info["next"], "at": at, "round": info["round"]})
        if info["next"] == "held" and record.get("state") == "new":
            transition(record, "proposed", at, round=info["round"])
        extra = {k: info[k] for k in ("round", "outcome", "start") if k in info}
        transition(record, info["next"], at, **extra)
        if info["next"] == "confirmed" and record.get("event_id") in ledger.bookings:
            booking = ledger.bookings[record["event_id"]]
            booking["reply_message_id"] = reply_id
            booking["thread_ids"] = list(dict.fromkeys([*record.get("thread_ids", []), reply_id]))
        if info.get("outcome"):
            record["outcome"] = info["outcome"]
    elif any(a.tool == "mark_processed" and isinstance(a.args.get("negotiation"), dict)
             and a.args["negotiation"].get("replied") for a in done):
        record["no_follow_up"] = "they replied"  # no nudge once they answered, even without a choice
        record.setdefault("answered_by", []).append({"from": mail.from_addr, "email": mail.id, "at": at})
    elif lane == "negotiation_expiry" and done and not record["holds"]:
        transition(record, "expired", at)
    ledger.save()


def due_expiries(negotiations: dict, now_utc: datetime, hours: int) -> list[tuple[str, dict]]:
    """Open negotiations whose offer went unanswered too long (or whose first reply never went out)."""
    due = []
    for key, record in negotiations.items():
        if record.get("state") not in OPEN or not record.get("holds"):
            continue
        try:
            since = datetime.fromisoformat(record.get("offered_at") or record.get("at", ""))
        except ValueError:
            continue
        if record.get("state") == "new" or record.get("revoked") or now_utc - since >= timedelta(hours=hours):
            due.append((key, record))
    return due


def expiry_mail(key: str, record: dict) -> Email:
    """The negotiation's thread, rebuilt from the ledger (no text from any email is reused)."""
    return Email(id="expiry:" + key, thread_id=record.get("gmail_thread") or "expiry:" + key,
                 from_addr=record.get("sender", ""), from_name="", to=[], cc=[], reply_to=[],
                 subject=record.get("subject", ""), date=None, message_id=record.get("reply_message_id", ""),
                 references="", body_text="")


def plan_expiry(key: str, record: dict, s: Settings) -> Plan:
    mail = expiry_mail(key, record)
    why = ("you stopped the task, so mail and calendar go together" if record.get("revoked")
           else "its first reply never went out" if record.get("state") == "new"
           else f"no answer for {s.hold_expiry_hours} hours")
    actions = [Action("release_hold", {"negotiation": key, "event_id": h["event_id"], "reason": "expired"}, mail.id)
               for h in record.get("holds", [])]
    digest: dict[str, Any] = {"from": record.get("sender", ""), "name": "", "subject": clean(record.get("subject", ""), 100),
              "summary": "Times I offered got no answer.", "lane": "follow_up",
              "note": f"Released {len(actions)} held time(s): {why}."}
    return Plan("negotiation_expiry", actions, [why], digest)


def close_finished(ledger: Ledger, now_utc: datetime) -> list[str]:
    """Confirmed meetings that have ended are closed; cancelled bookings close their negotiation."""
    closed = []
    at = now_utc.isoformat(timespec="seconds")
    for key, record in ledger.negotiations.items():
        if record.get("state") != "confirmed":
            continue
        booking = ledger.bookings.get(record.get("event_id", ""), {})
        if booking.get("status") == "cancelled":
            transition(record, "cancelled", at)
            closed.append(key)
            continue
        try:
            end = datetime.fromisoformat(booking.get("end", ""))
        except ValueError:
            continue
        if end <= now_utc:
            transition(record, "closed", at, outcome="met")
            record["outcome"] = "met"
            closed.append(key)
    if closed:
        ledger.save()
    return closed
