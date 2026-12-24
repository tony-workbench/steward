"""The run loop: fetch new mail, classify, plan, guard, queue or execute, trace."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, TextIO
from zoneinfo import ZoneInfo

from . import alerts, decision, egress, faults, grants, learn, negotiate, noticed, planlink, plainwords
from .clock import now_utc
from .journal import Journal, recover
from .retry import Resilient, RetryBudget
from .backends import GmailMailbox, GoogleCalendar, MockCalendar, MockMailbox, google_credentials
from .config import Settings
from .guard import Guard, is_allowlisted, outgoing_text_problems
from .ledger import Ledger
from .llm import ClassifierError, make_classifier
from .models import Action, Category, Classification, Email
from .outbox import Outbox
from .followup import (change_view, due_follow_ups, follow_up_mail, plan_change,
                       plan_follow_up)
from .policy import plan_email
from .question_budget import QuestionBudget
from .safety import Breakers, KillSwitch, KillSwitchEngaged, alert_text, write_kill_report, write_stop
from .trace import Tracer
from .version import decision_code
from .executor import SYNTHETIC, Executor, RunState, inbound_texts, not_invited, remember, utcnow
from .digest import queue_digest_item, send_digest, digest_day
from .send_queued import cancel_all_queued, cancel_bundle, flush, wait_for_outbox, waiting_calendar_times
from .owner_steps import (add_working_blocks, close_tasks, process_answers, process_owner_asks,
                          process_owner_requests, revoke_together, send_waiting_questions,
                          suggest_working_time, traced_busy)

if TYPE_CHECKING:
    from .backends import Calendar, Mailbox
    from .llm import Classifier
    from .signals import Signals


# The Executor, the digest, the queued sends and the owner steps live in their own modules; the names stay
# importable from here, where the rest of the code and the tests look for them.
__all__ = [
    "Executor", "RunState", "SYNTHETIC", "add_working_blocks", "cancel_all_queued", "cancel_bundle", "digest_day",
    "flush", "inbound_texts", "not_invited", "process_answers", "process_owner_asks", "process_owner_requests",
    "queue_digest_item", "remember", "revoke_together", "send_digest", "send_waiting_questions",
    "suggest_working_time", "traced_busy", "utcnow", "wait_for_outbox", "waiting_calendar_times",
]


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
                      negotiations=ledger.negotiations, missions=ledger.missions, sent=ledger.sent)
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


def prune_traces(settings: Settings) -> int:
    """Delete the run files (trace and summary) older than TRACE_KEEP_DAYS; nothing else in the folder."""
    if settings.trace_keep_days <= 0 or not settings.trace_dir.is_dir():
        return 0
    limit, gone = time.time() - settings.trace_keep_days * 86400, 0
    for path in settings.trace_dir.glob("run-*"):
        try:
            if path.is_file() and path.suffix in (".jsonl", ".json") and path.stat().st_mtime < limit:
                path.unlink(missing_ok=True)
                gone += 1
        except OSError:  # another run removed it first
            continue
    return gone


def run_once(settings: Settings, echo: TextIO | None = sys.stdout, with_digest: bool = False,
             tracer: Tracer | None = None, backends: tuple[Mailbox, Calendar] | None = None,
             classifier: Classifier | None = None, wait_outbox: bool = True) -> dict:
    prune_traces(settings)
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
                         **({"replies": "draft"} if settings.replies == "draft" else {}),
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
    summary: dict[str, Any] = {"trace": str(tracer.path), "emails": 0, "lanes": {}, "blocked": 0, "status": "ok", "untouched": []}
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
        close_tasks(settings, ledger, tracer)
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
        more = bool(getattr(mailbox, "more_waiting", False))
        tracer.event("tool_result", f"{len(mails)} new emails" + (", more waiting for the next run" if more else ""),
                     ids=[m.id for m in mails])
        now = pick_now(settings, mails)
        tracer.event("decision", f"clock {now.isoformat()}", now=now.isoformat())
        # Once: starting keys from your Sent mail. Read through the retries, timeouts and breakers like every other
        # call (not through injected faults, which the chaos studies aim at the triage path) and traced.
        notice(settings, ledger, mailbox.around(raw[0]), tracer, now)
        guard = Guard(settings, now, bookings=ledger.bookings, negotiations=ledger.negotiations,
                      missions=ledger.missions, sent=ledger.sent, waiting=Outbox(settings.state_dir).replies_waiting)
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
        close_tasks(settings, ledger, tracer)
        summary["blocked"] = guard.counters.blocked
    except KillSwitchEngaged as exc:
        _on_kill(settings, tracer, kill, state, summary, mailbox, str(exc))
    except Exception as exc:
        summary["status"] = "error"
        tracer.event("error", f"{type(exc).__name__}: {exc}")
        alerts.failed_at(exc, tracer.step)  # for the owner's alert
        raise
    finally:
        tracer.set_step("end")
        tracer.event("run_end", f"status={summary['status']} emails={summary['emails']}",
                     result=summary, tokens_in=tracer.tokens_in, tokens_out=tracer.tokens_out)
        tracer.close()
    return summary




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
        # None when there is no Sent folder to read: noticed.look offers nothing
        self.sent_mail: Callable[[int, int], list[Email]] | None = (
            None if getattr(mailbox, "sent_mail", None) is None else self._read)

    def _read(self, days: int, limit: int) -> list[Email]:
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
