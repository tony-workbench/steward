"""Learning from your answers, without ever deciding for you.

When you approve the same person three times in a row, or three times in a row for people at the same
organisation (two or more of them, on a domain that is not public mail), Steward asks you once:
"Approve them from now on, without asking?" Only your yes adds a key (keys.md, which you can revoke
on the approval page); a no is remembered and that offer is not made again. A decline (IGNORE or
NEVER) resets the count, so "in a row" means in a row.

Offers live in the ledger (written only by the agent's run). Your answer to one is a small file,
state_dir/offer_answers/L-xxxx.json, written by the page, the API or the CLI and applied by the next
run, the same way answers to questions are."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from . import grants

if TYPE_CHECKING:
    from .config import Settings
    from .ledger import Ledger

STREAK = 3
APPROVE = ("ONCE", "BOOK", "PROPOSE")  # ALWAYS already adds a key; it needs no offer
REFUSE = ("IGNORE", "NEVER")
OID = re.compile(r"L-[0-9a-f]{6}")


def _public(domain: str) -> bool:
    from .config import PUBLIC_MAIL_DOMAINS

    return domain in PUBLIC_MAIL_DOMAINS


def _state(ledger) -> dict:
    state = ledger.data.setdefault("learning", {})
    state.setdefault("streaks", {})
    state.setdefault("offers", {})
    return state


def _offered(state: dict, who: str) -> bool:
    return any(o["who"] == who for o in state["offers"].values())


def note_answer(ledger: Ledger, sender: str, word: str, keyed: str = "", now: datetime | None = None) -> dict | None:
    """Count this answer; return a new offer when a streak reaches three, else None. `keyed` is the
    key that already covers the sender, if any (then there is nothing to offer)."""
    sender = sender.lower().strip()
    if "@" not in sender:
        return None
    domain = sender.split("@", 1)[1]
    org = None if _public(domain) else "@" + domain
    state = _state(ledger)
    streaks = state["streaks"]
    if word in REFUSE or word == "ALWAYS":
        for target in (sender, org):
            if target:
                streaks.pop(target, None)
        return None
    if word not in APPROVE:
        return None
    person = streaks.setdefault(sender, {"n": 0, "people": []})
    person["n"] += 1
    if org:
        group = streaks.setdefault(org, {"n": 0, "people": []})
        group["n"] += 1
        if sender not in group["people"]:
            group["people"].append(sender)
    if keyed:
        return None
    candidates = [(sender, "person", person)]
    if org:
        candidates.insert(0, (org, "organisation", streaks[org]))  # one key for the whole organisation first
    for target, kind, streak in candidates:
        if streak["n"] < STREAK or _offered(state, target):
            continue
        if kind == "organisation" and len(streak["people"]) < 2:
            continue
        oid = "L-" + hashlib.sha256(f"{target}|{len(state['offers'])}".encode()).hexdigest()[:6]
        offer = {"id": oid, "who": target, "kind": kind, "approvals": streak["n"], "people": list(streak["people"]) or [target],
                 "status": "open", "asked_at": (now or datetime.now()).isoformat(timespec="seconds")}
        state["offers"][oid] = offer
        return offer
    return None


def offers(ledger: Ledger, status: str = "") -> list[dict]:
    return [o for o in _state(ledger)["offers"].values() if not status or o["status"] == status]


def question_text(offer: dict) -> str:
    who = offer["who"]
    if offer.get("origin") == "noticed":  # noticed.py: from the owner's Sent mail, once
        if offer["kind"] == "organisation":
            ask = (f"You wrote to {len(offer.get('people') or [])} people at {who[1:]} {offer['sent']} times in "
                   f"{offer['days']} days. Book meetings with anyone at {who} without asking? This covers everyone "
                   f"with an address ending in {who}, not only the people you wrote to.")
        else:
            ask = f"You wrote to {who} {offer['sent']} times in {offer['days']} days. Book their meetings without asking?"
        return ask + " Only your yes changes anything; you can revoke it on the approval page."
    whom = f"people at {who[1:]}" if offer["kind"] == "organisation" else who
    return (f"You approved {whom} {offer['approvals']} times in a row. Approve {whom} from now on, without asking? "
            "Only your yes changes anything; you can revoke it on the approval page.")


def answer_file(state_dir: Path, oid: str) -> Path:
    return state_dir / "offer_answers" / f"{oid}.json"


def write_answer(state_dir: Path, oid: str, yes: bool, source: str) -> dict:
    if not OID.fullmatch(oid):
        raise ValueError("bad offer id")
    path = answer_file(state_dir, oid)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"offer": oid, "answer": "yes" if yes else "no", "source": source}
    with path.open("x", encoding="utf-8") as fh:  # one answer per offer
        fh.write(json.dumps(record))
    return record


def apply_answers(ledger: Ledger, settings: Settings, now: datetime | None = None) -> list[dict]:
    """The run applies waiting answers: a yes adds the key, a no is remembered. Returns what changed."""
    done = []
    folder = settings.state_dir / "offer_answers"
    for path in sorted(folder.glob("L-*.json")) if folder.exists() else []:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        offer = _state(ledger)["offers"].get(path.stem)
        if offer is None or offer["status"] != "open":
            path.rename(path.with_suffix(".done"))
            continue
        yes = record.get("answer") == "yes"
        offer.update(status="accepted" if yes else "declined", answered_at=(now or datetime.now()).isoformat(timespec="seconds"),
                     source=str(record.get("source", "")))
        if yes and not settings.dry_run:
            grants.add(settings.keys_file, offer["who"], "book")
        path.rename(path.with_suffix(".done"))
        done.append(offer)
    if done:
        ledger.save()
    return done
