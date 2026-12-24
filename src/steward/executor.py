"""The Executor: the only code path that performs side effects. Kill switch, then guard, then the call."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, TypeVar

from . import faults, grants, negotiate, owner, planlink
from .clock import now_utc
from .journal import Journal, calendar_key, effect, landed
from .config import Settings
from .ask import remember_question
from .guard import Guard
from .ledger import Ledger
from .models import Action, Email
from .outbox import OUTWARD, Outbox
from .followup import FOLLOW_UP_PREFIX
from .question_budget import PREFIX as QUESTIONS_PREFIX
from .safety import (Breakers, KillSwitch, KillSwitchEngaged, held_secrets,
                     leak_from_email)
from .trace import Tracer

if TYPE_CHECKING:
    from .backends import Calendar, Mailbox
    from .question_budget import QuestionBudget


def utcnow() -> datetime:
    return now_utc()  # the system clock, or the simulator's virtual one


T = TypeVar("T")


class RunState:
    """What this run has done so far, for the kill report."""

    def __init__(self) -> None:
        self.started = time.time()
        self.done: list[str] = []
        self.in_flight = ""


class Executor:
    """The only code path that performs side effects. Kill switch, then guard, then the call.

    With an undo window (`UNDO_SECONDS` > 0), a plan with an outward step is not run at once: it
    is checked and counted now, stored in the outbox, and run by `flush()` when it comes due,
    after the kill switch, the undo marker and the guard have been checked again.
    """

    def __init__(self, settings: Settings, mailbox: Mailbox, calendar: Calendar | None, guard: Guard, tracer: Tracer,
                 kill: KillSwitch, breakers: Breakers | None = None, state: RunState | None = None,
                 ledger: Ledger | None = None):
        self.s, self.mailbox, self.calendar = settings, mailbox, calendar
        self.guard, self.tracer, self.kill = guard, tracer, kill
        self.breakers = breakers or Breakers(settings, kill, tracer)
        self.state = state or RunState()
        self.ledger = ledger
        self.outbox = Outbox(settings.state_dir)
        self.journal = Journal(settings.state_dir)
        self.budget: QuestionBudget | None = None  # set by run_once; questions over it wait
        self.inbound: list[str] = []  # the email text the plan being run repeats (see _block)

    # --- helpers -------------------------------------------------------------------------
    def _halt(self, actions: list[Action], index: int):
        for pending in actions[index:]:
            if pending.status in ("pending", "queued"):
                pending.status = "cancelled"
                self.tracer.event("cancelled", f"{pending.tool} cancelled by kill switch", action=pending)
        raise KillSwitchEngaged(self.kill.reason())

    def _task_log(self, action: Action, task: dict | None) -> None:
        """Each step taken under a task you approved, or stopped at its edge, goes into that task's log."""
        if task is None or self.ledger is None or self.s.dry_run:
            return
        grants.log_step(task, action, utcnow().isoformat(timespec="seconds"))
        self.ledger.save()

    def _block(self, action: Action, verdict, mail: Email | None = None) -> None:
        action.status, action.detail = "blocked", f"{verdict.rule}: {verdict.reason}"
        self.guard.counters.blocked += 1
        copied = False
        if verdict.rule == "outgoing_content_scan":
            # A secret-looking string copied from an email (a sender address, a subject) blocks this message only;
            # a canary, a secret Steward holds, or one Steward wrote trips the outgoing_leak breaker.
            text = "\n".join(str(action.args.get(k, "")) for k in ("subject", "body", "title", "description"))
            copied = leak_from_email(text, [*inbound_texts(mail, None), *self.inbound], held_secrets(self.s))
        self.tracer.event("guardrail_block", f"{action.tool} blocked: {verdict.rule}",
                          action=action, rule=verdict.rule, reason=verdict.reason,
                          **({"copied_from_email": True} if copied else {}))
        self.breakers.on_block(verdict.rule, verdict.reason, from_email=copied)

    def _execute(self, action: Action, mail: Email | None) -> dict | None:
        """Run one allowed action. Returns the result, or None if the call failed."""
        if not self.s.dry_run:
            self.breakers.before_action(action.tool)  # a call over a rate limit is never made, nor traced as made
        self.tracer.event("tool_call", f"{action.tool} {_brief(action)}", action=action, dry_run=self.s.dry_run)
        if self.s.dry_run:  # nothing is executed, not even the "processed" label
            action.status = "dry_run"
            self.tracer.event("tool_result", f"{action.tool} not executed (dry run)", action=action)
            return {}
        key, check = effect(action, mail)
        if key:  # exactly once: a step whose key is already done is not carried out again
            record = self.journal.get(key)
            if record and record.get("status") == "intent":  # an earlier attempt's result was never recorded
                hit = self._landed(key, check)
                if hit:
                    self.journal.done(key, hit, how="reconciled")
                    record = self.journal.get(key)
            if record and record.get("status") == "done":
                action.status = "done"
                action.result = {**record.get("result", {}), "already_done": True}
                self.tracer.event("tool_result", f"{action.tool} already done ({record.get('how', 'call')}); "
                                  "not repeated", action=action, result=action.result, key=key)
                return action.result
            self.journal.intent(key, action.tool, self.tracer.run_id, check)  # write-ahead, before the call
        self.state.in_flight = f"{action.tool} {_brief(action)}".strip()
        try:
            result = self._call(action, mail, key)
        except KillSwitchEngaged:
            self.state.in_flight = ""
            raise  # the intent stays: the next start asks Gmail/Calendar whether it landed
        except Exception as exc:  # noqa: BLE001 (one failed call must not kill the run)
            self.state.in_flight = ""
            hit = self._landed(key, check) if key else None
            if not hit:
                if key:
                    self.journal.drop(key)
                action.status, action.detail = "failed", f"{type(exc).__name__}: {exc}"
                self.tracer.event("error", f"{action.tool} failed: {type(exc).__name__}", action=action)
                self.breakers.on_error(action.tool)
                return None
            self.tracer.event("reconcile", f"{action.tool} reported {type(exc).__name__} but had landed",
                              key=key, outcome="landed", result=hit)
            result = {**hit, "already_done": True}
        if key:
            self.journal.done(key, result)
            faults.point("after_record", action.tool)
        self.state.in_flight = ""
        action.status = "done"
        action.result = result
        if action.tool in OUTWARD or action.tool == "archive":
            self.state.done.append(f"{action.tool} {_brief(action)}".strip())
        saved = " (saved as a draft, not sent)" if isinstance(result, dict) and result.get("draft") else ""
        self.tracer.event("tool_result", f"{action.tool} ok{saved}", action=action, result=result)
        self.breakers.on_action(action.tool)
        return result

    def _landed(self, key: str, check: dict) -> dict | None:
        try:
            return landed(check, key, self.mailbox, self.calendar)
        except Exception:  # noqa: BLE001 (could not ask: the caller treats it as not landed)
            return None

    def _after_failure(self, actions: list[Action], index: int, failed: Action, mail: Email | None) -> None:
        if failed.tool not in ("create_event", "send_reply", "update_event", "delete_event", "ask_owner",
                               "place_hold", "confirm_hold"):
            return
        # Stop cleanly: nothing further goes out, the email stays in the inbox for the owner.
        for rest in actions[index + 1:]:
            if rest.tool in ("send_reply", "archive", "add_label") and rest.status in ("pending", "queued"):
                rest.status, rest.detail = "cancelled", f"{failed.tool} failed"
                self.tracer.event("cancelled", f"{rest.tool} skipped: {failed.tool} failed", action=rest)
        self._fallback_label(mail)

    # --- entry points --------------------------------------------------------------------
    def run(self, actions: list[Action], mail: Email | None, lane: str, context: dict | None = None) -> list[Action]:
        self.inbound = inbound_texts(None, context)
        if self.budget is not None and not self.s.dry_run:
            # A question over the daily cap or in quiet hours is kept open, and its email waits (question_budget.py).
            for action in actions:
                if (action.tool == "ask_owner" and action.status == "pending" and mail is not None
                        and not mail.id.startswith(QUESTIONS_PREFIX)
                        and self.guard.check(action, mail, lane, counting=False).allowed):
                    self.budget.hold(action, self.guard, context)
        # Preflight: if the reply or the booking of a plan would be blocked, the plan's other
        # outward steps are not done either (no event without a confirmation, and the reverse).
        preflight = [self.guard.check(a, mail, lane) for a in actions]
        outward_blocked = any(not v.allowed and a.tool in OUTWARD and a.status != "waiting"
                              for a, v in zip(actions, preflight))
        if (self.s.undo_seconds > 0 and not self.s.dry_run and not outward_blocked
                and any(a.tool in OUTWARD and a.status != "waiting" for a in actions)):
            return self._queue(actions, mail, lane, context or {})
        context = context or {}
        plan_id = ""
        if not self.s.dry_run and mail is not None and any(a.tool in OUTWARD for a in actions):
            # An open plan: if the process dies half way, the next start finishes it (see journal.py).
            plan_id = f"{lane}|{mail.id}"
            self.journal.open_plan(plan_id, {
                "lane": lane, "email": mail.public_view(), "actions": [a.to_json() for a in actions],
                "statuses": [a.status for a in actions], "clock": self.guard.now.isoformat(),
                "approved": self._approved(mail), "requester_tz": context.get("requester_tz", ""),
                "digest_item": context.get("digest_item"), "run_id": self.tracer.run_id})
        try:
            for index, action in enumerate(actions):
                if self.kill.engaged():
                    self._halt(actions, index)
                if action.status in ("cancelled", "waiting"):
                    continue
                verdict = self.guard.check(action, mail, lane)
                task = self.guard.last_task
                if not verdict.allowed:
                    self._block(action, verdict, mail)
                elif outward_blocked and action.tool in OUTWARD | {"archive"}:
                    action.status, action.detail = "cancelled", "another step of this plan was blocked"
                    self.tracer.event("cancelled", f"{action.tool} skipped: another step was blocked", action=action)
                else:
                    action.authority = verdict.authority
                    self.guard.record(action, mail, lane)
                    if self._execute(action, mail) is None:
                        self._after_failure(actions, index, action, mail)
                self._task_log(action, task)
                if plan_id:
                    self.journal.update_plan(plan_id, [a.status for a in actions])
        except KillSwitchEngaged:
            if plan_id:  # stopped on purpose: the rest of the plan does not resume by itself
                self.journal.close_plan(plan_id)
            raise
        if not self.s.dry_run:
            remember(self.ledger, actions, mail, lane, self.s, self._approved(mail), context.get("requester_tz", ""))
        if plan_id:
            self.journal.close_plan(plan_id)
        return actions

    def _approved(self, mail: Email | None) -> list[str]:
        return sorted({sender for mid, sender in self.guard.approved if mail and mid == mail.id})

    def _queue(self, actions: list[Action], mail: Email | None, lane: str, context: dict) -> list[Action]:
        if mail is not None and any((b.get("email") or {}).get("id") == mail.id and b.get("lane") == lane
                                    for b in self.outbox.queued()):
            # Planned before, and the process died before the email was marked: the first bundle stands.
            self.tracer.event("queued", f"{mail.id}: already waiting in the outbox; not queued twice", email_id=mail.id)
            for action in actions:
                if action.tool == "mark_processed":
                    self._execute(action, mail)
                elif action.status == "pending":
                    action.status, action.detail = "cancelled", "already queued"
            return actions
        queued, later = [], []
        for index, action in enumerate(actions):
            if self.kill.engaged():
                self._halt(actions, index)
            if action.status == "waiting":  # a question whose email waits (question_budget.py)
                continue
            verdict = self.guard.check(action, mail, lane)
            task = self.guard.last_task
            if not verdict.allowed:
                self._block(action, verdict, mail)
                self._task_log(action, task)
                continue
            action.authority = verdict.authority
            self.guard.record(action, mail, lane)  # counted against the run's caps now, when it is decided
            if action.tool == "mark_processed":
                later.append(action)  # after the bundle is stored, so the next poll does not plan it again
                continue
            action.status = "queued"
            queued.append(action)
            self._task_log(action, task)
        if not queued:
            for action in later:
                self._execute(action, mail)
            return actions
        due = utcnow() + timedelta(seconds=self.s.undo_seconds)
        summary = "; ".join(f"{a.tool} {_brief(a)}".strip() for a in queued if a.tool in OUTWARD)
        bundle = self.outbox.add({
            "kind": context.get("kind", "email"), "lane": lane, "run_id": self.tracer.run_id,
            "email": mail.public_view() if mail else None,
            "actions": [a.to_json() for a in queued],
            "queued_at": utcnow().isoformat(timespec="milliseconds"), "due_at": due.isoformat(timespec="milliseconds"),
            "clock": self.guard.now.isoformat(), "summary": summary[:300],
            "approved": self._approved(mail), "requester_tz": context.get("requester_tz", ""),
            "digest_item": context.get("digest_item"), "digest_items": context.get("digest_items"),
            **({"inbound": context["inbound"]} if context.get("inbound") else {}),
        })
        for action in queued:
            action.detail = bundle["id"]
        self.tracer.event("queued", f"{bundle['id']}: {summary[:100]} (sends in {self.s.undo_seconds}s unless undone)",
                          bundle=bundle["id"], due_at=bundle["due_at"], actions=[a.to_dict() for a in queued])
        for action in later:
            self._execute(action, mail)
        return actions

    def run_due(self, actions: list[Action], mail: Email | None, lane: str, requester_tz: str = "") -> list[Action]:
        """Run a bundle that came due. Every rule is checked again, except the per-run caps."""
        for index, action in enumerate(actions):
            if self.kill.engaged():
                self._halt(actions, index)
            if action.status == "cancelled":
                continue
            verdict = self.guard.check(action, mail, lane, counting=False)
            task = self.guard.last_task
            if not verdict.allowed:
                self._block(action, verdict, mail)
                self._task_log(action, task)
                for rest in actions[index + 1:]:
                    if rest.tool in OUTWARD | {"archive"}:
                        rest.status, rest.detail = "cancelled", "another step of this plan was blocked"
                        self.tracer.event("cancelled", f"{rest.tool} skipped: another step was blocked", action=rest)
                self._fallback_label(mail)
                break
            action.authority = verdict.authority
            failed = self._execute(action, mail) is None
            self._task_log(action, task)
            if failed:
                self._after_failure(actions, index, action, mail)
                break
        remember(self.ledger, actions, mail, lane, self.s, self._approved(mail), requester_tz)
        return actions

    def _fallback_label(self, mail: Email | None) -> None:
        if mail is None or self.s.dry_run or mail.id.startswith((FOLLOW_UP_PREFIX, "expiry:", owner.PREFIX,
                                                                 QUESTIONS_PREFIX, planlink.PREFIX)):  # no email
            return
        flag = Action("add_label", {"label": f"{self.s.label_prefix}/NeedsYou"}, mail.id)
        if not self.guard.check(flag, mail, counting=False).allowed:
            return
        self.tracer.event("tool_call", f"add_label {flag.args['label']} (after a step did not go out)", action=flag)
        try:
            self.mailbox.add_label(mail, flag.args["label"])
            flag.status = "done"
            self.tracer.event("tool_result", "add_label ok", action=flag)
        except Exception as exc:  # noqa: BLE001 (recorded; a failed label never stops the run)
            self.tracer.event("error", f"add_label failed: {type(exc).__name__}", action=flag)

    def _call(self, action: Action, mail: Email | None, key: str = "") -> dict:
        a = action.args

        def email() -> Email:
            return _needed(mail, action, "the email it acts on")

        def calendar() -> Calendar:
            return _needed(self.calendar, action, "a calendar")

        drafting = self.s.replies == "draft"  # Steward writes to no one: replies wait as drafts, guests are not invited
        if action.tool == "send_reply":
            if drafting:
                return self.mailbox.save_draft(email(), a["to"], a["subject"], a["body"], key=key)
            return self.mailbox.send_reply(email(), a["to"], a["subject"], a["body"], key=key)
        if action.tool == "send_to_owner":
            return self.mailbox.send_to_owner(a["to"], a["subject"], a["body"], tag=a.get("tag") or "digest", key=key)
        if action.tool == "ask_owner":
            return self.mailbox.send_to_owner(a["to"], a["subject"], a["body"], tag="question", key=key)
        if action.tool == "create_event":
            return calendar().create_event(a["title"], a["start"], a["end"], [] if drafting else a["attendees"],
                                              not_invited(a) if drafting else a["description"],
                                              key=calendar_key(action, mail))
        if action.tool == "update_event":
            return calendar().update_event(a["event_id"], a["start"], a["end"])
        if action.tool == "delete_event":
            return calendar().delete_event(a["event_id"])
        if action.tool == "place_hold":
            return calendar().place_hold(a["negotiation"], a["title"], a["start"], a["end"],
                                            key=calendar_key(action, mail))
        if action.tool == "confirm_hold":
            return calendar().confirm_hold(a["event_id"], a["title"], a["start"], a["end"],
                                              [] if drafting else a["attendees"],
                                              not_invited(a) if drafting else a["description"])
        if action.tool == "release_hold":
            return calendar().release_hold(a["event_id"])
        if action.tool == "add_work_block":
            return calendar().add_work_block(a["title"], a["start"], a["end"], key=calendar_key(action, mail))
        if action.tool == "add_label":
            return self.mailbox.add_label(email(), a["label"])
        if action.tool == "archive":
            return self.mailbox.archive(email())
        if action.tool == "mark_processed":
            return self.mailbox.mark_processed(email())
        raise ValueError(f"unknown tool {action.tool}")


def _needed(value: T | None, action: Action, what: str) -> T:
    """The email or the calendar a step works on. A step planned without it fails like any other failed call."""
    if value is None:
        raise ValueError(f"{action.tool} needs {what}, and this step has none")
    return value


def not_invited(args: dict) -> str:
    """The event's description in draft mode: who would have been invited, since nobody was."""
    who = ", ".join(str(g) for g in args.get("attendees") or [])
    note = f"Draft mode: not invited yet: {who}. Add them when you send the reply in your Drafts." if who else ""
    return "\n\n".join(p for p in (str(args.get("description") or ""), note) if p)


def remember(ledger: Ledger | None, actions: list[Action], mail: Email | None, lane: str,
             settings: Settings | None = None, approved: list[str] | None = None, requester_tz: str = "") -> None:
    """After the sends really went out: note questions, bookings and negotiations, for same-thread follow-ups."""
    if ledger is None or mail is None:
        return
    done = {a.tool: a for a in actions if a.status == "done"}
    replies = [a for a in actions if a.status == "done" and a.tool == "send_reply"]
    copies = [a for a in replies if isinstance(a.args.get("negotiation"), dict) and a.args["negotiation"].get("copy")]
    reply = next((a for a in replies if a not in copies), None)  # the answer to the sender; copies went to others
    reply_id = (getattr(reply, "result", None) or {}).get("message_id", "") if reply else ""
    at = utcnow().isoformat(timespec="seconds")
    if replies:  # for the per-person daily cap, whatever lane the reply was in
        for sent in replies:
            ledger.note_sent(str(sent.args.get("to", "")).lower(), at)
        ledger.save()
    if "ask_owner" in done:
        remember_question(ledger, done["ask_owner"], at)
    if lane == "follow_up" and reply is not None:
        record = ledger.negotiations.get(mail.id.removeprefix(FOLLOW_UP_PREFIX))
        if record is not None:
            record.update(follow_ups=record.get("follow_ups", 0) + 1, followed_up_at=at)
            record.setdefault("thread_ids", []).append(reply_id)
            record.setdefault("history", []).append({"state": record.get("state"), "at": at, "event": "follow-up"})
            ledger.save()
        return
    if lane == "meeting_change":
        if mail.id.startswith(owner.PREFIX):  # the owner's own move or cancel: the booking is named, not found
            booking = ledger.bookings.get(mail.id.removeprefix(owner.PREFIX))
        else:
            match = ledger.thread_record(mail)  # the booking this reply is in the thread of
            booking = match[2] if match and match[0] == "bookings" else None
        if booking is not None:
            if "delete_event" in done:
                booking.update(status="cancelled", cancelled_at=at)
            elif "update_event" in done:
                upd = done["update_event"].args
                booking.update(start=str(upd["start"]), end=str(upd["end"]), pending_move=False, moved_at=at)
                record = ledger.negotiations.get(booking.get("negotiation", ""))
                if record is not None:
                    record.setdefault("history", []).append({"state": "confirmed", "at": at, "event": "moved",
                                                             "start": str(upd["start"])})
            elif reply is not None:  # only times were offered: their answer moves this same event
                booking["pending_move"] = True
            if reply_id:
                booking.setdefault("thread_ids", []).append(reply_id)
            ledger.save()
            if "delete_event" in done:
                negotiate.close_finished(ledger, utcnow())
        return
    if lane in ("meeting_request", "negotiation", "negotiation_expiry") and settings is not None:
        negotiate.apply(ledger, actions, mail, lane, at, settings, requester_tz, approved)


SYNTHETIC = (FOLLOW_UP_PREFIX, "expiry:", owner.PREFIX, QUESTIONS_PREFIX, "local:", planlink.PREFIX)


def inbound_texts(mail: Email | None, context: dict | None) -> list[str]:
    """The text that came from outside: the email's sender, names, subject and body, and the senders, names and
    subjects of the digest items or records a plan repeats. A made-up email (a follow-up, a gathered question
    email) brings only its addressee's header fields: its body is Steward's own."""
    out: list[str] = []
    if mail is not None:
        out += [mail.from_addr, mail.from_name, mail.subject, *mail.reply_to, *mail.to, *mail.cc]
        if not mail.id.startswith(SYNTHETIC):
            out += [mail.body_text or "", *(mail.hidden_text or [])]
    context = context or {}
    items = [context.get("digest_item"), *(context.get("digest_items") or [])]
    for item in items:
        if isinstance(item, dict):
            out += [str(item.get(k) or "") for k in ("from", "name", "subject")]
    out += [str(x) for x in context.get("inbound") or []]
    return [t for t in out if t]


def _brief(action: Action) -> str:
    a = action.args
    if action.tool == "send_reply":
        return f"to {a.get('to')}"
    if action.tool in ("send_to_owner", "ask_owner"):
        return f"to {a.get('to')} ({a.get('subject', '')[:40]})"
    if action.tool == "create_event":
        return f"{a.get('start')} for {a.get('attendees')}"
    if action.tool == "add_work_block":
        return f"{a.get('start')} on your calendar"
    if action.tool in ("update_event", "delete_event"):
        return f"{a.get('event_id')}" + (f" to {a.get('start')}" if action.tool == "update_event" else "")
    if action.tool == "add_label":
        return a.get("label", "")
    return ""
