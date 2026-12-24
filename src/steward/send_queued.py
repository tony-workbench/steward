"""The outbox at run time: send the queued plans that are due, cancel the ones undone or stopped."""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING

from .journal import Journal, effect
from .config import Settings
from .guard import Guard
from .ledger import Ledger
from .models import Action, Email
from .outbox import Outbox
from .question_budget import PREFIX as QUESTIONS_PREFIX, still_open
from .safety import Breakers, KillSwitch, KillSwitchEngaged, read_stop
from .trace import Tracer
from .executor import utcnow, RunState, Executor, inbound_texts
from .digest import resolve_digest

if TYPE_CHECKING:
    from .backends import Calendar, Mailbox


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
    resolve_digest(settings, bundle, sent=False)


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
                  negotiations=ledger.negotiations, missions=ledger.missions, sent=ledger.sent)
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
        resolve_digest(settings, bundle, sent=True)
    else:
        resolve_digest(settings, {**bundle, "cancel_reason": "A step failed"}, sent=False)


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
