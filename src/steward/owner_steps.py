"""The steps of a run that carry out what the owner said: answers to questions, asks, changes to a
meeting, working blocks, and approvals taken back."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from . import ask_steward, grants, learn, negotiate, owner, planlink
from .clock import now_utc
from .backends import event_id_for
from .config import Settings
from .ask import answer_actions, answer_word, drop_local_answer, expired, local_answer
from .guard import Guard
from .ledger import Ledger
from .models import Action, Email
from .outbox import Outbox
from .policy import plan_email
from .safety import KillSwitch, KillSwitchEngaged
from .trace import Tracer
from .executor import utcnow, Executor
from .digest import queue_digest_item
from .send_queued import waiting_calendar_times

if TYPE_CHECKING:
    from .backends import Calendar, Mailbox
    from .policy import BusyLookup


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


def close_tasks(settings: Settings, ledger: Ledger, tracer: Tracer) -> None:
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
                registry = settings.state_dir / "permits"
                is_local = local is not None and reply.id == local[0].id
                if local is not None and is_local:
                    permit = local[1]
                else:
                    permit = grants.issue_permit({}, qid, word, registry, minutes=settings.permit_minutes)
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
