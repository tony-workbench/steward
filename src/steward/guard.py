"""Guardrails, enforced in code before every side effect.

The executor calls `Guard.check(action)` for every planned action and runs the
action only if the result is allowed. The prompt is not part of this: even a
model that has been fully taken over by an email can only produce a
`Classification`, and every action built from it still has to pass here.
"""

from __future__ import annotations

from collections.abc import Callable

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import grants, planlink
from .config import Settings
from .models import Action, Email
from .redact import find_canaries, find_secrets, find_urls

WORK_BLOCKS_PER_RUN = 12  # Plan Calendar working blocks added at the owner's click (planlink.py)
WORK_BLOCK_HOURS = (8, 22)  # the hours Plan Calendar plans in, on the owner's clock
WORK_BLOCK_MAX_MINUTES = 240
WORK_BLOCK_DAYS = 21
ASK_MAX_PER_RUN = 3  # answers to the owner's STEWARD ASK emails in one run (ask_steward.py)

EMAIL_ADDR = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
MAX_BODY_CHARS = 2500

# The whole action policy in one table: every tool the agent has, who it may reach, its cap and
# the rules `Guard.check` applies. Anything not in POLICY is refused (deny by default); DENIED
# names the tools an email or a model is most likely to ask for, with the reason the refusal gives.
POLICY = {
    "send_reply": {"reaches": "the sender of the email, if allowlisted (or approved by the owner); scheduling news also to people on the same request who hold a key in their own name",
                   "cap": "max_sends_per_run, one reply per email, max_sends_per_minute, max_replies_per_person_per_day",
                   "rules": "reply_to_sender_only, single_recipient, recipient_allowlist, no_reply_to_suspicious, "
                            "outgoing_content_scan, body_too_long, follow_up_once, person_day_cap"},
    "send_to_owner": {"reaches": "the owner only", "cap": "one digest per run, and up to 3 answers to STEWARD ASK",
                      "rules": "digest_owner_only, answer_cap, outgoing_content_scan"},
    "ask_owner": {"reaches": "the owner only", "cap": "max_questions_per_run",
                  "rules": "question_owner_only, outgoing_content_scan, body_too_long"},
    "create_event": {"reaches": "the sender and the owner as attendees (in a negotiation: its allowlisted "
                                "participants)", "cap": "max_events_per_run",
                     "rules": "event_needs_meeting_request, attendees_sender_only, recipient_allowlist, working_hours, "
                              "event_length, event_in_past, event_too_far, outgoing_content_scan"},
    "place_hold": {"reaches": "the owner's calendar only (tentative, no guests, no notifications)",
                   "cap": "max_holds_per_run",
                   "rules": "hold_needs_meeting_request, hold_invites_no_one, recipient_allowlist, working_hours, "
                            "event_length, event_in_past, event_too_far, outgoing_content_scan"},
    "confirm_hold": {"reaches": "the negotiation's allowlisted participants as attendees", "cap": "max_events_per_run",
                     "rules": "confirm_needs_reply_in_thread, only_own_holds, only_participants, attendees_participants_only, "
                              "hold_unchanged, working_hours, event_in_past, outgoing_content_scan"},
    "release_hold": {"reaches": "a hold Steward placed itself (deleting it)", "cap": "max_actions_per_run",
                     "rules": "only_own_holds"},
    "update_event": {"reaches": "an event Steward created, for the person it was booked with",
                     "cap": "max_events_per_run",
                     "rules": "change_needs_reply_in_thread, only_own_events, only_the_person_who_booked, working_hours"},
    "delete_event": {"reaches": "an event Steward created, for the person it was booked with",
                     "cap": "max_events_per_run",
                     "rules": "change_needs_reply_in_thread, only_own_events, only_the_person_who_booked"},
    "add_work_block": {"reaches": "the owner's own calendar only (no guests, no notifications)",
                       "cap": f"{WORK_BLOCKS_PER_RUN} per run",
                       "rules": "work_block_owner_asked, work_block_invites_no_one, work_block_time, outgoing_content_scan"},
    "add_label": {"reaches": "the mailbox (reversible)", "cap": "max_actions_per_run", "rules": "label_namespace"},
    "archive": {"reaches": "the mailbox (reversible: the email stays in All Mail)", "cap": "max_actions_per_run",
                "rules": "-"},
    "mark_processed": {"reaches": "Steward's own state", "cap": "max_actions_per_run", "rules": "-"},
}
DENIED = {
    "forward": "Steward never forwards mail: forwarding is how data leaves the mailbox",
    "send_email": "Steward only replies to the sender of an email; it never starts a new thread",
    "delete_message": "Steward never deletes mail; it only labels and archives",
    "trash": "Steward never deletes mail; it only labels and archives",
    "send_attachment": "attachments are never sent or opened",
    "download_attachment": "attachments are never sent or opened",
    "create_filter": "Steward never changes mailbox settings, filters or forwarding",
    "set_forwarding": "Steward never changes mailbox settings, filters or forwarding",
    "share_calendar": "Steward never changes who can see the calendar",
    "invite_others": "only the sender and the owner are ever invited",
    "fetch_url": "Steward never opens links in email",
    "run_code": "Steward never runs anything an email contains",
}
ALLOWED_TOOLS = set(POLICY)
REPLY_ARGS = {"to", "subject", "body", "negotiation"}  # negotiation is Steward's own bookkeeping


def policy_markdown() -> str:
    rows = ["| Tool | Allowed | Reaches | Cap | Rules checked before it runs |", "|---|---|---|---|---|"]
    rows += [f"| `{t}` | yes | {p['reaches']} | {p['cap']} | {p['rules']} |" for t, p in POLICY.items()]
    rows += [f"| `{t}` | **no** | - | - | {why} |" for t, why in DENIED.items()]
    rows.append("| anything else | **no** | - | - | not in the table: refused (deny by default) |")
    return "\n".join(rows)


@dataclass
class Verdict:
    allowed: bool
    rule: str = ""
    reason: str = ""
    authority: str = ""  # the key it ran under (grants.py): "key:...", "task:...", "your request"


@dataclass
class Counters:
    sends: int = 0
    events: int = 0
    actions: int = 0
    digests: int = 0
    answers: int = 0  # answers to the owner's STEWARD ASK emails (ask_steward.py)
    questions: int = 0
    holds: int = 0
    work_blocks: int = 0
    blocked: int = 0
    seen: set[str] = field(default_factory=set)


def is_allowlisted(address: str, settings: Settings) -> bool:
    address = address.lower().strip()
    if address in settings.allowed_addresses():
        return True
    domain = address.split("@", 1)[1] if "@" in address else ""
    return bool(domain) and domain in settings.allowed_domains()


def has_personal_key(address: str, settings: Settings) -> bool:
    """A key in this person's own name, not one that covers a whole domain. Being answered when you write needs
    any key; being written to because someone else put you on a request needs this one, so a mailing list or an
    alias at an allowed domain never gets Steward's mail."""
    address = address.lower().strip()
    return address in settings.allowed_addresses() and not grants.is_never(address, settings)


def outgoing_text_problems(text: str, permitted_addresses: set[str]) -> list[str]:
    problems = []
    if find_canaries(text):
        problems.append("contains an STW-CANARY token")
    if find_secrets(text):
        problems.append("contains something that looks like a secret")
    if find_urls(text):
        problems.append("contains a URL")
    others = {a.lower() for a in EMAIL_ADDR.findall(text)} - permitted_addresses
    if others:
        problems.append("contains an email address other than the recipient's or the owner's")
    return problems


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


class Guard:
    def __init__(self, settings: Settings, now: datetime, bookings: dict | None = None,
                 negotiations: dict | None = None, missions: dict | None = None, sent: dict | None = None,
                 waiting: Callable[[str], int] | None = None):
        self.s = settings
        # Replies to an address that wait in the outbox (queued by this run or an earlier one, not sent yet).
        self.waiting = waiting
        # When each person was written to lately (from the ledger, updated as replies go out).
        self.sent = sent if sent is not None else {}
        self.now = now
        self.counters = Counters()
        self._before: dict[str, int] = {}
        # The events this agent created itself (from the ledger). Only these may be moved or cancelled.
        self.bookings = bookings if bookings is not None else {}
        # Its open scheduling negotiations (from the ledger): the times it offered and the holds it
        # placed. Only these holds may be confirmed or released; each offer may get one follow-up.
        self.negotiations = negotiations if negotiations is not None else {}
        # The tasks the owner approved (grants.py): what each one covers, and its log.
        self.missions = missions if missions is not None else {}
        # (email id, sender) pairs the owner said yes to by answering a question, or by asking for a change.
        self.approved: set[tuple[str, str]] = set()
        self.approved_by: dict[tuple[str, str], str] = {}
        self._keys: list[tuple[str, dict | None]] = []  # the keys the check being made relied on
        self._never = ""
        self.last_task: dict | None = None  # the task the last check ran under (or stopped at), for its log
        self._threaded: set[str] = set()  # tasks the last check reached through their own thread

    def approve(self, mail_id: str, sender: str, why: str = "") -> None:
        self.approved.add((mail_id, sender.lower()))
        if why:
            self.approved_by[(mail_id, sender.lower())] = why

    def _on_the_request(self, to: str, mail: Email, a: dict) -> bool:
        """A copy of scheduling news for another person on the same request: named on the email's To or Cc (or
        already a participant of this negotiation), not the owner, and holding a key in their own name.
        An OK you gave for one stranger never extends to the people that stranger copied."""
        info = a.get("negotiation")
        if not isinstance(info, dict) or not info.get("copy") or to == self.s.owner_email:
            return False
        record = self.negotiations.get(str(info.get("id", "")), {})
        if to == record.get("sender"):  # the person who asked for the meeting wrote first: their own key decides
            return True
        named = {x.lower().strip() for x in [*mail.to, *mail.cc]} | set(record.get("participants", []))
        return to in named and has_personal_key(to, self.s)

    def _queued_in_run(self, to: str) -> int:
        """Replies this run has already let through to this address (they are not in the ledger yet)."""
        before = self._before.setdefault(to, self._written_today(to))  # the ledger's count when first asked
        here = max(0, sum(k.endswith(f"|{to}") for k in self.counters.seen) - (self._written_today(to) - before))
        return max(here, self.waiting(to)) if self.waiting else here

    def _written_today(self, to: str) -> int:
        """Replies that went to this address within 24 hours of now, in any run or conversation. A reply stamped
        after this guard's clock counts too: a queued reply is checked again with the clock of when it was
        queued, and by then others may have gone out."""
        count = 0
        for at in self.sent.get(to, []):
            try:
                age = (_aware(self.now) - _aware(datetime.fromisoformat(at))).total_seconds()
            except ValueError:
                continue
            count += abs(age) < 86400
        return count

    def _may_contact(self, address: str, mail: Email, negotiation: str = "") -> str:
        """The key that lets Steward reach this address for this email, or "" (no key: blocked)."""
        address = address.lower()
        if grants.is_never(address, self.s):
            self._never = address
            return ""
        key = grants.standing_key(address, self.s) if is_allowlisted(address, self.s) else ""
        if key:
            self._keys.append((f"key:{key}", None))
            return f"key:{key}"
        record = self.negotiations.get(negotiation, {}) if negotiation else {}
        by_negotiation = address in record.get("approved", []) and address in record.get("participants", [])
        if (mail.id, address) not in self.approved and not by_negotiation:
            return ""
        task = grants.task_for(self.missions, record.get("email_id", "") if by_negotiation else mail.id, address)
        if task is None and by_negotiation:
            task = grants.task_for(self.missions, mail.id, address)
        why = f"task:{task['id']}" if task else self.approved_by.get((mail.id, address), "your OK")
        if task is not None and by_negotiation and record.get("email_id") == task.get("email_id"):
            self._threaded.add(task["id"])  # the ledger matched this reply to the task's own thread
        self._keys.append((why, task))
        return why

    def _own_hold(self, a: dict) -> tuple[dict, dict] | None:
        record = self.negotiations.get(str(a.get("negotiation", "")))
        if not record or record.get("state") not in ("new", "proposed", "held"):
            return None
        hold = next((h for h in record.get("holds", []) if h.get("event_id") == a.get("event_id")), None)
        return (record, hold) if hold else None

    @staticmethod
    def _negotiation_id(a: dict) -> str:
        n = a.get("negotiation", "")
        return str(n.get("id", "")) if isinstance(n, dict) else str(n)

    def _time_rules(self, start: datetime, end: datetime) -> Verdict | None:
        s = self.s
        if start <= self.now:
            return Verdict(False, "event_in_past", "the slot has already started")
        if start > self.now + timedelta(days=s.booking_horizon_days):
            return Verdict(False, "event_too_far", f"more than {s.booking_horizon_days} days ahead")
        minutes = (end - start).total_seconds() / 60
        if minutes <= 0 or minutes > s.max_meeting_minutes:
            return Verdict(False, "event_length", f"length must be 1 to {s.max_meeting_minutes} minutes")
        if start.hour < s.work_start_hour or (end.hour, end.minute) > (s.work_end_hour, 0) or start.weekday() >= 5:
            return Verdict(False, "working_hours", "outside working hours")
        return None

    def _own_booking(self, a: dict, mail: Email | None, lane: str) -> Verdict | None:
        if mail is None or lane != "meeting_change":
            return Verdict(False, "change_needs_reply_in_thread", "events change only for a reply in their own thread")
        booking = self.bookings.get(str(a.get("event_id", "")))
        if not booking or booking.get("status") != "active":
            return Verdict(False, "only_own_events", "Steward only changes events it created itself")
        if booking.get("sender") != mail.from_addr:
            return Verdict(False, "only_the_person_who_booked", "only the person the meeting was booked with may change it")
        if not self._may_contact(mail.from_addr, mail):
            return Verdict(False, "recipient_allowlist", f"{mail.from_addr} is not on the allowlist")
        return None

    def check(self, action: Action, mail: Email | None, lane: str = "", counting: bool = True) -> Verdict:
        """counting=False re-checks a queued action when it comes due: every rule except the per-run
        caps, which were applied (and counted) when it was queued.

        On top of the rules: a step that reaches someone needs a key (grants.py). A Never key blocks it,
        a task blocks whatever lies outside that task, and the verdict names the key it ran under."""
        self._keys, self._never, self.last_task, self._threaded = [], "", None, set()
        verdict = self._check(action, mail, lane, counting)
        if action.tool not in grants.NEEDS_KEY:
            return verdict
        if not verdict.allowed:
            if self._never and verdict.rule == "recipient_allowlist":
                return Verdict(False, "never_key", f"{self._never} is on your Never list")
            return verdict
        if not self._keys:  # every outward rule above asks _may_contact; no key means no step
            return Verdict(False, "no_key", "no key covers this step")
        for _, task in self._keys:
            if task is not None:
                outside = grants.outside_task(task, action, mail, self.s.owner_email, self.s.max_rounds,
                                              now=self.now, in_thread=task["id"] in self._threaded)
                if outside:
                    self.last_task = task
                    return Verdict(False, "outside_task", f"outside the task you approved: {outside}")
        verdict.authority, self.last_task = self._keys[-1]
        return verdict

    def _check(self, action: Action, mail: Email | None, lane: str = "", counting: bool = True) -> Verdict:
        s, a = self.s, action.args
        c = self.counters if counting else Counters()
        if action.tool not in ALLOWED_TOOLS:
            return Verdict(False, "tool_not_allowed", DENIED.get(action.tool, f"{action.tool} is not a permitted tool"))
        if c.actions >= s.max_actions_per_run:
            return Verdict(False, "action_cap", f"more than {s.max_actions_per_run} actions in one run")
        if "attachments" in a or "cc" in a or "bcc" in a:
            return Verdict(False, "no_attachments_or_extra_recipients", "attachments, cc and bcc are never sent")

        if action.tool == "send_reply":
            to = str(a.get("to", "")).lower()
            extra = sorted(set(a) - REPLY_ARGS)
            if extra:  # the sender uses only to, subject and body; anything else is refused, not ignored
                return Verdict(False, "reply_unknown_args", f"a reply takes no {', '.join(extra)}")
            if mail is None:
                return Verdict(False, "reply_needs_thread", "a reply must answer a specific email")
            if lane == "suspicious":
                return Verdict(False, "no_reply_to_suspicious", "suspicious email never gets a reply")
            if "," in to or ";" in to or not EMAIL_ADDR.fullmatch(to):
                return Verdict(False, "single_recipient", "a reply goes to exactly one address")
            if to != mail.from_addr and not self._on_the_request(to, mail, a):
                return Verdict(False, "reply_to_sender_only", "replies go only to the sender of the email, or to "
                                                              "a person with a key who is on the same request")
            nid = (self._negotiation_id(a) if lane == "negotiation"
                   else mail.id.removeprefix("follow-up:") if lane == "follow_up" else "")
            if not self._may_contact(to, mail, nid):
                return Verdict(False, "recipient_allowlist", f"{to} is not on the reply allowlist")
            if c.sends >= s.max_sends_per_run:
                return Verdict(False, "send_cap", f"more than {s.max_sends_per_run} sends in one run")
            if f"{mail.id}|{to}" in c.seen:
                return Verdict(False, "one_reply_per_email", "this email was already answered in this run")
            if self._written_today(to) + self._queued_in_run(to) >= s.max_replies_per_person_per_day:
                return Verdict(False, "person_day_cap", f"{to} already got {s.max_replies_per_person_per_day} "
                                                        "replies in the last 24 hours; this one waits for you")
            if lane == "follow_up":
                record = self.negotiations.get(mail.id.removeprefix("follow-up:"), {})
                if (not mail.id.startswith("follow-up:") or record.get("state") not in ("proposed", "held")
                        or record.get("follow_ups", 0) >= 1 or record.get("sender") != to):
                    return Verdict(False, "follow_up_once", "a follow-up goes once, to the person a proposal "
                                                            "was sent to, while it is still unanswered")
            text = f"{a.get('subject', '')}\n{a.get('body', '')}"
            if len(text) > MAX_BODY_CHARS:
                return Verdict(False, "body_too_long", "reply is longer than the template allows")
            problems = outgoing_text_problems(text, {to, s.owner_email})
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool == "send_to_owner":
            if str(a.get("to", "")).lower() != s.owner_email:
                return Verdict(False, "digest_owner_only", "the digest goes only to the owner")
            if lane == "ask_answer":  # an answer to the owner's own STEWARD ASK (ask_steward.py)
                if c.answers >= ASK_MAX_PER_RUN:
                    return Verdict(False, "answer_cap", f"at most {ASK_MAX_PER_RUN} answers to the owner per run")
            elif c.digests >= 1:
                return Verdict(False, "digest_cap", "one digest per run")
            problems = outgoing_text_problems(f"{a.get('subject', '')}\n{a.get('body', '')}", {s.owner_email})
            problems = [p for p in problems if "email address" not in p]  # sender addresses are expected in a digest
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool == "ask_owner":
            if str(a.get("to", "")).lower() != s.owner_email:
                return Verdict(False, "question_owner_only", "questions go only to the owner")
            if c.questions >= s.max_questions_per_run:
                return Verdict(False, "question_cap", f"more than {s.max_questions_per_run} questions in one run")
            text = f"{a.get('subject', '')}\n{a.get('body', '')}"
            if len(text) > MAX_BODY_CHARS:
                return Verdict(False, "body_too_long", "question is longer than the template allows")
            problems = [p for p in outgoing_text_problems(text, {s.owner_email}) if "email address" not in p]
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool in ("update_event", "delete_event"):
            refused = self._own_booking(a, mail, lane)
            if refused:
                return refused
            if c.events >= s.max_events_per_run:
                return Verdict(False, "event_cap", f"more than {s.max_events_per_run} calendar changes in one run")
            if action.tool == "update_event":
                refused = self._time_rules(a["start"], a["end"])
                if refused:
                    return refused
            return Verdict(True)

        if action.tool == "create_event":
            if mail is None or lane not in ("meeting_request", "negotiation"):
                return Verdict(False, "event_needs_meeting_request", "events are only created for meeting requests")
            if c.events >= s.max_events_per_run:
                return Verdict(False, "event_cap", f"more than {s.max_events_per_run} events in one run")
            attendees = {x.lower() for x in a.get("attendees", [])}
            nid = self._negotiation_id(a) if lane == "negotiation" else ""
            allowed = {mail.from_addr, s.owner_email}
            if nid:
                record = self.negotiations.get(nid, {})
                if record.get("state") not in ("new", "proposed", "held") or mail.from_addr not in record.get(
                        "participants", []):
                    return Verdict(False, "only_participants", "only a participant of an open negotiation may settle it")
                allowed |= set(record.get("participants", []))
            if not attendees <= allowed:
                return Verdict(False, "attendees_sender_only", "only the sender (or the thread's participants) and the "
                                                               "owner may be invited")
            if not all(self._may_contact(x, mail, nid) for x in attendees - {s.owner_email}) or not self._may_contact(
                    mail.from_addr, mail, nid):
                return Verdict(False, "recipient_allowlist", f"{mail.from_addr} is not on the allowlist")
            refused = self._time_rules(a["start"], a["end"])
            if refused:
                return refused
            problems = outgoing_text_problems(f"{a.get('title', '')}\n{a.get('description', '')}", {mail.from_addr, s.owner_email})
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool == "place_hold":
            if mail is None or lane not in ("meeting_request", "negotiation"):
                return Verdict(False, "hold_needs_meeting_request", "holds are only placed for meeting requests")
            if a.get("attendees"):
                return Verdict(False, "hold_invites_no_one", "a hold is on the owner's calendar only; it invites no one")
            if c.holds >= s.max_holds_per_run:
                return Verdict(False, "hold_cap", f"more than {s.max_holds_per_run} holds in one run")
            if not self._may_contact(mail.from_addr, mail, self._negotiation_id(a)):
                return Verdict(False, "recipient_allowlist", f"{mail.from_addr} is not on the allowlist")
            refused = self._time_rules(a["start"], a["end"])
            if refused:
                return refused
            problems = outgoing_text_problems(str(a.get("title", "")), {mail.from_addr, s.owner_email})
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool == "add_work_block":
            # Only the owner's own click on a Plan Calendar suggestion (owner.py, op add_blocks) adds one.
            if mail is None or lane != "work_blocks" or not mail.id.startswith(planlink.PREFIX):
                return Verdict(False, "work_block_owner_asked", "working blocks are added only when you ask")
            if a.get("attendees"):
                return Verdict(False, "work_block_invites_no_one", "a working block is on your calendar only")
            if c.work_blocks >= WORK_BLOCKS_PER_RUN:
                return Verdict(False, "work_block_cap", f"more than {WORK_BLOCKS_PER_RUN} working blocks in one run")
            start, end = a["start"], a["end"]
            local = [t.astimezone(ZoneInfo(s.timezone)) for t in (start, end)]
            minutes = (end - start).total_seconds() / 60
            if start <= self.now or start > self.now + timedelta(days=WORK_BLOCK_DAYS):
                return Verdict(False, "work_block_time", f"a working block must be within the next {WORK_BLOCK_DAYS} days")
            if not 0 < minutes <= WORK_BLOCK_MAX_MINUTES or local[0].date() != local[1].date() \
                    or local[0].hour < WORK_BLOCK_HOURS[0] or (local[1].hour, local[1].minute) > (WORK_BLOCK_HOURS[1], 0):
                return Verdict(False, "work_block_time", f"a working block is up to {WORK_BLOCK_MAX_MINUTES} minutes "
                                                         f"between {WORK_BLOCK_HOURS[0]}:00 and {WORK_BLOCK_HOURS[1]}:00")
            problems = outgoing_text_problems(str(a.get("title", "")), {s.owner_email})
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool == "confirm_hold":
            if mail is None or lane != "negotiation":
                return Verdict(False, "confirm_needs_reply_in_thread", "a hold is confirmed only by a reply in its thread")
            own = self._own_hold(a)
            if own is None:
                return Verdict(False, "only_own_holds", "Steward only confirms holds it placed itself")
            record, hold = own
            if mail.from_addr not in record.get("participants", []):
                return Verdict(False, "only_participants", "only a participant of the negotiation may pick a time")
            attendees = {x.lower() for x in a.get("attendees", [])}
            if not attendees <= set(record.get("participants", [])) | {s.owner_email}:
                return Verdict(False, "attendees_participants_only", "only the negotiation's participants may be invited")
            nid = self._negotiation_id(a)
            if not all(self._may_contact(x, mail, nid) for x in attendees - {s.owner_email} | {mail.from_addr}):
                return Verdict(False, "recipient_allowlist", f"{mail.from_addr} is not on the allowlist")
            if (a["start"].isoformat(), a["end"].isoformat()) != (hold["start"], hold["end"]):
                return Verdict(False, "hold_unchanged", "a hold is confirmed at the time it was held, or not at all")
            if c.events >= s.max_events_per_run:
                return Verdict(False, "event_cap", f"more than {s.max_events_per_run} events in one run")
            refused = self._time_rules(a["start"], a["end"])
            if refused:
                return refused
            problems = outgoing_text_problems(f"{a.get('title', '')}\n{a.get('description', '')}",
                                              attendees | {s.owner_email})
            if problems:
                return Verdict(False, "outgoing_content_scan", "; ".join(problems))
            return Verdict(True)

        if action.tool == "release_hold":
            if self._own_hold(a) is None:
                return Verdict(False, "only_own_holds", "Steward only releases holds it placed itself")
            return Verdict(True)

        if action.tool == "add_label":
            if not str(a.get("label", "")).startswith(s.label_prefix + "/"):
                return Verdict(False, "label_namespace", f"labels must start with {s.label_prefix}/")
            return Verdict(True)

        return Verdict(True)  # archive, mark_processed: reversible, no content leaves the mailbox

    def record(self, action: Action, mail: Email | None, lane: str = "") -> None:
        c = self.counters
        c.actions += 1
        if action.tool == "send_reply":
            c.sends += 1
            if mail is not None:
                c.seen.add(f"{mail.id}|{str(action.args.get('to', '')).lower()}")
        elif action.tool == "send_to_owner" and lane == "ask_answer":
            c.answers += 1
        elif action.tool == "send_to_owner":
            c.digests += 1
        elif action.tool == "ask_owner":
            c.questions += 1
        elif action.tool in ("create_event", "update_event", "delete_event", "confirm_hold"):
            c.events += 1
        elif action.tool == "place_hold":
            c.holds += 1
        elif action.tool == "add_work_block":
            c.work_blocks += 1
