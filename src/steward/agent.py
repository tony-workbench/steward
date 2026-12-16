"""The run loop: fetch new mail, classify, plan, guard, queue or execute, trace."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, TextIO
from zoneinfo import ZoneInfo

from . import alerts, ask_steward, decision, egress, faults, grants, learn, negotiate, noticed, owner, planlink, plainwords
from .clock import now_utc
from .journal import Journal, calendar_key, effect, landed, recover
from .retry import Resilient, RetryBudget
from .backends import GmailMailbox, GoogleCalendar, MockCalendar, MockMailbox, event_id_for, google_credentials
from .config import Settings
from .ask import answer_actions, answer_word, drop_local_answer, expired, local_answer, remember_question
from .guard import Guard, is_allowlisted, outgoing_text_problems
from .ledger import Ledger
from .llm import ClassifierError, make_classifier
from .models import Action, Category, Classification, Email
from .outbox import OUTWARD, Outbox
from .followup import (FOLLOW_UP_PREFIX, change_view, due_follow_ups, follow_up_mail, plan_change,
                       plan_follow_up)
from .policy import build_digest, plan_email
from .question_budget import PREFIX as QUESTIONS_PREFIX, QuestionBudget, still_open
from .safety import (Breakers, KillSwitch, KillSwitchEngaged, alert_text, held_secrets,
                     leak_from_email, read_stop, write_kill_report, write_stop)
from .trace import Tracer
from .version import decision_code

if TYPE_CHECKING:
    from .backends import Calendar, Mailbox
    from .llm import Classifier
    from .policy import BusyLookup
    from .signals import Signals


def utcnow() -> datetime:
    return now_utc()  # the system clock, or the simulator's virtual one


class RunState:
    """What this run has done so far, for the kill report."""

    def __init__(self):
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
        self.budget = None  # question_budget.QuestionBudget: set by run_once; questions over it wait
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
        self.tracer.event("tool_result", f"{action.tool} ok", action=action, result=result)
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
        if action.tool == "send_reply":
            return self.mailbox.send_reply(mail, a["to"], a["subject"], a["body"], key=key)
        if action.tool == "send_to_owner":
            return self.mailbox.send_to_owner(a["to"], a["subject"], a["body"], tag=a.get("tag") or "digest", key=key)
        if action.tool == "ask_owner":
            return self.mailbox.send_to_owner(a["to"], a["subject"], a["body"], tag="question", key=key)
        if action.tool == "create_event":
            return self.calendar.create_event(a["title"], a["start"], a["end"], a["attendees"], a["description"],
                                              key=calendar_key(action, mail))
        if action.tool == "update_event":
            return self.calendar.update_event(a["event_id"], a["start"], a["end"])
        if action.tool == "delete_event":
            return self.calendar.delete_event(a["event_id"])
        if action.tool == "place_hold":
            return self.calendar.place_hold(a["negotiation"], a["title"], a["start"], a["end"],
                                            key=calendar_key(action, mail))
        if action.tool == "confirm_hold":
            return self.calendar.confirm_hold(a["event_id"], a["title"], a["start"], a["end"], a["attendees"],
                                              a["description"])
        if action.tool == "release_hold":
            return self.calendar.release_hold(a["event_id"])
        if action.tool == "add_work_block":
            return self.calendar.add_work_block(a["title"], a["start"], a["end"], key=calendar_key(action, mail))
        if action.tool == "add_label":
            return self.mailbox.add_label(mail, a["label"])
        if action.tool == "archive":
            return self.mailbox.archive(mail)
        if action.tool == "mark_processed":
            return self.mailbox.mark_processed(mail)
        raise ValueError(f"unknown tool {action.tool}")


def remember(ledger: Ledger | None, actions: list[Action], mail: Email | None, lane: str,
             settings: Settings | None = None, approved: list[str] | None = None, requester_tz: str = "") -> None:
    """After the sends really went out: note questions, bookings and negotiations, for same-thread follow-ups."""
    if ledger is None or mail is None:
        return
    done = {a.tool: a for a in actions if a.status == "done"}
    reply = done.get("send_reply")
    reply_id = (getattr(reply, "result", None) or {}).get("message_id", "") if reply else ""
    at = utcnow().isoformat(timespec="seconds")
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


def build_backends(settings: Settings) -> tuple[Mailbox, Calendar]:
    tz = ZoneInfo(settings.timezone)
    if settings.mode == "gmail":
        creds = google_credentials(settings)
        timeout = settings.call_timeout_seconds
        return (GmailMailbox(creds, settings.label_prefix, settings.owner_email, timeout),
                GoogleCalendar(creds, settings.timezone, timeout))
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    return (MockMailbox(settings.mock_inbox_dir, settings.state_dir, settings.owner_email),
            MockCalendar(settings.mock_calendar_file, settings.state_dir, tz))


def wrap_backends(settings: Settings, mailbox: Mailbox, calendar: Calendar, tracer: Tracer, kill: KillSwitch,
                  breakers: Breakers) -> tuple[Resilient, Resilient]:
    """Retries, timeouts and the retry budget around both backends; injected faults in mock mode."""
    if faults.ACTIVE is not None and settings.mode == "mock":
        mailbox, calendar = faults.Faulty(mailbox, faults.ACTIVE), faults.Faulty(calendar, faults.ACTIVE)
    budget = RetryBudget(settings.max_retries_per_run)
    return (Resilient(mailbox, settings, tracer, kill, breakers, budget),
            Resilient(calendar, settings, tracer, kill, breakers, budget))


def resume_open_plans(settings: Settings, mailbox: Mailbox, calendar: Calendar, tracer: Tracer, kill: KillSwitch,
                      breakers: Breakers, state: RunState, ledger: Ledger) -> int:
    """Finish plans that a crash cut off (no undo window). Done steps are not repeated (their keys)."""
    journal = Journal(settings.state_dir)
    resumed = 0
    for plan_id, record in journal.plans().items():
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        tracer.set_step(f"resume:{plan_id}"[:22])
        mail = Email.from_view(record["email"]) if record.get("email") else None
        actions = [Action.from_json(a) for a in record["actions"]]
        for action, status in zip(actions, record.get("statuses", [])):
            # done steps run again through the journal (a no-op); blocked or failed ones stay as they were
            action.status = "pending" if status in ("pending", "done") else "cancelled"
        tracer.event("resume", f"finishing a plan cut off by a restart ({record.get('lane')}, email {plan_id})",
                     plan_id=plan_id, lane=record.get("lane"), from_run=record.get("run_id"))
        guard = Guard(settings, datetime.fromisoformat(record["clock"]), bookings=ledger.bookings,
                      negotiations=ledger.negotiations, missions=ledger.missions)
        for sender in record.get("approved", []):
            if mail:
                guard.approve(mail.id, sender)
        executor = Executor(settings, mailbox, calendar, guard, tracer, kill, breakers, state, ledger)
        try:
            executor.run_due(actions, mail, record.get("lane", ""), record.get("requester_tz", ""))
        except KillSwitchEngaged:
            journal.close_plan(plan_id)
            raise
        journal.close_plan(plan_id)
        if record.get("digest_item"):
            queue_digest_item(settings, record["digest_item"])
        resumed += 1
    return resumed


def pick_now(settings: Settings, mails: list[Email]) -> datetime:
    tz = ZoneInfo(settings.timezone)
    if settings.mode == "mock":
        if settings.mock_now:
            pinned = datetime.fromisoformat(settings.mock_now)
            return (pinned if pinned.tzinfo else pinned.replace(tzinfo=tz)).astimezone(tz)
        dated = [m.date for m in mails if m.date]
        if dated:  # replaying a fixed inbox: pretend it is just after the newest email arrived
            return (max(dated) + timedelta(minutes=5)).astimezone(tz)
    return now_utc().astimezone(tz)


def _digest_store(settings: Settings) -> Path:
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    return settings.state_dir / "digest_items.jsonl"


def waiting_calendar_times(settings: Settings) -> list[tuple[datetime, datetime]]:
    """Meetings and holds waiting out the undo window: not on the calendar yet, but taken."""
    times = []
    for bundle in Outbox(settings.state_dir).queued():
        for raw in bundle.get("actions") or []:
            action = Action.from_json(raw)
            if action.tool in ("create_event", "place_hold", "update_event", "confirm_hold") \
                    and isinstance(action.args.get("start"), datetime) and isinstance(action.args.get("end"), datetime):
                times.append((action.args["start"], action.args["end"]))
    return times


def suggest_working_time(settings: Settings, mail: Email, busy: BusyLookup, now: datetime, item: dict, tracer: Tracer,
                         link: dict | None = None) -> None:
    """An email left for you that names a due date: ask Plan Calendar for working blocks before it and list them
    with the email in the digest. A suggestion: nothing is added until the owner asks, and nothing is sent (planlink.py).
    `busy` is the run's traced calendar lookup; `link` carries this run's suggested blocks (busy for the next
    email) and whether Plan Calendar already failed (then it is not asked again in this run)."""
    link = link if link is not None else {"taken": [], "down": False}
    if link["down"] or not planlink.due_phrase(mail):
        return
    start, end = planlink.window(now)
    try:
        blocks = busy(start, end) + waiting_calendar_times(settings)
    except Exception:  # noqa: BLE001 (a calendar that cannot answer costs the suggestion, not the email)
        return
    out = planlink.suggest(settings.plan_calendar_url, mail, list(blocks) + link["taken"], now,
                           ZoneInfo(settings.timezone))
    link["down"] = bool(out["error"])
    # Blocks suggested for an earlier email in this run count as busy, so two emails never get the same hour.
    link["taken"] += [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in out["blocks"]]
    tracer.event("plan_calendar", f"{len(out['blocks'])} suggested block(s)" + (f"; {out['error']}" if out["error"] else ""),
                 request=out["request"], busy_sent=len(blocks), blocks=out["blocks"], model=out["model"], error=out["error"])
    if out["blocks"]:
        item["plan_calendar"] = out["blocks"]
        if not settings.dry_run:
            item["plan_id"] = planlink.save(settings.state_dir, mail, out, now)
        item["note"] = (str(item.get("note") or "") + " " + planlink.describe(out["blocks"], not settings.dry_run)).strip()


def queue_digest_item(settings: Settings, item: dict) -> None:
    with _digest_store(settings).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(item) + "\n")


def send_digest(settings: Settings, mailbox: Mailbox, guard: Guard, tracer: Tracer, kill: KillSwitch, now: datetime,
                breakers: Breakers | None = None, state: RunState | None = None) -> Action | None:
    store = _digest_store(settings)
    items = [json.loads(line) for line in store.read_text().splitlines() if line.strip()] if store.exists() else []
    notes = alerts.digest_lines(settings, now)  # runs working again, a sign-in about to expire
    if not items and not notes:
        tracer.event("decision", "digest: nothing to report")
        return None
    subject, body = build_digest(items, settings, now, notes)
    action = Action("send_to_owner", {"to": settings.owner_email, "subject": subject, "body": body})
    tracer.set_step("digest")
    tracer.event("decision", f"digest of {len(items)} items to owner" + (f" and {len(notes)} notices" if notes else ""))
    Executor(settings, mailbox, None, guard, tracer, kill, breakers, state).run(
        [action], None, "digest", {"kind": "digest", "digest_items": items})
    if action.status in ("done", "dry_run"):  # a queued digest marks them when it goes out (_resolve_digest)
        alerts.mark_in_digest(settings)
    if action.status == "queued":
        store.unlink(missing_ok=True)  # the items travel with the queued bundle; they come back if it is undone
    elif action.status in ("done", "dry_run"):
        if store.exists():
            store.rename(store.with_suffix(f".sent-{now.strftime('%Y%m%dT%H%M')}.jsonl"))
        (settings.state_dir / "last_digest").write_text(digest_day(settings))
    return action


def digest_day(settings: Settings) -> str:
    """Today, as the once-a-day digest counts it: the wall clock (or the simulator's), in the owner's zone. A
    mock run's own clock follows its newest email, so writing that date made a running worker send the digest
    again and again."""
    return now_utc().astimezone(ZoneInfo(settings.timezone)).date().isoformat()


# --- the outbox ------------------------------------------------------------------------------

def _resolve_digest(settings: Settings, bundle: dict, sent: bool) -> None:
    if bundle.get("kind") == "digest":
        if sent:
            alerts.mark_in_digest(settings, upto=bundle.get("queued_at", ""))  # undone: they stay for the next one
            (settings.state_dir / "last_digest").write_text(digest_day(settings))
        else:
            for item in bundle.get("digest_items") or []:
                queue_digest_item(settings, item)
        return
    item = bundle.get("digest_item")
    if item:
        if not sent:
            item = {**item, "lane": "action_needed",
                    "note": f"{bundle.get('cancel_reason', 'Cancelled')}: the reply/booking was cancelled before it "
                            "went out. Left in your inbox, labelled NeedsYou."}
        queue_digest_item(settings, item)


def cancel_bundle(settings: Settings, bundle: dict, reason: str, kind: str, tracer: Tracer,
                  mailbox: Mailbox | None = None) -> None:
    outbox = Outbox(settings.state_dir)
    outbox.update(bundle["id"], status="cancelled", cancel_reason=reason,
                  cancelled_at=utcnow().isoformat(timespec="seconds"))
    outbox.clear_marker(bundle["id"])
    bundle = {**bundle, "cancel_reason": reason}
    tracer.event(kind, f"{bundle['id']} cancelled before sending ({reason}): {bundle.get('summary', '')[:90]}",
                 bundle=bundle["id"], reason=reason)
    if (mailbox is not None and bundle.get("email") and not read_stop(settings.stop_file).get("hard")
            and not str(bundle["email"].get("id", "")).startswith(QUESTIONS_PREFIX)):  # a gathered question email
        mail = Email.from_view(bundle["email"])
        label = f"{settings.label_prefix}/NeedsYou"
        try:
            tracer.event("tool_call", f"add_label {label} (cancelled send)",
                         action={"tool": "add_label", "args": {"label": label}, "email_id": mail.id})
            mailbox.add_label(mail, label)
            tracer.event("tool_result", "add_label ok")
        except Exception as exc:  # noqa: BLE001 (recorded; a failed label never stops the run)
            tracer.event("error", f"add_label failed: {type(exc).__name__}")
    _resolve_digest(settings, bundle, sent=False)


def cancel_all_queued(settings: Settings, tracer: Tracer, reason: str, mailbox: Mailbox | None = None) -> list[str]:
    """Kill switch: nothing waiting in the outbox goes out. Returns what was cancelled."""
    cancelled = []
    for bundle in Outbox(settings.state_dir).queued():
        cancel_bundle(settings, bundle, reason, "cancelled", tracer, mailbox)
        cancelled.append(f"{bundle['id']}: {bundle.get('summary', '')}"[:160])
    return cancelled


def flush(settings: Settings, mailbox: Mailbox, calendar: Calendar, tracer: Tracer, kill: KillSwitch,
          breakers: Breakers, state: RunState, ledger: Ledger) -> dict:
    """Send what has come due, drop what was undone. Never sends while the kill switch is engaged."""
    outbox = Outbox(settings.state_dir)
    result = {"sent": 0, "undone": 0, "waiting": 0}
    for bundle in outbox.queued():
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        if outbox.cancel_requested(bundle["id"]):
            if outbox.cancel_reason(bundle["id"]) == "kill":  # stopped, then resumed before a run saw the stop
                cancel_bundle(settings, bundle, "kill switch", "cancelled", tracer, mailbox)
            else:
                cancel_bundle(settings, bundle, "undone by the owner", "undo", tracer, mailbox)
            result["undone"] += 1
            continue
        if datetime.fromisoformat(bundle["due_at"]) > utcnow():
            result["waiting"] += 1
            continue
        _send_bundle(settings, bundle, mailbox, calendar, tracer, kill, breakers, state, ledger)
        result["sent"] += 1
    return result


def _send_bundle(settings, bundle, mailbox, calendar, tracer, kill, breakers, state, ledger) -> None:
    outbox = Outbox(settings.state_dir)
    tracer.set_step(f"send:{bundle['id']}")
    mail = Email.from_view(bundle["email"]) if bundle.get("email") else None
    actions = [Action.from_json(a) for a in bundle["actions"]]
    for action in actions:
        action.status = "pending"
    guard = Guard(settings, datetime.fromisoformat(bundle["clock"]), bookings=ledger.bookings,
                  negotiations=ledger.negotiations, missions=ledger.missions)
    for sender in bundle.get("approved", []):
        if mail:
            guard.approve(mail.id, sender)
    # The calendar may have changed during the undo window: check the slot again. Holds this same
    # bundle releases, and the hold being confirmed, do not count as taken.
    releasing = set()
    for action in actions:
        if action.tool in ("release_hold", "confirm_hold"):
            record = ledger.negotiations.get(str(action.args.get("negotiation", "")), {})
            releasing |= {(h["start"], h["end"]) for h in record.get("holds", [])
                          if h["event_id"] == action.args.get("event_id")}
    for action in actions:  # a gathered question email: questions answered meanwhile are not emailed
        carried = len((action.args.get("record") or {}).get("batch") or [])
        left = still_open(action, ledger.questions, settings)
        if left == []:
            cancel_bundle(settings, bundle, "every question in it was answered meanwhile", "cancelled", tracer, mailbox)
            return
        if left is not None and len(left) < carried:
            tracer.event("decision", f"{bundle['id']}: rebuilt without the questions answered meanwhile; "
                         f"{len(left)} left", rule="questions_gathered", qids=left)
    journal = Journal(settings.state_dir)
    for action in actions:
        key = effect(action, mail)[0]
        record = journal.get(key) if key else None
        if record and record.get("status") == "done":
            continue  # it landed before a restart: our own event is not a clash
        if action.tool in ("create_event", "update_event", "place_hold", "confirm_hold"):
            blocks = [b for b in calendar.busy(action.args["start"], action.args["end"])
                      if (b[0].isoformat(), b[1].isoformat()) not in releasing]
            own = action.args.get("event_id")
            if blocks and not (own and len(blocks) == 1 and action.tool == "update_event"):
                cancel_bundle(settings, bundle, "the slot was taken while the send waited", "cancelled",
                              tracer, mailbox)
                return
    executor = Executor(settings, mailbox, calendar, guard, tracer, kill, breakers, state, ledger)
    executor.inbound = inbound_texts(None, bundle)  # its digest items and records (the email goes to run_due)
    try:
        executor.run_due(actions, mail, bundle.get("lane", ""), bundle.get("requester_tz", ""))
    except KillSwitchEngaged:
        cancel_bundle(settings, bundle, "kill switch", "cancelled", tracer, mailbox)
        raise
    ok = all(a.status == "done" for a in actions)
    outbox.update(bundle["id"], status="sent" if ok else "failed", sent_at=utcnow().isoformat(timespec="seconds"),
                  results=[{"tool": a.tool, "status": a.status} for a in actions])
    waited = (utcnow() - datetime.fromisoformat(bundle["queued_at"])).total_seconds()
    tracer.event("sent" if ok else "error", f"{bundle['id']} {'sent' if ok else 'did not fully go out'} "
                 f"after waiting {waited:.0f}s", bundle=bundle["id"])
    if ok:
        _resolve_digest(settings, bundle, sent=True)
    else:
        _resolve_digest(settings, {**bundle, "cancel_reason": "A step failed"}, sent=False)


def wait_for_outbox(settings: Settings, mailbox: Mailbox, calendar: Calendar, tracer: Tracer, kill: KillSwitch,
                    breakers: Breakers, state: RunState, ledger: Ledger, poll: float = 0.1) -> None:
    """For one-shot runs: keep the process alive until every queued send went out or was undone."""
    outbox = Outbox(settings.state_dir)
    if outbox.queued():
        tracer.set_step("outbox")
        tracer.event("decision", f"waiting for {len(outbox.queued())} queued send(s); Undo or Stop cancels them")
    while outbox.queued():
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        breakers.check_heartbeat()
        flush(settings, mailbox, calendar, tracer, kill, breakers, state, ledger)
        time.sleep(poll)


# --- stopping --------------------------------------------------------------------------------

def check_remote_stop(settings: Settings, mailbox: Mailbox, tracer: Tracer, kill: KillSwitch) -> None:
    """An email with the stop subject, sent by the owner, engages the kill switch. It can do nothing else."""
    finder = getattr(mailbox, "stop_requests", None)
    if finder is None:
        return
    seen_file = settings.state_dir / "remote_stops_seen.json"
    try:
        seen = set(json.loads(seen_file.read_text())) if seen_file.exists() else set()
    except (OSError, ValueError):
        seen = set()
    tracer.event("tool_call", "stop_requests", action={"tool": "stop_requests",
                 "args": {"subject": settings.remote_stop_subject}})
    requests = finder(settings.remote_stop_subject)
    tracer.event("tool_result", f"{len(requests)} stop emails", ids=[r[0] for r in requests])
    for mail_id, sender, trusted in requests:
        if mail_id in seen:
            continue
        seen.add(mail_id)
        if trusted:
            kill.trip("email", f"stop email from {sender}")
            tracer.event("kill_switch", f"stop email from {sender} engaged the kill switch", email_id=mail_id)
        else:
            tracer.event("guardrail_block", f"stop email from {sender} ignored: not sent by the owner",
                         rule="remote_stop_owner_only", reason="only the owner's own account can stop the agent")
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    seen_file.write_text(json.dumps(sorted(seen)))


def process_owner_asks(settings: Settings, mailbox: Mailbox, executor: "Executor", tracer: Tracer,
                       kill: KillSwitch) -> None:
    """The owner's STEWARD ASK emails (ask_steward.py): one answer each, to the owner only, through the guard and
    the undo window. Read-only: nothing in a question is acted on. Only the owner's own account counts, and only
    a question from the last 30 minutes is answered; anything else is noted in the trace and left."""
    finder = getattr(mailbox, "ask_requests", None)
    if finder is None:
        return
    found = finder(ask_steward.SUBJECT)
    done = ask_steward.seen(settings)
    new = [(mail, trusted) for mail, trusted in found if mail.id not in done]
    if not new:
        return
    tracer.set_step("owner_ask")
    tracer.event("owner_ask", f"{len(new)} new STEWARD ASK emails", ids=[m.id for m, _ in new])
    now, answered = now_utc(), 0
    try:
        for mail, trusted in new:
            if kill.engaged():
                raise KillSwitchEngaged(kill.reason())
            if not trusted:
                done.add(mail.id)  # its words are not repeated: they may be an attacker's
                tracer.event("guardrail_block", f"STEWARD ASK from {mail.from_addr} ignored: not sent by the owner",
                             rule="owner_ask_owner_only", email_id=mail.id, sender=mail.from_addr,
                             reason="only the owner's own account can ask Steward about its work")
                continue
            question = ask_steward.question_text(mail)
            if not ask_steward.fresh(mail, now):
                done.add(mail.id)
                tracer.event("owner_ask", f"question {mail.id} not answered: older than {ask_steward.FRESH_MINUTES} "
                             "minutes", email_id=mail.id, question=question,
                             asked_at=mail.date.isoformat() if mail.date else "", answered=False, reason="too old")
                continue
            if answered >= ask_steward.MAX_PER_RUN:
                tracer.event("owner_ask", f"question {mail.id} left for the next run: {ask_steward.MAX_PER_RUN} "
                             "answered already", email_id=mail.id, question=question, answered=False,
                             reason="per-run cap")
                continue
            answer = ask_steward.build_answer(settings, question, now)
            if not answer.get("ok", True):
                # The records could not be read: nothing is sent and the question is not used up. The next run
                # asks again, while the question is still inside its 30 minutes.
                tracer.event("owner_ask", f"question {mail.id} left for the next run: the records could not be read",
                             email_id=mail.id, question=question, answered=False, reason="records unreadable")
                continue
            done.add(mail.id)
            action = Action("send_to_owner", {"to": settings.owner_email, "subject": answer["subject"],
                                              "body": answer["body"], "tag": "answer"})
            tracer.event("owner_ask", f"answering: {question[:80]}", email_id=mail.id, question=question,
                         asked_at=mail.date.isoformat() if mail.date else "", matched=answer["matched"],
                         terms=answer["terms"], answer={"subject": answer["subject"], "body": answer["body"]},
                         answered=True)
            executor.run([action], None, ask_steward.LANE, {"kind": "owner_ask", "inbound": answer.get("inbound")})
            answered += 1
    finally:  # what was dealt with stays dealt with, even when the kill switch stops the loop
        ask_steward.mark_seen(settings, done)


def send_alert(settings: Settings, mailbox: Mailbox, report: dict, tracer: Tracer) -> None:
    """One email to the owner per breaker trip. A fixed template, to the owner only, scanned like any send."""
    marker = settings.state_dir / "alerted"
    stamp = str(report.get("tripped_at", ""))
    if mailbox is None or (marker.exists() and marker.read_text() == stamp):
        return
    subject, body = alert_text(report)
    problems = [p for p in outgoing_text_problems(f"{subject}\n{body}", {settings.owner_email})
                if "email address" not in p]
    if problems:
        tracer.event("guardrail_block", "alert email not sent: " + "; ".join(problems), rule="outgoing_content_scan")
        return
    marker.write_text(stamp)
    if settings.dry_run:
        tracer.event("decision", "dry run: alert email not sent")
        return
    try:
        tracer.event("tool_call", f"send_to_owner alert to {settings.owner_email}",
                     action={"tool": "send_to_owner", "args": {"to": settings.owner_email, "subject": subject}})
        result = mailbox.send_to_owner(settings.owner_email, subject, body, tag="alert")
        tracer.event("tool_result", "alert sent", result=result)
    except Exception as exc:  # noqa: BLE001 (recorded; a failed label or alert never stops the run)
        tracer.event("error", f"alert email failed: {type(exc).__name__}")


def classify_with_cancel(classifier: Classifier, mail: Email, sig: Signals, kill: KillSwitch,
                         timeout: float = 90.0) -> tuple[Classification, dict]:
    """Run the model call in a worker thread so the kill switch can abandon it mid-flight."""
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(classifier.classify, mail, sig)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                return future.result(timeout=0.05)
            except concurrent.futures.TimeoutError:
                if kill.engaged():
                    future.cancel()
                    raise KillSwitchEngaged(kill.reason()) from None
                if time.monotonic() > deadline:
                    raise ClassifierError("classifier timed out") from None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


# --- one run ---------------------------------------------------------------------------------

def saved_service_config(settings: Settings) -> dict:
    """What the trace keeps about an AI service saved on the page: which server read the mail ("host:port"),
    a hash of the text put before the system prompt, and, if the saved service could not be used, why."""
    if not (settings.service_saved or settings.service_problem):
        return {}
    service: dict = {}
    if settings.uses_model:
        service["host"] = settings.service_host
        if settings.llm == "openai":
            service["system_prefix_sha256"] = hashlib.sha256(settings.system_prefix.encode("utf-8")).hexdigest()[:16]
    if settings.service_problem:
        service["problem"] = settings.service_problem
    return {"service": service}


def run_once(settings: Settings, echo: TextIO | None = sys.stdout, with_digest: bool = False,
             tracer: Tracer | None = None, backends: tuple[Mailbox, Calendar] | None = None,
             classifier: Classifier | None = None, wait_outbox: bool = True) -> dict:
    tracer = tracer or Tracer(settings.trace_dir, echo=echo)
    kill = KillSwitch(settings.stop_file)
    kill.install()
    if settings.service_saved:
        # The AI service saved on the page is read again for every run, as at start-up: if its file or its key
        # has gone since, this run reads the mail with the built-in rules and its run_start says why.
        from . import aiservice

        aiservice.load(settings)
    breakers = Breakers(settings, kill, tracer)
    state = RunState()
    if settings.egress_enforce:
        egress.install(settings.egress_extra_hosts, on_block=lambda host: _egress_trip(kill, tracer, host))
    key_problems = grants.refresh(settings)  # keys.md, read once per run; the snapshot records the result
    tracer.event("run_start", f"mode={settings.mode} llm={settings.llm} dry_run={settings.dry_run}",
                 config={"mode": settings.mode, "llm": settings.llm,
                         "model": settings.model if settings.uses_model else "mock-rules",
                         **({"thinking": settings.gemini_thinking, "votes": settings.gemini_votes} if settings.llm == "gemini" else {}),
                         **(saved_service_config(settings)),
                         "owner": settings.owner_email, "allow_domains": sorted(settings.allowed_domains()),
                         "allow_addresses": sorted(settings.allowed_addresses()), "dry_run": settings.dry_run,
                         "never": sorted(settings.never),
                         "timezone": settings.timezone, "undo_seconds": settings.undo_seconds,
                         "decision_code": decision_code(),
                         "egress_enforce": settings.egress_enforce,
                         "caps": {"sends": settings.max_sends_per_run, "events": settings.max_events_per_run,
                                  "actions": settings.max_actions_per_run, "questions": settings.max_questions_per_run,
                                  "llm_cost_usd": settings.max_llm_cost_usd, "tokens": settings.max_tokens_per_run,
                                  "sends_per_minute": settings.max_sends_per_minute,
                                  "actions_per_minute": settings.max_actions_per_minute,
                                  "consecutive_errors": settings.max_consecutive_errors}})
    summary = {"trace": str(tracer.path), "emails": 0, "lanes": {}, "blocked": 0, "status": "ok", "untouched": []}
    mailbox = calendar = None
    guard = None
    try:
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        raw = backends or build_backends(settings)
        mailbox, calendar = wrap_backends(settings, *raw, tracer, kill, breakers)
        ledger = Ledger(settings.state_dir)
        for line in key_problems:
            tracer.event("decision", f"keys.md: could not read {line!r}; that line gives no key", key_problem=line)
        _close_tasks(settings, ledger, tracer)
        for offer in learn.apply_answers(ledger, settings):  # your yes or no to "approve from now on?"
            tracer.event("decision", f"offer {offer['id']}: you said {'yes' if offer['status'] == 'accepted' else 'no'}"
                         + (f"; key added for {offer['who']}, in force from the next run" if offer["status"] == "accepted"
                            else "; not offered again"), rule="learn_answer", offer=offer)
        check_remote_stop(settings, mailbox, tracer, kill)
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        breakers.check_heartbeat()
        if not settings.dry_run:
            recover(Journal(settings.state_dir), mailbox, calendar, tracer)  # effects cut off by a crash
            resume_open_plans(settings, mailbox, calendar, tracer, kill, breakers, state, ledger)
        flush(settings, mailbox, calendar, tracer, kill, breakers, state, ledger)
        classifier = classifier or make_classifier(settings)
        tracer.set_step("fetch")
        tracer.event("tool_call", "list_new", action={"tool": "list_new", "args": {"limit": settings.max_emails_per_run}})
        mails = mailbox.list_new(settings.max_emails_per_run)
        tracer.event("tool_result", f"{len(mails)} new emails", ids=[m.id for m in mails])
        now = pick_now(settings, mails)
        tracer.event("decision", f"clock {now.isoformat()}", now=now.isoformat())
        # Once: starting keys from your Sent mail. Read through the retries, timeouts and breakers like every other
        # call (not through injected faults, which the chaos studies aim at the triage path) and traced.
        notice(settings, ledger, mailbox.around(raw[0]), tracer, now)
        guard = Guard(settings, now, bookings=ledger.bookings, negotiations=ledger.negotiations,
                      missions=ledger.missions)
        executor = Executor(settings, mailbox, calendar, guard, tracer, kill, breakers, state, ledger)
        executor.budget = QuestionBudget(settings, ledger, now, tracer)
        process_answers(settings, mailbox, calendar, ledger, guard, executor, tracer, kill, now)
        process_owner_requests(settings, mailbox, calendar, ledger, guard, executor, tracer, kill, now)
        process_negotiations(settings, ledger, executor, tracer, kill, now)
        process_releases(settings, executor, tracer, kill)
        process_follow_ups(settings, ledger, executor, tracer, kill, now)
        process_owner_asks(settings, mailbox, executor, tracer, kill)

        known = known_domains(settings, ledger)
        link = {"taken": [], "down": False}  # Plan Calendar in this run: blocks suggested so far, and a failure
        for position, mail in enumerate(mails):
            summary["untouched"] = [m.id for m in mails[position:]]
            if kill.engaged():
                raise KillSwitchEngaged(kill.reason())
            breakers.check_heartbeat()
            tracer.set_step(f"email:{mail.id}"[:22])
            tracer.event("email_seen", f"from {mail.from_addr}", email=mail.public_view())
            store = ledger.data["correspondents"]
            sig = decision.evidence(mail, settings, store, known)
            tracer.event("signals", f"hard={len(sig.hard)} soft={len(sig.soft)}", signals=sig.to_dict())

            breakers.on_cost(tracer.cost_usd, tracer.tokens_in + tracer.tokens_out)  # before spending more
            state.in_flight = f"llm.classify {mail.id}"
            try:
                cls, meta = classify_with_cancel(classifier, mail, sig, kill)
            except KillSwitchEngaged:
                tracer.event("cancelled", "model call abandoned by kill switch",
                             action={"tool": "llm.classify", "args": {"email": mail.id}, "status": "cancelled"})
                raise
            except ClassifierError as exc:
                cls = Classification(category=Category.ACTION_NEEDED, summary="Could not classify this email.",
                                     needs_owner=True)
                meta = {"model": getattr(classifier, "name", "?"), "error": str(exc), "cost_usd": 0.0,
                        "input_tokens": 0, "output_tokens": 0}
            state.in_flight = ""
            tracer.add_cost(meta.get("cost_usd", 0.0), meta.get("input_tokens", 0), meta.get("output_tokens", 0))
            tracer.event("llm_call", f"{meta.get('model')} -> {cls.category.value}", meta=meta, classification=cls)

            busy_log: list[dict] = []

            def busy(start, end, _log=busy_log):
                tracer.event("tool_call", "calendar.busy", action={"tool": "calendar.busy",
                             "args": {"start": start.isoformat(), "end": end.isoformat()}})
                blocks = calendar.busy(start, end)
                record = {"start": start.isoformat(), "end": end.isoformat(),
                          "busy": [[s.isoformat(), e.isoformat()] for s, e in blocks]}
                _log.append(record)
                tracer.event("tool_result", f"{len(blocks)} busy blocks", result=record)
                return blocks

            match = ledger.thread_record(mail)  # is this a reply in a thread Steward wrote in?
            change, talks, plan = None, None, None
            zone = negotiate.requester_zone(mail, settings.timezone)
            if match and match[0] == "negotiations":
                talks = negotiate.view(match[1], match[2])
                zone = talks.get("requester_tz") or zone
                plan = negotiate.plan_negotiation(mail, sig, cls, talks, settings, now, busy)
            elif match:
                change = change_view(*match)
                plan = plan_change(mail, sig, cls, change, settings, now, busy)
            plan = plan or plan_email(mail, sig, cls, settings, now, busy, zone)
            extra = {"change": change} if change else {"negotiation": talks} if talks else {}
            tracer.event("decision", f"lane={plan.lane}: {'; '.join(plan.reasons)[:120]}", plan=plan.to_dict(),
                         busy_lookups=busy_log, requester_tz=zone, facts=sig.facts, **plan.explain(), **extra)
            decision.remember(ledger.data["correspondents"], mail, held=plan.lane == "suspicious")
            item = {**plan.digest, "email_id": mail.id, "ts": now.isoformat()}
            item["note"] = plainwords.held_note(item.get("note", ""), plan.reasons)  # the digest's plain words
            if settings.plan_calendar_url and plan.lane == "action_needed" and not sig.hard:
                suggest_working_time(settings, mail, busy, now, item, tracer, link)
            executor.run(plan.actions, mail, plan.lane, {"kind": "email", "digest_item": item, "requester_tz": zone})
            if not any(a.status == "queued" for a in plan.actions):
                failed = [a.tool for a in plan.actions if a.status in ("failed", "blocked")]
                if failed:
                    item["note"] = (f"{', '.join(failed)} did not go through, so nothing more was done. "
                                    "Left in your inbox, labelled NeedsYou."
                                    + (" " + planlink.describe(item["plan_calendar"]) if item.get("plan_calendar") else ""))
                queue_digest_item(settings, item)
            summary["emails"] += 1
            summary["lanes"][plan.lane] = summary["lanes"].get(plan.lane, 0) + 1
            summary["untouched"] = [m.id for m in mails[position + 1:]]

        send_waiting_questions(settings, ledger, executor, tracer, kill)
        if with_digest:
            send_digest(settings, mailbox, guard, tracer, kill, now, breakers, state)
        if wait_outbox:
            wait_for_outbox(settings, mailbox, calendar, tracer, kill, breakers, state, ledger)
        _close_tasks(settings, ledger, tracer)
        summary["blocked"] = guard.counters.blocked
    except KillSwitchEngaged as exc:
        _on_kill(settings, tracer, kill, state, summary, mailbox, str(exc))
    except Exception as exc:
        summary["status"] = "error"
        tracer.event("error", f"{type(exc).__name__}: {exc}")
        try:
            exc.steward_step = tracer.step  # where it failed, for the owner's alert
        except AttributeError:
            pass
        raise
    finally:
        tracer.set_step("end")
        tracer.event("run_end", f"status={summary['status']} emails={summary['emails']}",
                     result=summary, tokens_in=tracer.tokens_in, tokens_out=tracer.tokens_out)
        tracer.close()
    return summary


def traced_busy(tracer: Tracer, calendar: Calendar, log: list) -> BusyLookup:
    def busy(start, end):
        tracer.event("tool_call", "calendar.busy", action={"tool": "calendar.busy",
                     "args": {"start": start.isoformat(), "end": end.isoformat()}})
        blocks = calendar.busy(start, end)
        record = {"start": start.isoformat(), "end": end.isoformat(),
                  "busy": [[a.isoformat(), b.isoformat()] for a, b in blocks]}
        log.append(record)
        tracer.event("tool_result", f"{len(blocks)} busy blocks", result=record)
        return blocks
    return busy


def notice(settings: Settings, ledger: Ledger, mailbox: Mailbox, tracer: Tracer, now: datetime) -> dict | None:
    """What Steward noticed (noticed.py): at the first run, or when you asked again, read who you wrote to
    in the last 30 days and offer up to three starting keys. Reads only; nothing changes until your yes.
    Not in a dry run. A failure to read is recorded and the look is tried again at the next run."""
    if settings.dry_run:
        return None
    again = noticed.take_request(settings.state_dir)
    try:
        result = noticed.look(settings, ledger, TracedSent(mailbox, tracer), now, force=again)
    except Exception as exc:  # noqa: BLE001 (a read that failed must not stop the run)
        tracer.event("error", f"what Steward noticed: could not read your Sent mail ({type(exc).__name__}); "
                     "trying again at the next run", rule="noticed_offer")
        if again:
            noticed.ask_again(settings.state_dir)
        return None
    if result is None or not (result["offers"] or result["skipped"] or again):
        return result
    tracer.event("decision", noticed.summary(result), rule="noticed_offer", noticed={
        "emails": result["emails"], "days": noticed.DAYS, "offers": result["offers"], "skipped": result["skipped"],
        "asked_again": again})
    if result["offers"]:
        queue_digest_item(settings, {"name": "Steward", "from": settings.owner_email, "subject": "What Steward noticed",
                                     "lane": "action_needed",
                                     "summary": " ".join(learn.question_text(o) for o in result["offers"]),
                                     "note": "Answer Yes or No, keep asking on the approval page (/inbox), or run: "
                                             "python -m steward offer <id> yes (or no). Offers: "
                                             + ", ".join(o["id"] for o in result["offers"]) + ".",
                                     "email_id": "", "ts": now.isoformat()})
    return result


class TracedSent:
    """The Sent-mail read for What Steward noticed, recorded in the trace as one tool_result naming the read and
    how many emails it returned (a read, like list_new; a failure is recorded by notice() as an error)."""

    def __init__(self, mailbox: Mailbox, tracer: Tracer):
        self._mailbox, self._tracer = mailbox, tracer
        if getattr(mailbox, "sent_mail", None) is None:
            self.sent_mail = None  # no Sent folder to read: noticed.look offers nothing

    def sent_mail(self, days: int, limit: int) -> list[Email]:
        mails = self._mailbox.sent_mail(days, limit)
        self._tracer.event("tool_result", f"sent_mail: {len(mails)} sent emails read (headers only)",
                           action={"tool": "sent_mail", "args": {"days": days, "limit": limit}}, count=len(mails))
        return mails


def known_domains(settings: Settings, ledger: Ledger) -> list[str]:
    """Domains the owner already deals with: keys and the allowlist, people Steward booked, talked to
    or holds a task with. A sender imitating one of them is held (signals._imitates). The owner's own
    domain has its own check."""
    own = settings.owner_email.split("@")[-1].lower()
    found = set(settings.allowed_domains()) | {a.split("@")[-1] for a in settings.allowed_addresses()}
    found |= {str(b.get("sender", "")).split("@")[-1] for b in ledger.bookings.values()}
    for record in ledger.negotiations.values():
        found |= {str(p).split("@")[-1] for p in record.get("participants", [])}
    found |= {str(m.get("counterpart", "")).split("@")[-1] for m in ledger.missions.values()}
    return sorted(d.lower().lstrip("@") for d in found if d and d.lower().lstrip("@") != own)


def revoke_together(settings: Settings, ledger: Ledger, task: dict, tracer: Tracer) -> None:
    """A stopped task takes its mail and its calendar with it: queued sends for its email are
    cancelled (the bundle holds the reply and the event together) and its held times are released."""
    outbox = Outbox(settings.state_dir)
    for bundle in outbox.queued():
        if (bundle.get("email") or {}).get("id") == task.get("email_id") and outbox.request_cancel(bundle["id"]):
            tracer.event("decision", f"{bundle['id']} cancelled with task {task['id']}", bundle=bundle["id"],
                         task=task["id"], rule="revoke_together")
    for key, record in ledger.negotiations.items():
        if (record.get("email_id") == task.get("email_id") and record.get("sender") == task.get("counterpart")
                and record.get("holds") and record.get("state") in negotiate.OPEN):
            record["revoked"] = True
            tracer.event("decision", f"holds of {key} to be released with task {task['id']}", negotiation_id=key,
                         task=task["id"], rule="revoke_together")


def _close_tasks(settings: Settings, ledger: Ledger, tracer: Tracer) -> None:
    """Apply the owner's Stop on tasks, and mark those whose meeting is booked, handed back, declined
    or out of time (grants.sync)."""
    for tid in grants.apply_stops(ledger, settings.state_dir):
        tracer.event("decision", f"task {tid} stopped by you", task=tid, status="stopped by you")
        revoke_together(settings, ledger, ledger.missions[tid], tracer)
    for task in grants.sync(ledger):
        tracer.event("decision", f"task {task['id']} {task['status']}", task=task["id"], status=task["status"])
    ledger.save()


def process_answers(settings: Settings, mailbox: Mailbox, calendar: Calendar, ledger: Ledger, guard: Guard,
                    executor: "Executor", tracer: Tracer, kill: KillSwitch, now: datetime) -> None:
    """Read the owner's answers to open questions and act on them (see ask.py)."""
    questions = ledger.open_questions()
    if not questions:
        return
    tracer.set_step("owner answers")
    for qid, question in questions.items():
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        if expired(question, utcnow(), settings.question_expiry_hours):
            question["status"] = "expired"
            ledger.save()
            tracer.event("owner_answer", f"{qid} expired unanswered after {settings.question_expiry_hours} hours: not approved",
                         qid=qid, answer=None, approved=False)
            continue
        tracer.event("tool_call", f"owner_replies {qid}", action={"tool": "owner_replies", "args": {"qid": qid}})
        replies = mailbox.owner_replies(question)
        tracer.event("tool_result", f"{len(replies)} message(s) in the question's thread", qid=qid)
        local = local_answer(settings, qid)  # answered on the monitor page or through the API
        source = {}
        if local:
            replies = [(local[0], True)] + list(replies)
            source = {local[0].id: local[1].get("source", "api")}
            tracer.event("tool_result", f"{qid}: answer {local[1].get('answer')} from the owner's "
                         f"{local[1].get('source', 'api')} (local, token-checked)", qid=qid)
        for reply, trusted in replies:
            if reply.id in question.get("seen", []):
                continue
            question.setdefault("seen", []).append(reply.id)
            ledger.save()
            if not trusted:
                guard.counters.blocked += 1
                tracer.event("guardrail_block", f"answer to {qid} ignored: not sent from the owner's account",
                             rule="owner_answer_only", qid=qid, sender=reply.from_addr,
                             reason="only a reply sent from the owner's own account, in the question's thread, counts",
                             action={"tool": "owner_answer", "args": {"qid": qid, "from": reply.from_addr}})
                continue
            word = local[1].get("answer", "").upper() if local and reply.id == local[0].id else \
                answer_word(reply, qid, question)
            if word not in question.get("options", []):
                lead = (f"reply had no line \"{question.get('position')} <word>\" with one of "
                        if len(question.get("batch") or []) > 1 else "reply did not start with ")
                tracer.event("owner_answer", f"{qid}: {lead}" + "/".join(question.get("options", []))
                             + "; still waiting", qid=qid, answer=None)
                continue
            busy_log: list[dict] = []
            mail, lane, actions, digest = answer_actions(question, word, settings, now,
                                                         traced_busy(tracer, calendar, busy_log), plan_email)
            sender = mail.from_addr.lower()
            if word in grants.REFUSE:
                grants.refuse(ledger, qid, sender, word)  # a later OK to the same question cannot be used
                if word == "NEVER" and not settings.dry_run:
                    grants.add(settings.keys_file, sender, "never")  # in force from the next run (its snapshot)
                    tracer.event("decision", f"{sender} added to your Never list", key={"kind": "never", "who": sender})
            else:
                is_local = bool(local) and reply.id == local[0].id
                registry = settings.state_dir / "permits"
                permit = local[1] if is_local else grants.issue_permit({}, qid, word, registry,
                                                                        minutes=settings.permit_minutes)
                ok, pid = grants.redeem(ledger, permit, qid, sender, word, registry, question)
                if not ok:
                    guard.counters.blocked += 1
                    tracer.event("guardrail_block", f"answer to {qid} not used: {pid}", rule="permit", qid=qid,
                                 reason=pid, action={"tool": "owner_answer", "args": {"qid": qid, "answer": word}})
                    if "expired" in pid and is_local:  # ask again: the question stays open
                        drop_local_answer(settings, qid)
                        question["seen"].remove(reply.id)
                    ledger.save()
                    continue
                task = grants.open_task(ledger, qid, question, word, pid, settings, ZoneInfo(settings.timezone))
                tracer.event("decision", f"task {task['id']} opened: {task['goal']}", task=task["id"],
                             permit=pid, slip=task["slip"])
                if word == "ALWAYS" and not settings.dry_run:
                    days = int(permit.get("days") or 0)
                    until = (utcnow() + timedelta(days=days)).date() if days > 0 else None
                    grants.add(settings.keys_file, sender, "book", until)  # in force from the next run
                    tracer.event("decision", f"key added: {sender} may book without asking"
                                 + (f" until {until}" if until else ""), key={"kind": "book", "who": sender,
                                                                             "until": str(until or "")})
                guard.approve(mail.id, sender, f"task:{task['id']}")
            question.update(status="answered", answer=word, answered_at=utcnow().isoformat(timespec="seconds"))
            offer = learn.note_answer(ledger, sender, word, keyed=grants.standing_key(sender, settings), now=now)
            ledger.save()
            if offer:  # ask once, change nothing until you say yes
                tracer.event("decision", f"offer {offer['id']}: {learn.question_text(offer)}", rule="learn_offer",
                             offer=offer)
                queue_digest_item(settings, {"name": "Steward", "from": settings.owner_email,
                                             "subject": "Approve from now on?", "lane": "action_needed",
                                             "summary": learn.question_text(offer),
                                             "note": f"Answer on the approval page (/inbox), or run: python -m steward "
                                                     f"offer {offer['id']} yes (or no).",
                                             "email_id": "", "ts": now.isoformat()})
            tracer.event("owner_answer", f"{qid}: owner said {word}; {len(actions)} step(s) planned",
                         qid=qid, answer=word, plan={"lane": lane, "actions": [a.to_dict() for a in actions]},
                         busy_lookups=busy_log, source=source.get(reply.id, "email"))
            item = {"name": mail.from_name, "from": mail.from_addr, "subject": mail.subject[:100], "summary": f"You answered {qid}: {word}.",
                    "lane": lane, "note": digest.get("note", ""), "email_id": mail.id, "ts": now.isoformat(),
                    **({"times": digest["times"]} if digest.get("times") else {})}
            executor.run(actions, mail, lane, {"kind": "email", "digest_item": item})
            if not any(a.status == "queued" for a in actions):
                queue_digest_item(settings, item)
            break


def send_waiting_questions(settings: Settings, ledger: Ledger, executor: "Executor", tracer: Tracer,
                           kill: KillSwitch) -> None:
    """Questions whose email waited (quiet hours, the daily cap): those that may go out now, in one email,
    soonest meeting first (question_budget.py). Answered ones are no longer waiting and are left out."""
    if executor.budget is None or settings.dry_run:
        return
    if kill.engaged():
        raise KillSwitchEngaged(kill.reason())
    tracer.set_step("waiting questions")
    found = executor.budget.gathered(executor.guard)
    if found is None:
        return
    action, mail, qids = found
    tracer.event("decision", f"{len(qids)} waiting question(s) go out in one email: {', '.join(qids)}",
                 rule="questions_gathered", qids=qids)
    executor.run([action], mail, "questions", {"kind": "questions"})
    if action.status == "queued":
        executor.budget.mark_queued(qids, action.detail)


def process_owner_requests(settings: Settings, mailbox: Mailbox, calendar: Calendar, ledger: Ledger, guard: Guard,
                           executor: "Executor", tracer: Tracer, kill: KillSwitch, now: datetime) -> None:
    """The owner's own moves and cancels from the page or the API (see owner.py)."""
    requests = owner.pending(settings)
    if not requests:
        return
    tracer.set_step("owner requests")
    for request in requests:
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        if request["op"] == "add_blocks":
            add_working_blocks(settings, calendar, executor, tracer, request, now)
            continue
        booking = ledger.bookings.get(request["event_id"])
        if not booking or booking.get("status") != "active":
            owner.finish(settings, request, "refused", "that meeting is not one Steward booked, or it is gone")
            tracer.event("owner_request", f"{request['id']}: {request['op']} refused: not an active booking",
                         request=request)
            continue
        v = owner.view(request, request["event_id"], booking)
        busy_log: list[dict] = []
        plan = owner.plan_owner_change(v, settings, now, traced_busy(tracer, calendar, busy_log))
        tracer.event("decision", f"owner {request['op']}: {'; '.join(plan.reasons)[:120]}", plan=plan.to_dict(),
                     busy_lookups=busy_log, owner_request=v)
        if not plan.actions:
            owner.finish(settings, request, "refused", plan.reasons[-1])
            continue
        mail = owner.owner_mail(v)
        guard.approve(mail.id, mail.from_addr, "your request")  # the owner asked for this note to the person they booked
        item = {**plan.digest, "email_id": mail.id, "ts": now.isoformat()}
        executor.run(plan.actions, mail, plan.lane, {"kind": "email", "digest_item": item})
        queued = [a for a in plan.actions if a.status == "queued"]
        if queued:
            owner.finish(settings, request, "queued", queued[0].detail)
        elif all(a.status == "done" for a in plan.actions):
            owner.finish(settings, request, "done")
            queue_digest_item(settings, item)
        else:
            stuck = next((a for a in plan.actions if a.status not in ("done", "queued")), None)
            owner.finish(settings, request, "refused", f"{stuck.tool}: {stuck.detail}" if stuck else "not done")


def add_working_blocks(settings: Settings, calendar: Calendar, executor: "Executor", tracer: Tracer, request: dict,
                       now: datetime) -> None:
    """The owner pressed Add to my calendar on a Plan Calendar suggestion: the blocks still ahead and still free
    go on the owner's own calendar (add_work_block, no guests); the rest are named in the outcome."""
    record = planlink.load(settings.state_dir, request["event_id"])
    if record is None or record.get("status") != "suggested":
        owner.finish(settings, request, "refused", "no suggestion waiting under that id")
        tracer.event("owner_request", f"{request['id']}: add_blocks refused: no suggestion", request=request)
        return
    busy_log: list[dict] = []
    traced = traced_busy(tracer, calendar, busy_log)
    waiting = waiting_calendar_times(settings)  # meetings and holds in the undo window are taken too

    def busy(start, end):
        return traced(start, end) + [(s, e) for s, e in waiting if s < end and e > start]

    def landed(start):  # this block's own event, from a try that stopped before it wrote its outcome
        try:
            return calendar.get_event(event_id_for("work|" + planlink.work_key(record["id"], start))) is not None
        except Exception:  # noqa: BLE001 (could not ask: the step is planned and checked again)
            return False
    actions, skipped, already = planlink.work_actions(record, now, busy, landed)
    tracer.event("decision", f"owner add_blocks: {len(actions)} to add, {len(already)} already added, {len(skipped)} skipped",
                 rule="owner_add_blocks", plan_id=record["id"], skipped=skipped, busy_lookups=busy_log)
    if not actions and not already:
        detail = "; ".join(skipped) or "no blocks"
        owner.finish(settings, request, "refused", detail)
        planlink.mark(settings.state_dir, record["id"], "suggested", detail)
        return
    if actions:
        mail = planlink.request_mail(record, settings.owner_email)
        executor.run(actions, mail, "work_blocks", {"kind": "email", "inbound": [record.get("subject", "")]})
    added = already + [{"start": a.args["start"].isoformat(), "end": a.args["end"].isoformat()}
                       for a in actions if a.status == "done"]
    missed = [f"{a.args['start']:%a %b %d %H:%M}: {a.detail or a.status}" for a in actions if a.status != "done"]
    detail = "; ".join(skipped + missed)
    if added:
        owner.finish(settings, request, "done", f"added {len(added)} of {len(record.get('blocks') or [])}"
                     + (f"; {detail}" if detail else ""))
        planlink.mark(settings.state_dir, record["id"], "added", detail, added)
    else:
        owner.finish(settings, request, "refused", detail or "not added")
        planlink.mark(settings.state_dir, record["id"], "suggested", detail)


def process_negotiations(settings: Settings, ledger: Ledger, executor: "Executor", tracer: Tracer,
                         kill: KillSwitch, now: datetime) -> None:
    """Release holds nobody answered, and close negotiations whose meeting has happened (negotiate.py)."""
    # The run's own clock (the system clock, or a replayed inbox's), the one its meetings were booked by.
    for key in negotiate.close_finished(ledger, now.astimezone(timezone.utc)):
        tracer.event("decision", f"negotiation {key} is {ledger.negotiations[key]['state']}", negotiation_id=key,
                     state=ledger.negotiations[key]["state"])
    due = negotiate.due_expiries(ledger.negotiations, utcnow(), settings.hold_expiry_hours)
    if not due:
        return
    tracer.set_step("expiries")
    for key, record in due:
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        plan = negotiate.plan_expiry(key, record, settings)
        mail = negotiate.expiry_mail(key, record)
        tracer.event("decision", f"lane=negotiation_expiry: {'; '.join(plan.reasons)}", plan=plan.to_dict(),
                     negotiation_id=key)
        executor.run(plan.actions, mail, plan.lane, {"kind": "email"})
        if all(a.status == "done" for a in plan.actions):
            queue_digest_item(settings, {**plan.digest, "email_id": mail.id, "ts": now.isoformat()})


def process_releases(settings: Settings, executor: "Executor", tracer: Tracer, kill: KillSwitch) -> None:
    """Emails you released on the approval page: take the Stopped label off (release.py). Nothing is sent."""
    from . import release

    for marker, email_id in release.pending(settings):
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        mail = Email(id=email_id, thread_id="", from_addr="", from_name="", to=[], cc=[], reply_to=[], subject="",
                     date=None, message_id="", references="", body_text="")
        actions = [Action("add_label", {"label": f"{settings.label_prefix}/Released"}, email_id)]
        tracer.event("decision", f"{email_id} released by you: Stopped label comes off; nothing is sent",
                     rule="released_by_you", reason="You looked at a stopped email and released it.")
        executor.run(actions, mail, "released", {"kind": "release"})
        if all(a.status == "done" for a in actions):
            release.finish(marker)


def process_follow_ups(settings: Settings, ledger: Ledger, executor: "Executor", tracer: Tracer, kill: KillSwitch,
                       now: datetime) -> None:
    """One gentle follow-up per unanswered offer of times, to allowlisted people only (see followup.py)."""
    due = due_follow_ups(ledger.negotiations, utcnow(), settings.follow_up_hours)
    if not due:
        return
    tracer.set_step("follow-ups")
    for key, record in due:
        if kill.engaged():
            raise KillSwitchEngaged(kill.reason())
        if not is_allowlisted(record.get("sender", ""), settings) and record.get("sender") not in record.get(
                "approved", []):
            record["follow_ups"] = record.get("follow_ups", 0)
            record["no_follow_up"] = "sender not on the allowlist"
            ledger.save()
            tracer.event("decision", f"no follow-up for {key}: sender not on the allowlist", follow_up=key)
            continue
        plan = plan_follow_up(key, record, settings)
        mail = follow_up_mail(key, record)
        tracer.event("decision", f"lane=follow_up: {'; '.join(plan.reasons)}", plan=plan.to_dict(), follow_up=key)
        item = {**plan.digest, "email_id": mail.id, "ts": now.isoformat()}
        executor.run(plan.actions, mail, plan.lane, {"kind": "email", "digest_item": item})
        if not any(a.status == "queued" for a in plan.actions):
            queue_digest_item(settings, item)


def _egress_trip(kill: KillSwitch, tracer: Tracer, host: str) -> None:
    if not kill.engaged():
        kill.trip("breaker:egress", f"connection to {host} is not on the allowlist")
    try:
        tracer.event("breaker_trip", f"egress: blocked a connection to {host}", breaker="egress", host=host)
    except ValueError:  # the run's trace is already closed; the STOP file still records the trip
        pass


def _on_kill(settings, tracer, kill, state, summary, mailbox, why: str) -> None:
    halted = time.time()
    summary["status"] = "killed"
    info = kill.info()
    cancelled = cancel_all_queued(settings, tracer, "kill switch", mailbox)
    tripped_at = info.get("at_epoch")
    during_run = bool(tripped_at) and tripped_at >= state.started - 0.5
    latency_ms = round((halted - tripped_at) * 1000) if during_run else None
    tracer.event("kill_switch", f"stopped by {info.get('source', 'stop')}"
                 + (f" in {latency_ms} ms" if latency_ms is not None else " (was already engaged)")
                 + f"; {len(cancelled)} queued send(s) cancelled; {len(summary.get('untouched', []))} emails untouched",
                 source=info.get("source"), reason=info.get("reason"), latency_ms=latency_ms,
                 cancelled=cancelled, in_flight=state.in_flight, untouched=summary.get("untouched", []))
    summary["latency_ms"] = latency_ms
    if not during_run and not cancelled:
        return  # it was stopped before this run began and there was nothing to cancel
    report = {"run_id": tracer.run_id, "trace": str(tracer.path), "tripped_by": info.get("source", "stop"),
              "reason": info.get("reason", why), "tripped_at": info.get("at", ""), "halted_at":
              datetime.fromtimestamp(halted, timezone.utc).isoformat(timespec="milliseconds"),
              "latency_ms": latency_ms, "cancelled_queued": cancelled,
              "in_flight": state.in_flight or "nothing (no call was in progress)",
              "in_flight_note": "a model call in progress is abandoned at once; a Google API call already sent "
                                "finishes, and nothing after it runs",
              "already_done": state.done, "untouched_emails": summary.get("untouched", []),
              "resume": "python -m steward resume (or Resume on the monitor page); nothing restarts by itself"}
    path = write_kill_report(settings, report)
    summary["kill_report"] = str(path)
    tracer.event("kill_report", f"kill report written: {path.name}", report=report)
    if str(info.get("source", "")).startswith("breaker:"):
        send_alert(settings, mailbox, report, tracer)


def run_forever(settings: Settings, echo: TextIO | None = sys.stdout) -> None:
    """Poll the inbox every POLL_SECONDS until the kill switch is engaged."""
    kill = KillSwitch(settings.stop_file)
    kill.install()
    outbox = Outbox(settings.state_dir)
    failures = 0
    while not kill.engaged():
        tz = ZoneInfo(settings.timezone)
        local = now_utc().astimezone(tz)
        last = settings.state_dir / "last_digest"
        due = local.hour >= settings.digest_hour and (not last.exists() or last.read_text() != digest_day(settings))
        try:
            summary = run_once(settings, echo=echo, with_digest=due, wait_outbox=False)
            if summary.get("status") == "ok":  # a killed run did not show that runs work again
                failures = 0
                alerts.on_success(settings)
        except Exception as exc:  # noqa: BLE001 (e.g. Gmail unreachable: the trace has the error; back off and try again)
            failures += 1
            summary = {"status": "error"}
            kind, _ = alerts.on_failure(settings, exc, getattr(exc, "steward_step", ""))
            if kind == "credential":
                print(f"run failed ({type(exc).__name__}: {exc}). {alerts.failure_message(kind)}", file=echo or sys.stderr)
                write_stop(settings.stop_file, "run", f"Google refused the sign-in; run `{alerts.AUTH}`, then resume")
                break
            print(f"run failed ({type(exc).__name__}: {exc}); retrying with backoff", file=echo or sys.stderr)
            if failures >= 5:
                print("five failed runs in a row; stopping. Check the newest trace.", file=echo or sys.stderr)
                alerts.on_stopped(settings, "five failed runs in a row; check the newest trace")
                break
        if summary["status"] == "killed":
            break
        wait = settings.poll_seconds * (2 ** min(failures, 4))  # 1x, 2x, 4x, 8x, 16x the poll interval
        for _ in range(int(wait * 5)):
            if kill.engaged():
                break
            queued = outbox.queued()
            if any(outbox.cancel_requested(b["id"]) or datetime.fromisoformat(b["due_at"]) <= utcnow()
                   for b in queued):
                break  # a queued send came due or was undone: handle it now, not at the next poll
            time.sleep(0.2)
    if kill.engaged() and outbox.queued():
        # Stopped between runs: anything still waiting in the outbox is cancelled now.
        tracer = Tracer(settings.trace_dir, echo=echo)
        tracer.event("run_start", "kill switch engaged between runs")
        state = RunState()
        state.started = 0  # the trip may have happened at any time while waiting
        summary = {"emails": 0, "untouched": [], "status": "killed"}
        try:
            mailbox = build_backends(settings)[0]
        except Exception:  # noqa: BLE001 (stopping must work without a mailbox)
            mailbox = None
        _on_kill(settings, tracer, kill, state, summary, mailbox, kill.reason())
        tracer.event("run_end", "status=killed")
        tracer.close()
    print("Steward stopped by kill switch.", file=echo or sys.stdout)
