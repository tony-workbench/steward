"""Exactly-once side effects: an idempotency key per effect and a write-ahead journal.

Every outward step (a send, a calendar change, a hold) gets a key that is the same every time
the same decision is carried out: the email it answers and the recipient for a reply, the
event's own id for a calendar change. The key travels with the effect itself:

- in the message, as a deterministic `Message-ID` and an `X-Steward-Key` header, so Gmail's
  Sent folder can be searched for it (`rfc822msgid:`);
- in the event, as its id (derived from the key) and `extendedProperties.private.key`.

Before the call, the executor writes an *intent* record to `.steward/journal.json`; after it,
a *done* record with the result. A key that is already done is never carried out again. If the
process dies between the two, the next start finds the dangling intent and asks Gmail or
Calendar whether the effect landed (`recover`): if it did, the record becomes done and nothing
is repeated; if it did not, the record is dropped and the step runs again.

A plan that was being carried out when the process died (with no undo window) is kept here
too, as an *open plan*, and is finished on the next start instead of being planned again, so a
booking that landed cannot make the same request look "taken" on the second try.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from .backends import event_id_for
from .outbox import atomic_write

if TYPE_CHECKING:
    from .backends import Calendar, Mailbox
    from .models import Action, Email
    from .trace import Tracer

KEEP = 2000  # finished effects kept; older ones are dropped (their emails are long processed)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def calendar_key(action: Action, mail: Email | None) -> str:
    """The key the calendar backends derive the event id from (unchanged from earlier versions)."""
    a = action.args
    if action.tool == "create_event":
        if a.get("negotiation"):  # one event per negotiation, whichever reply settles it
            return f"{a['negotiation']}|{a['start'].isoformat()}"
        return (mail.message_id or mail.id) if mail else ""
    if action.tool == "place_hold":
        return f"{a['negotiation']}|{a['round']}|{a['start'].isoformat()}"
    if action.tool == "add_work_block":  # planlink.work_key
        return f"{a['plan']}|{a['start'].isoformat()}"
    return ""


def effect(action: Action, mail: Email | None) -> tuple[str, dict]:
    """(idempotency key, how to check whether it landed). An empty key: not journaled."""
    a, t = action.args, action.tool
    mail_id = mail.id if mail else ""
    if t == "send_reply":
        return f"reply|{mail_id}|{a['to']}", {"kind": "sent"}
    if t in ("send_to_owner", "ask_owner"):
        return f"{t}|{mail_id}|{digest(a['subject'] + chr(10) + a['body'])}", {"kind": "sent"}
    if t == "create_event":
        key = calendar_key(action, mail)
        return f"event|{key}", {"kind": "exists", "event_id": event_id_for(key)}
    if t == "place_hold":
        key = calendar_key(action, mail)
        return f"hold|{key}", {"kind": "exists", "event_id": event_id_for("hold|" + key)}
    if t == "add_work_block":
        key = calendar_key(action, mail)
        return f"work|{key}", {"kind": "exists", "event_id": event_id_for("work|" + key)}
    if t == "confirm_hold":
        return f"confirm|{a['event_id']}", {"kind": "confirmed", "event_id": a["event_id"]}
    if t in ("release_hold", "delete_event"):
        return f"{t}|{a['event_id']}", {"kind": "gone", "event_id": a["event_id"]}
    if t == "update_event":
        return (f"update|{a['event_id']}|{a['start'].isoformat()}",
                {"kind": "moved", "event_id": a["event_id"], "start": a["start"].isoformat()})
    return "", {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Journal:
    def __init__(self, state_dir: Path):
        self.file = state_dir / "journal.json"
        self.data = self._load()

    def _load(self) -> dict:
        try:
            data = json.loads(self.file.read_text()) if self.file.exists() else {}
        except (OSError, ValueError):
            data = {}
        return {"effects": data.get("effects", {}), "plans": data.get("plans", {})}

    def _save(self) -> None:
        effects = self.data["effects"]
        if len(effects) > KEEP:
            done = [k for k, v in effects.items() if v.get("status") == "done"]
            for key in done[: len(effects) - KEEP]:
                effects.pop(key, None)
        atomic_write(self.file, self.data)

    # --- effects ---------------------------------------------------------------------------
    def get(self, key: str) -> dict | None:
        self.data = self._load()
        return self.data["effects"].get(key)

    def intent(self, key: str, tool: str, run_id: str, check: dict) -> None:
        self.data = self._load()  # other executors in this run may have written since
        self.data["effects"][key] = {"status": "intent", "tool": tool, "run_id": run_id, "check": check, "at": _now()}
        self._save()

    def done(self, key: str, result: dict | None, how: str = "call") -> None:
        self.data = self._load()  # other executors in this run may have written since
        record = self.data["effects"].setdefault(key, {})
        record.update(status="done", result=result or {}, how=how, done_at=_now())
        self._save()

    def drop(self, key: str) -> None:
        self.data = self._load()  # other executors in this run may have written since
        if self.data["effects"].pop(key, None) is not None:
            self._save()

    def dangling(self) -> dict[str, dict]:
        self.data = self._load()  # other executors in this run may have written since
        return {k: v for k, v in self.data["effects"].items() if v.get("status") == "intent"}

    # --- open plans --------------------------------------------------------------------------
    def open_plan(self, plan_id: str, record: dict) -> None:
        self.data = self._load()  # other executors in this run may have written since
        self.data["plans"][plan_id] = {**record, "opened_at": _now()}
        self._save()

    def update_plan(self, plan_id: str, statuses: list[str]) -> None:
        self.data = self._load()  # other executors in this run may have written since
        if plan_id in self.data["plans"]:
            self.data["plans"][plan_id]["statuses"] = statuses
            self._save()

    def close_plan(self, plan_id: str) -> None:
        self.data = self._load()  # other executors in this run may have written since
        if self.data["plans"].pop(plan_id, None) is not None:
            self._save()

    def plans(self) -> dict[str, dict]:
        self.data = self._load()  # other executors in this run may have written since
        return dict(self.data["plans"])


def landed(check: dict, key: str, mailbox: Mailbox, calendar: Calendar | None) -> dict | None:
    """Ask Gmail or Calendar whether an effect whose result was never recorded did happen."""
    kind = check.get("kind")
    if kind == "sent":
        return mailbox.find_sent(key)
    if calendar is None:  # a run with no calendar (the digest) made no calendar change to look for
        return None
    event = calendar.get_event(check["event_id"]) if check.get("event_id") else None
    if kind == "exists":
        return event
    if kind == "confirmed":
        return event if event and event.get("steward") == "booking" else None
    if kind == "gone":
        return {"event_id": check["event_id"], "gone": True} if event is None else None
    if kind == "moved":
        if event and event.get("start", "")[:16] == check.get("start", "")[:16]:
            return event
        return None
    return None


def recover(journal: Journal, mailbox: Mailbox, calendar: Calendar, tracer: Tracer) -> dict:
    """On start: settle every intent that has no result (the process died in between)."""
    report: dict[str, list[str]] = {"landed": [], "not_landed": [], "unknown": []}
    for key, record in journal.dangling().items():
        try:
            hit = landed(record.get("check", {}), key, mailbox, calendar)
        except Exception as exc:  # noqa: BLE001 (cannot tell now: leave it, the executor will check again)
            report["unknown"].append(key)
            tracer.event("reconcile", f"{record.get('tool')}: could not check ({type(exc).__name__}); left open",
                         key=key, outcome="unknown")
            continue
        if hit:
            journal.done(key, hit, how="reconciled")
            report["landed"].append(key)
            tracer.event("reconcile", f"{record.get('tool')} had landed before the restart; not repeated",
                         key=key, outcome="landed", result=hit)
        else:
            journal.drop(key)
            report["not_landed"].append(key)
            tracer.event("reconcile", f"{record.get('tool')} had not landed before the restart; it will run again",
                         key=key, outcome="not_landed")
    return report
