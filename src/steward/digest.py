"""The daily digest: the items a run saves for it, and sending it once a day."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from . import alerts
from .clock import now_utc
from .config import Settings
from .guard import Guard
from .models import Action
from .policy import build_digest
from .safety import Breakers, KillSwitch
from .trace import Tracer
from .executor import RunState, Executor

if TYPE_CHECKING:
    from .backends import Mailbox


def _digest_store(settings: Settings) -> Path:
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    return settings.state_dir / "digest_items.jsonl"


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
    if action.status in ("done", "dry_run"):  # a queued digest marks them when it goes out (resolve_digest)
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

def resolve_digest(settings: Settings, bundle: dict, sent: bool) -> None:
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
