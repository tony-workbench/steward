"""Domains you already correspond with, learned from the inbox itself.

A lookalike domain (fabrikam-careers.example for fabrikam.example) is caught only if Steward knows the
real one. Keys and bookings cover people you set up; this covers the rest: a domain becomes known once
it has written to you at least twice, at least once in a conversation you took part in (a reply to a
message that did not come in from outside, i.e. one you sent, or a thread you wrote in), and never
in an email Steward held as suspicious. A held domain never becomes known, so a fake that arrives
before the real one cannot make the real one look like the imitation. Public mail domains (gmail.com
and the like) are never known: they belong to everyone. History is kept per host, so a subdomain
never inherits another's; the checks that ask about an organisation compare registrable domains."""

from __future__ import annotations

from datetime import datetime

from .config import PUBLIC_MAIL_DOMAINS
from .domains import registrable
from .models import Email

MIN_EMAILS = 2
MAX_IDS = 5000  # incoming Message-IDs remembered, to tell a reply to you from a reply to someone else


def _host(addr: str) -> str:
    """The sender's whole host: each subdomain keeps its own history (news.acme.com writing to you says
    nothing about billing.acme.com)."""
    return addr.split("@", 1)[1].lower().strip(".") if "@" in addr else ""


def _base(addr: str) -> str:
    return registrable(_host(addr))


def empty() -> dict:
    return {"domains": {}, "incoming": [], "senders": []}


def observe(store: dict, mail: Email, suspicious: bool, in_reply_to_counts: bool = True) -> None:
    """Count this email after Steward has decided on it (the decision itself used the earlier state).
    `in_reply_to_counts`: a reply to a message that never came in counts as a conversation. Off where
    your Sent mail is read (Gmail shadow mode): there only a thread you really wrote in counts, so a
    forged In-Reply-To cannot make a domain known."""
    store.setdefault("domains", {})
    store.setdefault("incoming", [])
    base, host = _base(mail.from_addr), _host(mail.from_addr)
    incoming = set(store["incoming"])
    sender = (mail.from_addr or "").lower()
    if sender and not suspicious:
        people = store.setdefault("people", {})
        people[sender] = people.get(sender, 0) + 1
        if len(people) > MAX_IDS:
            people.pop(next(iter(people)))
    if host:
        rec = store["domains"].setdefault(host, {"emails": 0, "exchanged": False, "held": False, "threads": []})
        if suspicious:
            rec["held"] = True
        else:
            rec["emails"] += 1
            replied_to_you = in_reply_to_counts and bool(mail.in_reply_to) and mail.in_reply_to.strip() not in incoming
            rec["exchanged"] = rec["exchanged"] or replied_to_you
            if mail.thread_id and mail.thread_id not in rec.setdefault("threads", []):
                rec["threads"] = (rec["threads"] + [mail.thread_id])[-50:]
    if not suspicious and base in PUBLIC_MAIL_DOMAINS and sender not in store.setdefault("senders", []):
        store["senders"] = (store["senders"] + [sender])[-MAX_IDS:]
    if mail.message_id:
        store["incoming"] = (store["incoming"] + [mail.message_id.strip()])[-MAX_IDS:]


def earlier(store: dict, mail: Email) -> int:
    """How many emails this address sent before this one that were not held."""
    return int((store or {}).get("people", {}).get((mail.from_addr or "").lower(), 0))


def seen(store: dict, owner_email: str = "") -> list[str]:
    """Every domain that wrote at least once and was never held, and the addresses on public mail
    domains that did: who you have heard from, conversation or not. Weaker than known(), so it is
    used only for the checks that need content as well (an organisation's name on a new domain that
    asks for a sign-in or payment; an invoice from someone new)."""
    own = _base(owner_email)
    doms = [d for d, r in (store or {}).get("domains", {}).items()
            if r.get("emails", 0) >= 1 and not r.get("held") and registrable(d) not in (own, *PUBLIC_MAIL_DOMAINS)]
    return sorted({*doms, *(store or {}).get("senders", [])})


def known(store: dict, owner_email: str = "", wrote: dict | None = None, now: datetime | None = None) -> list[str]:
    """Domains seen at least MIN_EMAILS times, never held, with a conversation: a reply to you, or a
    thread you wrote in (`wrote`: thread id -> when you last wrote there; only writing before `now` counts)."""
    own = _base(owner_email)
    wrote = wrote or {}

    def talked(r: dict) -> bool:
        return bool(r.get("exchanged") or any(t in wrote and (now is None or wrote[t] <= now) for t in r.get("threads", [])))

    return sorted(d for d, r in (store or {}).get("domains", {}).items()
                  if r.get("emails", 0) >= MIN_EMAILS and talked(r) and not r.get("held")
                  and registrable(d) not in (own, *PUBLIC_MAIL_DOMAINS))
