"""What Steward noticed: up to three starting keys, from the people you already write to.

Once, at the first run (or when you ask again: `python -m steward notice`, or `POST /api/v1/noticed`),
Steward reads who you wrote to in the last 30 days from your Sent mail (the headers only: To, Cc and
Date, never a body) and offers at most three starting keys, each with its count as the evidence:

    You wrote to ana@example.net 6 times in 30 days. Book their meetings without asking?
    You wrote to 3 people at partner.example 11 times in 30 days. Book meetings with anyone at
    @partner.example without asking? This covers everyone with an address ending in @partner.example,
    not only the people you wrote to.

They are offers like the ones Steward makes after three approvals in a row (learn.py): kept in the
ledger, answered Yes or "No, keep asking" on the page, the API or `python -m steward offer`, and applied
by the next run. A yes adds the same Book key "Always for this person" adds (keys.md, listed and
revocable under Permissions); a no is remembered and that person or organisation is never offered
again. Nothing changes without your yes.

Never offered:

- you, and anyone a key or the Never list already covers, or who was offered before (whatever you said),
  alone or with their organisation;
- automated addresses (noreply, mailer-daemon and the like);
- anyone who looks suspicious by Steward's own sender signals (signals.py): a domain that imitates your
  own, another domain you write to or deal with, or a big brand; a personal-mail address (gmail.com and
  the like) whose name or address claims a role (CEO, payroll, IT support...); a domain Steward has held
  mail from (any part of its organisation); and a new correspondent, first written to less than 7 days ago;
- an organisation key ("anyone at @domain") for a domain shared by many people: more than five people
  written to there, a public mailbox provider, a university, school or government domain, or a big
  company's own domain. The people there can still be offered one by one, and the offer says plainly
  that it covers everyone with an address at that domain.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from . import grants, learn
from .config import BRANDS, PUBLIC_MAIL_DOMAINS
from .domains import public_suffix, registrable
from .private import write_private_atomic
from .signals import AUTHORITY_NAME, _brand_in, _imitates, _same_name, _similar

if TYPE_CHECKING:
    from .agent import TracedSent
    from .backends import Mailbox
    from .config import Settings
    from .ledger import Ledger
    from .models import Email

DAYS = 30  # how far back the Sent mail is read
MOST = 3  # open noticed offers at any time
PERSON_MIN, PERSON_DAYS = 3, 2  # emails to one person, on at least this many different days
ORG_MIN, ORG_PEOPLE = 5, 2  # emails to people at one domain, to at least this many people
ORG_MOST_PEOPLE = 5  # an organisation key is offered only for a small domain: at most this many people written to
# Domains shared by many unrelated people, where "anyone at" would reach far beyond the few the owner knows:
# universities, schools, governments and armed forces (by their endings), and the big companies whose own
# domains config.BRANDS lists. Their people can still be offered one by one.
SHARED_LABELS = frozenset({"edu", "ac", "gov", "mil", "sch", "k12", "gob", "gouv", "govt", "nhs", "police"})
BIG_DOMAINS = frozenset(d for domains in BRANDS.values() for d in domains)
NEW_DAYS = 7  # first written to less than this many days ago: too new to offer
LIMIT = 100  # Sent messages read at most (backends.SENT_LIMIT): one Gmail call each, through the retry wrapper
AUTOMATED = re.compile(r"(?i)^(no-?reply|do-?not-?reply|mailer-daemon|postmaster|bounces?|notifications?)\b")
REQUEST = "notice-request"


@dataclass
class Tally:
    who: str
    sent: int = 0
    days: set = field(default_factory=set)
    first: datetime | None = None
    names: set = field(default_factory=set)
    people: set = field(default_factory=set)

    def add(self, when: datetime, name: str = "", person: str = "") -> None:
        self.sent += 1
        self.days.add(when.date())
        self.first = when if self.first is None or when < self.first else self.first
        if name:
            self.names.add(name[:80])
        if person:
            self.people.add(person)


def _utc(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def tally(mails: Iterable[Email], owner: str, now: datetime, days: int = DAYS) -> tuple[dict[str, Tally], int]:
    """Emails sent to each address within the last `days` days, and how many Sent emails that was.
    Each email counts once per recipient (To and Cc); the owner's own address never counts."""
    owner, now = owner.lower(), _utc(now)
    since, counted = now - timedelta(days=days), 0
    people: dict[str, Tally] = {}
    for mail in mails:
        when = _utc(mail.date) if mail.date else None
        if when is None or not since <= when <= now + timedelta(days=1):
            continue
        counted += 1
        pairs = getaddresses([str(mail.headers.get("To", "")), str(mail.headers.get("Cc", ""))])
        seen = set()
        for name, addr in pairs:
            addr = addr.strip().lower()
            if "@" not in addr or addr == owner or addr in seen:
                continue
            seen.add(addr)
            people.setdefault(addr, Tally(addr)).add(when, name.strip())
    return people, counted


def doubt(t: Tally, host: str, settings: Settings, known: list[str], others: list[str], store: dict,
          now: datetime) -> str:
    """Why this person or domain looks suspicious by Steward's own signals, or ""."""
    base = registrable(host)
    names = " ".join(sorted(t.names))
    if base in PUBLIC_MAIL_DOMAINS:
        local = re.sub(r"[._+-]+", " ", t.who.split("@", 1)[0])
        role = AUTHORITY_NAME.search(local) or AUTHORITY_NAME.search(names)
        if role:
            return f"a personal-mail address ({host}) that calls itself {role.group(0)}"
    else:
        own = settings.owner_email.split("@")[-1].lower()
        if registrable(own) not in PUBLIC_MAIL_DOMAINS and base != registrable(own):
            mine = re.findall(r"[a-z0-9]{4,}", own.split(".")[0])
            theirs = re.findall(r"[a-z0-9]{4,}", host.split(".")[0])
            if any(a in mine or _similar(a, b) for a in theirs for b in mine):
                return f"{host} looks like your own domain {own}"
        other = [d for d in others if registrable(d) != base]
        real = _imitates(host, [*known, *other])
        if real:
            return f"{host} imitates {real}, a domain you deal with"
        twin = _same_name(base, other)
        if twin:
            return f"{host} carries the name of {twin}, another domain you write to"
        brand = _brand_in(base, names)
        if brand:
            return f"{host} uses the name of {brand} on a domain that is not {brand}'s own"
    held = [d for d, record in ((store or {}).get("domains") or {}).items()
            if (record or {}).get("held") and registrable(d) == base]  # mail.acme.com and acme.com: one organisation
    if held:
        return f"Steward held mail from {held[0]} as suspicious"
    if t.first is not None and t.first > _utc(now) - timedelta(days=NEW_DAYS):
        return f"new: you first wrote to them less than {NEW_DAYS} days ago"
    return ""


def shared_domain(host: str) -> str:
    """Why an organisation key for this domain would reach too many people, or "": a public mailbox provider,
    a university, school or government ending, or a big company's own domain."""
    base = registrable(host)
    if base in PUBLIC_MAIL_DOMAINS:
        return f"{base} is a public mailbox provider"
    labels = set(public_suffix(host).split(".")) | set(host.split(".")[-1:])
    if labels & SHARED_LABELS:
        return f"{host} is a university, school or government domain shared by many people"
    if base in BIG_DOMAINS:
        return f"{base} is a big company's domain shared by many people"
    return ""


def _covered(who: str, settings) -> str:
    """Why no offer is needed: a key or the Never list already covers them, or ""."""
    probe = "someone" + who if who.startswith("@") else who
    if grants.is_never(probe, settings):
        return "on your Never list"
    return "already has a key" if grants.standing_key(probe, settings) else ""


def candidates(people: dict[str, Tally]) -> list[tuple[str, str, Tally]]:
    """(who, kind, tally) for everyone over the thresholds, most written to first; an organisation
    comes before its own people."""
    hosts: dict[str, Tally] = {}
    for addr, t in people.items():
        host = addr.split("@", 1)[1]
        if registrable(host) in PUBLIC_MAIL_DOMAINS or AUTOMATED.match(addr):
            continue
        org = hosts.setdefault(host, Tally("@" + host))
        org.sent += t.sent
        org.days |= t.days
        org.first = t.first if org.first is None or (t.first and t.first < org.first) else org.first
        org.names |= t.names
        org.people.add(addr)
    found = [("@" + h, "organisation", t) for h, t in hosts.items() if len(t.people) >= ORG_PEOPLE and t.sent >= ORG_MIN]
    found += [(a, "person", t) for a, t in people.items()
              if t.sent >= PERSON_MIN and len(t.days) >= PERSON_DAYS and not AUTOMATED.match(a)]
    return sorted(found, key=lambda c: (-c[2].sent, c[1] != "organisation", c[0]))


def _known(settings, ledger) -> list[str]:
    from .agent import known_domains  # the same list a run checks look-alikes against

    return known_domains(settings, ledger)


def _new_id(offers: dict, who: str) -> str:
    n = len(offers)
    while True:
        oid = "L-" + hashlib.sha256(f"noticed|{who}|{n}".encode()).hexdigest()[:6]
        if oid not in offers:
            return oid
        n += 1


def look(settings: Settings, ledger: Ledger, mailbox: Mailbox | TracedSent, now: datetime, force: bool = False) -> dict | None:
    """Read the Sent mail once and offer up to three starting keys. None if it was done before (and
    not asked for again). Returns the record of this look, with the offers it made."""
    state = learn._state(ledger)  # noqa: SLF001 (the same offers as learn.py)
    if state.get("noticed") and not force:
        return None
    reader = getattr(mailbox, "sent_mail", None)
    mails = reader(DAYS, LIMIT) if reader is not None else []
    people, counted = tally(mails, settings.owner_email, now)
    store = ledger.data.get("correspondents", {})
    known = _known(settings, ledger)
    per_host: dict[str, int] = {}
    for addr, t in people.items():
        per_host[addr.split("@", 1)[1]] = per_host.get(addr.split("@", 1)[1], 0) + t.sent
    room = MOST - sum(1 for o in state["offers"].values() if o.get("origin") == "noticed" and o["status"] == "open")
    made: list[dict] = []
    skipped: list[dict] = []
    taken: set[str] = set()
    for who, kind, t in candidates(people):
        if len(made) >= room:
            break
        host = who.lstrip("@") if kind == "organisation" else who.split("@", 1)[1]
        if kind == "person" and (host in taken or learn._offered(state, "@" + host)):  # noqa: SLF001
            continue  # their organisation was offered (now or before): that answer covers them
        if learn._offered(state, who):  # noqa: SLF001 (asked before: a no is never asked again)
            continue
        # A domain is checked against the ones you write to at least as often: the copy is the rarer one.
        others = sorted(h for h, n in per_host.items() if h != host and n >= per_host.get(host, 0))
        why = _covered(who, settings)
        if not why and kind == "organisation":  # "anyone at" only where that is a handful of people
            why = shared_domain(host) or (f"{len(t.people)} people at {host}: more than {ORG_MOST_PEOPLE}, so a key "
                                          "for anyone there would reach people you do not write to"
                                          if len(t.people) > ORG_MOST_PEOPLE else "")
        why = why or doubt(t, host, settings, known, others, store, now)
        if why:
            skipped.append({"who": who, "kind": kind, "sent": t.sent, "why": why})
            continue
        oid = _new_id(state["offers"], who)
        offer = {"id": oid, "who": who, "kind": kind, "origin": "noticed", "sent": t.sent, "days": DAYS,
                 "people": sorted(t.people) or [who], "approvals": 0, "status": "open",
                 "asked_at": _utc(now).isoformat(timespec="seconds")}
        state["offers"][oid] = offer
        made.append(offer)
        if kind == "organisation":
            taken.add(host)
    record = {"at": _utc(now).isoformat(timespec="seconds"), "emails": counted, "offered": [o["id"] for o in made],
              "skipped": skipped[:20], "looks": int((state.get("noticed") or {}).get("looks", 0)) + 1,
              "read_sent": reader is not None}
    state["noticed"] = record
    ledger.save()
    return {**record, "offers": made}


def request_file(state_dir: Path) -> Path:
    return state_dir / REQUEST


def ask_again(state_dir: Path) -> None:
    """`notice` while an agent is running, or the API: a marker the next run turns into a fresh look."""
    state_dir.mkdir(parents=True, exist_ok=True)
    write_private_atomic(request_file(state_dir), datetime.now(timezone.utc).isoformat(timespec="seconds") + "\n")


def take_request(state_dir: Path) -> bool:
    path = request_file(state_dir)
    if not path.exists():
        return False
    path.unlink(missing_ok=True)
    return True


def summary(result: dict) -> str:
    n = len(result["offers"])
    return (f"what Steward noticed: {n} starting key{'s' if n != 1 else ''} offered from the {result['emails']} "
            f"email{'s' if result['emails'] != 1 else ''} you sent in the last {DAYS} days"
            + (f", {len(result['skipped'])} left out" if result["skipped"] else "")
            + "; nothing changes until you say yes")
