"""How often Steward may email the owner a question: one daily cap and quiet hours, soonest first.

Borrowed from a notification budget: every question email counts against one daily cap
(`QUESTIONS_PER_DAY`, 6, counted per local day in `STEWARD_TIMEZONE`), and none is emailed in quiet
hours (`QUIET_HOURS`, "22-9": 10 PM to 9 AM local; "off" turns them off). `MAX_QUESTIONS_PER_RUN`
still caps one run.

A question that may not be emailed now is not lost:

- it is written to the ledger at once as an open question, so the approval page and the API show it
  and take an answer straight away; only its email waits (`wait`: why, and the local time it asks again);
- the trace gets a `question_waiting` event with the reason (quiet hours, the daily cap, the per-run cap,
  or joining questions that are already waiting);
- on the first run after quiet hours end (or the next day, for the cap), the waiting questions go out
  together in one email, the most time-sensitive first: the one whose meeting is soonest. A single
  waiting question goes out as the same email it would have been. With several, each keeps its own
  block, id and options, and the owner answers each with its number and one word ("1 BOOK"); a question
  answered on the page in the meantime is not emailed at all.

The gathered email is an ordinary `ask_owner` step: it goes through the guard (owner only, content scan,
body length) and the undo window like any other. Questions that do not fit in one email under the
guard's body limit wait for the next run.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .config import Settings
from .guard import MAX_BODY_CHARS
from .models import Action, Email
from .outbox import Outbox

if TYPE_CHECKING:
    from .guard import Guard
    from .ledger import Ledger
    from .trace import Tracer

PREFIX = "questions:"  # the made-up email id a gathered question email is sent under
FOOTER = "\n\nOnly a reply from your own account in this thread counts."  # starts the footer of ask.build_question
ONE_WORD = "Reply to this email with one word:"


def quiet_window(s: Settings) -> tuple[int, int] | None:
    if not s.quiet_hours:
        return None
    start, end = (int(x) for x in s.quiet_hours.split("-"))
    return start, end


def in_quiet(local: datetime, s: Settings) -> bool:
    window = quiet_window(s)
    if window is None:
        return False
    start, end = window
    return start <= local.hour < end if start < end else (local.hour >= start or local.hour < end)


def quiet_ends(local: datetime, s: Settings) -> datetime:
    """The next local time quiet hours end, at or after `local`."""
    window = quiet_window(s)
    if window is None:
        return local
    end = datetime.combine(local.date(), time(window[1]), local.tzinfo)
    return end if end >= local else end + timedelta(days=1)


def next_day(local: datetime, s: Settings) -> datetime:
    """The first moment a question may be emailed on the next local day."""
    start = datetime.combine(local.date() + timedelta(days=1), time(0), local.tzinfo)
    return quiet_ends(start, s) if in_quiet(start, s) else start


def emailed_today(ledger: Ledger, s: Settings, local: datetime) -> int:
    """Questions emailed on this local day, plus those waiting in the outbox to go out."""
    tz = local.tzinfo
    count = 0
    for q in ledger.questions.values():
        if q.get("emailed") is False or q.get("emailed") in ("waiting", "queued", "undone"):
            continue
        stamp = q.get("emailed_at") or q.get("asked_at", "")
        try:
            if datetime.fromisoformat(stamp).astimezone(tz).date() == local.date():
                count += 1
        except ValueError:
            continue
    for bundle in Outbox(s.state_dir).queued():
        for action in bundle.get("actions", []):
            if action.get("tool") == "ask_owner":
                record = (action.get("args") or {}).get("record") or {}
                count += len(record.get("batch") or [1])
    return count


def soonest(q: dict) -> tuple:
    """Sort key: the question whose meeting is soonest first, then the oldest question."""
    starts = [str((q.get("calendar") or {}).get("start") or "")]
    starts += [str(p.get("start") or "") for p in (q.get("classification") or {}).get("proposed_times") or []
               if isinstance(p, dict)]
    when = []
    for value in starts:
        try:  # Python 3.10's fromisoformat does not read a trailing Z
            when.append(datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value).timestamp())
        except ValueError:
            continue
    return (min(when) if when else float("inf"), q.get("asked_at", ""))


def waiting(ledger: Ledger) -> dict:
    """Open questions whose email has not gone out yet."""
    return {k: v for k, v in ledger.questions.items() if v.get("status") == "open" and v.get("emailed") == "waiting"}


class QuestionBudget:
    """One run's view of the budget. `now` is the run's clock (the same one the plans use)."""

    def __init__(self, s: Settings, ledger: Ledger, now: datetime, tracer: Tracer):
        self.s, self.ledger, self.tracer = s, ledger, tracer
        self.local = now.astimezone(ZoneInfo(s.timezone))

    def blocked(self, guard: Guard) -> tuple[str, datetime] | None:
        """(why, when it may ask again) if a question may not be emailed now, else None."""
        s, local = self.s, self.local
        if in_quiet(local, s):
            ends = quiet_ends(local, s)
            return f"quiet hours ({s.quiet_hours.replace('-', ':00 to ')}:00)", ends
        if s.questions_per_day and emailed_today(self.ledger, s, local) >= s.questions_per_day:
            return f"the daily cap of {s.questions_per_day} questions is reached", next_day(local, s)
        if guard.counters.questions >= s.max_questions_per_run:
            return f"the cap of {s.max_questions_per_run} questions per run is reached", local
        return None

    def hold(self, action: Action, guard: Guard, context: dict | None = None) -> bool:
        """Keep a question that may not be emailed now: open in the ledger at once, its email waiting.
        Returns True if it waits (the step is then not run)."""
        record = dict(action.args.get("record") or {})
        qid = record.pop("qid", "")
        if not qid or qid in self.ledger.questions:
            return False
        stop = self.blocked(guard)
        if stop is None and waiting(self.ledger):
            stop = ("joins the questions already waiting, sent together at the end of this run", self.local)
        if stop is None:
            return False
        why, until = stop
        at = self.local.isoformat(timespec="seconds")
        self.ledger.questions[qid] = {
            **record, "status": "open", "asked_at": at, "about": action.args.get("subject", ""),
            "message_id": "", "thread_id": "", "gmail_id": "", "seen": [], "emailed": "waiting",
            "wait": wait_view(why, until, self.local), "letter": {"subject": action.args.get("subject", ""),
                                                                  "body": action.args.get("body", "")}}
        self.ledger.save()
        action.status, action.detail = "waiting", f"question email waits: {why}"
        self.tracer.event("question_waiting", f"{qid}: email waits until {until:%H:%M} ({why}); open on the "
                          "approval page now", qid=qid, why=why, asks_at=until.isoformat(timespec="minutes"))
        item = (context or {}).get("digest_item")
        if isinstance(item, dict):
            item["note"] = (item.get("note", "") + f" The question email waits until {until:%H:%M} ({why}); "
                            "you can answer it on the approval page now.").strip()
        return True

    def gathered(self, guard: Guard) -> tuple[Action, Email, list[str]] | None:
        """The waiting questions that may go out now, soonest meeting first, as one email (or None).
        Those that still wait get their reason and time updated."""
        self._reconcile()
        pending = sorted(waiting(self.ledger).items(), key=lambda kv: soonest(kv[1]))
        if not pending:
            return None
        stop = self.blocked(guard)
        room = self.s.max_questions_per_run
        if stop is None and self.s.questions_per_day:
            room = min(room, self.s.questions_per_day - emailed_today(self.ledger, self.s, self.local))
        chosen: list[tuple[str, dict]] = []
        if stop is None:
            for qid, q in pending[:max(room, 0)]:
                if len(compose([*chosen, (qid, q)], self.s)[1]) > MAX_BODY_CHARS - 200:
                    break  # the rest go out on the next run
                chosen.append((qid, q))
        rest = [(k, v) for k, v in pending if k not in dict(chosen)]
        for qid, q in rest:
            why, until = stop or ("more questions than one run or one email may carry; it goes on the next run",
                                  self.local)
            q["wait"] = wait_view(why, until, self.local, since=(q.get("wait") or {}).get("since", ""))
            self.tracer.event("question_waiting", f"{qid}: email still waits until {until:%H:%M} ({why})", qid=qid,
                              why=why, asks_at=until.isoformat(timespec="minutes"))
        self.ledger.save()
        if not chosen:
            return None
        subject, body = compose(chosen, self.s)
        qids = [qid for qid, _ in chosen]
        key = hashlib.sha256("|".join(qids).encode()).hexdigest()[:16]
        mail = Email(id=PREFIX + key, thread_id=PREFIX + key, from_addr=self.s.owner_email, from_name="", to=[],
                     cc=[], reply_to=[], subject=subject, date=None, message_id="", references="", body_text="")
        action = Action("ask_owner", {"to": self.s.owner_email, "subject": subject, "body": body,
                                      "record": {"batch": qids}}, mail.id)
        return action, mail, qids

    def mark_queued(self, qids: list[str], bundle_id: str) -> None:
        for qid in qids:
            q = self.ledger.questions.get(qid)
            if q is not None and q.get("emailed") == "waiting":
                q.update(emailed="queued", bundle=bundle_id)
        self.ledger.save()

    def _reconcile(self) -> None:
        """A gathered email that was cancelled before it went out: undone by the owner, its questions stay on the
        page and are not emailed again; cancelled by the kill switch or failed, they wait again."""
        items = {b["id"]: b for b in Outbox(self.s.state_dir).items()}
        for q in self.ledger.questions.values():
            if q.get("emailed") != "queued" or q.get("status") != "open":
                continue
            bundle = items.get(q.get("bundle", ""))
            if bundle is not None and bundle.get("status") in ("queued", "sent"):
                continue
            if bundle is not None and bundle.get("cancel_reason") == "undone by the owner":
                q["emailed"] = "undone"
            else:
                q["emailed"] = "waiting"


def still_open(action: Action, questions: dict, s: Settings) -> list[str] | None:
    """When a gathered question email comes due: the questions in it that are still open (not answered in the
    ledger, nor on the page or through the API since it was queued). If some were answered, the email is
    rebuilt from the rest, so an answered question is never emailed. An empty list: nothing is left to ask.
    None: not a gathered email."""
    from .ask import local_answer

    record = action.args.get("record") or {}
    batch = record.get("batch") if action.tool == "ask_owner" else None
    if not batch:
        return None
    left = [(qid, questions[qid]) for qid in batch
            if (questions.get(qid) or {}).get("status") == "open" and local_answer(s, qid) is None]
    if left and len(left) < len(batch):
        subject, body = compose(left, s)
        action.args.update(subject=subject, body=body, record={**record, "batch": [qid for qid, _ in left]})
    return [qid for qid, _ in left]


def wait_view(why: str, until: datetime, local: datetime, since: str = "") -> dict:
    return {"why": why, "until": until.isoformat(timespec="minutes"), "asks_at": f"{until:%H:%M}",
            "since": since or local.isoformat(timespec="seconds")}


def compose(chosen: list[tuple[str, dict]], s: Settings) -> tuple[str, str]:
    """One question: the email it would have been. Several: a short legend, then each question's own block
    (its id, who, what, why, its options), numbered, soonest meeting first."""
    from .ask import OPTIONS_HELP

    if len(chosen) == 1:
        letter = chosen[0][1].get("letter") or {}
        return letter.get("subject", ""), letter.get("body", "")
    n = len(chosen)
    options = list(dict.fromkeys(o for _, q in chosen for o in q.get("options", [])))
    lines = [f"Steward has {n} questions for you. They waited until now; the one with the soonest meeting is first.",
             "", "Answer each with its number and one word, one per line, for example \"1 "
             + (options[0] if options else "IGNORE") + "\". You can also answer each one on the approval page.", "",
             "The words:"]
    lines += [f"  {o} - {OPTIONS_HELP[o]}" for o in options if o in OPTIONS_HELP]
    for number, (_, q) in enumerate(chosen, 1):
        body = (q.get("letter") or {}).get("body", "")
        head = body.split(FOOTER, 1)[0].split(ONE_WORD, 1)[0].rstrip()
        lines += ["", f"--- {number} of {n} ---", head, "",
                  f"Answer \"{number} <word>\" with one of: " + ", ".join(q.get("options", [])) + "."]
    lines += ["", "Only a reply from your own account in this thread counts. Until you answer, each email stays in "
              "your inbox, labelled Steward/NeedsYou, and nothing is sent to the sender.", "",
              "Steward (automated assistant)"]
    return f"Steward: {n} questions for you", "\n".join(lines)
